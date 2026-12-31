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

    def test_config_triggers_checks_and_documentation_skips_tests(self):
        with patch.object(dev_hooks, "run_tests", return_value=dev_hooks.message("tested")) as tests:
            self.hook("UserPromptSubmit")
            Path("model_defaults.toml").write_text("[local]\n")
            self.assertIn("tested", self.hook("Stop")["systemMessage"])
            self.hook("UserPromptSubmit")
            Path("README.md").write_text("Example")
            self.assertIn("preflight passed", self.hook("Stop")["systemMessage"])
            tests.assert_called_once()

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
