"""Exercise the offline preflight and Codex turn lifecycle in a disposable checkout."""

from contextlib import chdir
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import dev_hooks
import git_privacy as privacy


class PreflightTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(chdir(root))
        self.enterContext(patch.dict(os.environ, {
            "PATH": os.environ["PATH"], "HOME": str(root),
            "GIT_AUTHOR_NAME": "fixture", "GIT_COMMITTER_NAME": "fixture",
            "GIT_AUTHOR_EMAIL": "fixture@users.noreply.github.com",
            "GIT_COMMITTER_EMAIL": "fixture@users.noreply.github.com",
        }, clear=True))
        self.enterContext(patch.object(dev_hooks, "ROOT", root))
        self.enterContext(patch.object(dev_hooks, "baseline_file", return_value=root / ".git" / "baseline"))
        privacy.git("init", "--quiet", "--template=")
        privacy.install()
        Path(".gitignore").write_text("config.toml\n")
        self.event = {"session_id": "fixture", "turn_id": "one"}

    def hook(self, event, **fields):
        return dev_hooks.run_hook({**self.event, "hook_event_name": event, **fields})

    def test_ignored_config_and_unchanged_turn(self):
        self.hook("UserPromptSubmit")
        Path("config.toml").write_bytes(b"\0")
        self.assertEqual(self.hook("Stop"), {})
        privacy.preflight()

    def test_new_unlisted_path_blocks_once_without_disclosing_name_or_content(self):
        self.hook("UserPromptSubmit")
        Path("unlisted\nfile.toml").write_text("sample-content")
        result = self.hook("Stop")
        self.assertEqual(result["decision"], "block")
        self.assertIn("allowlist", result["reason"])
        self.assertNotIn("unlisted", json.dumps(result))
        self.assertNotIn("sample-content", json.dumps(result))
        self.assertEqual(self.hook("Stop", stop_hook_active=True), {})
        self.assertEqual(privacy.git("ls-files"), b"")

    def test_config_triggers_tests_and_one_readme_review_despite_preexisting_edits(self):
        Path("README.md").write_text("Existing edits")
        with patch.object(dev_hooks, "run_tests", return_value=dev_hooks.message("tested")) as tests:
            self.hook("UserPromptSubmit")
            Path("model_defaults.toml").write_text("[local]\n")
            result = self.hook("Stop")
            self.assertEqual(result["decision"], "block")
            self.assertIn("tested", result["reason"])
            self.assertIn("README.md", result["reason"])
            self.assertIn("Mermaid", result["reason"])
            self.assertEqual(self.hook("Stop", stop_hook_active=True), {})
            self.assertEqual(self.hook("Stop"), {})
            tests.assert_called_once()

    def test_readme_and_code_edits_keep_test_result_without_extra_stop(self):
        with patch.object(dev_hooks, "run_tests", return_value=dev_hooks.message("tested")) as tests:
            self.hook("UserPromptSubmit")
            Path("orchestrator.py").write_text("# change")
            Path("README.md").write_text("Updated flow")
            self.assertIn("tested", self.hook("Stop")["systemMessage"])
            self.hook("UserPromptSubmit")
            Path("README.md").write_text("Example")
            self.assertIn("preflight passed", self.hook("Stop")["systemMessage"])
            tests.assert_called_once()

    def test_architecture_guidance_triggers_review_without_tests(self):
        skill = Path(".agents/skills/agentmakita-architecture-diagrams/SKILL.md")
        skill.parent.mkdir(parents=True)
        Path("README.md").write_text("Example")
        with patch.object(dev_hooks, "run_tests") as tests:
            self.hook("UserPromptSubmit")
            skill.write_text("Updated guidance")
            self.assertIn("Mermaid", self.hook("Stop")["reason"])
            tests.assert_not_called()

    def test_removing_readme_alongside_policy_still_requests_review(self):
        Path("README.md").write_text("Example")
        policy = Path("policies/makita.rego")
        policy.parent.mkdir()
        policy.write_text("package example")
        with patch.object(dev_hooks, "run_tests", return_value=dev_hooks.message("tested")):
            self.hook("UserPromptSubmit")
            policy.unlink()
            Path("README.md").unlink()
            self.assertIn("README.md", self.hook("Stop")["reason"])

    def test_staging_existing_code_alone_skips_review_and_tests(self):
        Path("orchestrator.py").write_text("# existing")
        self.hook("UserPromptSubmit")
        privacy.git("add", "--", "orchestrator.py")
        with patch.object(dev_hooks, "run_tests") as tests:
            self.assertIn("preflight passed", self.hook("Stop")["systemMessage"])
            tests.assert_not_called()

    def test_staged_and_unstaged_snapshots_checked_independently(self):
        path = Path("README.md")
        path.write_text("safe")
        privacy.git("add", "--", "README.md")
        path.write_bytes(b"\0")
        with self.assertRaisesRegex(privacy.Rejected, "binary"):
            privacy.preflight()
        privacy.git("add", "--", "README.md")
        path.write_text("safe")
        with self.assertRaisesRegex(privacy.Rejected, "binary"):
            privacy.preflight()
        self.assertEqual(privacy.git("show", ":README.md"), b"\0")
        privacy.git("add", "--", "README.md")
        path.unlink()
        privacy.preflight()

    def test_stale_or_missing_hooks_block_without_repair(self):
        for name in privacy.HOOKS:
            with self.subTest(name=name):
                hook = privacy.hook_directory() / name
                original = hook.read_bytes()
                hook.write_bytes(original + b"# old copy\n")
                with self.assertRaisesRegex(privacy.Rejected, name + " hook differs"):
                    privacy.preflight()
                self.assertEqual(hook.read_bytes(), original + b"# old copy\n")
                hook.unlink()
                with self.assertRaisesRegex(privacy.Rejected, name + " hook is missing"):
                    privacy.preflight()
                privacy.install()

    def test_index_only_change_triggers_preflight(self):
        Path("README.md").write_text("safe")
        self.hook("UserPromptSubmit")
        privacy.git("add", "--", "README.md")
        hook = privacy.hook_directory() / "pre-push"
        hook.chmod(0o644)
        self.assertIn("not executable", self.hook("Stop")["reason"])

    def test_symlink_is_rejected_even_if_contents_match(self):
        hook = privacy.hook_directory() / "commit-msg"
        hook.unlink()
        hook.symlink_to("pre-commit")
        with self.assertRaisesRegex(privacy.Rejected, "symbolic link"):
            privacy.preflight()
