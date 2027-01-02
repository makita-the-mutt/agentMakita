"""Exercise restart_makita.sh with disposable listeners and simulated services."""

import os
from pathlib import Path
import pty
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[1]
LISTENER = """\
import socket
import sys
with socket.socket() as listener:
    port = int(sys.argv[sys.argv.index("--port") + 1])
    listener.bind(("127.0.0.1", port))
    listener.listen()
    print(listener.getsockname()[1], flush=True)
    if "--existing" in sys.argv:
        listener.accept()
"""


@unittest.skipUnless(sys.platform == "linux" and shutil.which("ss"), "requires Linux and ss")
class RestartTests(unittest.TestCase):
    def setUp(self):
        try:
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
        except PermissionError:
            self.skipTest("requires a loopback socket")
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.repo = Path(directory.name)
        for name in ("restart_makita.sh", "restart_listener.py", "makita_config.py", "model_defaults.toml",
                     "a2a_server.py", "git_privacy.py", "opa_broker.py"):
            shutil.copy(REPO / name, self.repo / name)
        (self.repo / "orchestrator.py").write_text(LISTENER)
        (self.repo / "worker_identity.py").write_text("""\
import os, sys
from pathlib import Path
SECOND = 1_000_000_000
class WorkerIdentity:
    pass
if __name__ == "__main__":
    with open(os.environ["ACTIONS"], "a") as output:
        print("identity", *sys.argv[1:], file=output)
    if len(sys.argv) == 1:
        print(Path.cwd() / "verification.json")
    elif Path("reject").exists():
        sys.exit(1)
""")
        self.bin = self.repo / "bin"
        self.bin.mkdir()
        # Each system-facing command is confined to this fixture.
        self.stub("systemctl", """
case "$*" in
    *LoadState*agentmakita-opa.service)
        if [ -f absent ]; then echo not-found; exit 4; else echo loaded; fi ;;
    *Transient*) if [ -f transient ]; then echo yes; else echo no; fi ;;
    *MainPID*agentmakita-opa.service) cat transient ;;
    *ActiveState*agentmakita-opa.service) echo active ;;
    *LoadState*agentmakita-orchestrator.service)
        if [ "$MANAGED_PID" = 0 ]; then echo not-found; exit 4; else echo loaded; fi ;;
    *LoadState*) echo loaded ;;
    *MainPID*) echo "$MANAGED_PID" ;;
    *ActiveState*) echo inactive ;;
    *'stop -- agentmakita-orchestrator.service') kill "$MANAGED_PID" ;;
esac
""")
        self.stub("curl", """
case "$*" in
    */health) if [ -f absent ]; then exit 1; fi ;;
    */.well-known/agent-card.json) if [ -f missing_listener ]; then exit 1; fi ;;
esac
exit 0
""")
        for cmd in ("journalctl", "lms", "opa"):
            self.stub(cmd, "exit 0")
        self.stub("systemd-run", """
case "$*" in
    *--unit=agentmakita-opa.service*) if [ -f absent ]; then unlink absent; fi ;;
    *--unit=agentmakita-orchestrator.service*) unlink missing_listener ;;
esac
""")

    def stub(self, command, body):
        path = self.bin / command
        path.write_text('#!/bin/sh\necho "$(basename "$0") $*" >> "$ACTIONS"\n' + body + "\n")
        path.chmod(0o755)

    def listener(self, script, *, python=sys.executable):
        proc = subprocess.Popen([python, "-B", script, "--port", "0", "--existing"], cwd=self.repo,
                                stdout=subprocess.PIPE, text=True)
        def cleanup():
            proc.terminate()
            proc.wait(timeout=5)
            proc.stdout.close()
        self.addCleanup(cleanup)
        return proc, proc.stdout.readline().strip()

    def restart(self, port, *options, answer="y\ny", managed_pid=0, sourced=False):
        actions = self.repo / "actions"
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            standalone_port = probe.getsockname()[1]
        env = {"PATH": f"{self.bin}:{os.defpath}", "HOME": str(self.repo), "LM_STUDIO_CLI": "lms",
               "CODEX_API_KEY": secrets.token_hex(16), "BRAVE_API_KEY": secrets.token_hex(16),
               "ACTIONS": str(actions), "MANAGED_PID": str(managed_pid),
               "MAKITA_PORT": port, "MAKITA_STANDALONE_PORT": str(standalone_port)}
        command = ["bash", "restart_makita.sh"]
        if sourced:
            command = ["bash", "-c", 'source ./restart_makita.sh "$@"', "bash"]
        primary, secondary = pty.openpty()
        try:
            os.write(primary, (answer + "\n").encode())
            result = subprocess.run([*command, *options], cwd=self.repo, env=env, stdin=secondary,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=15)
        finally:
            os.close(secondary)
            os.close(primary)
        for name in ("CODEX_API_KEY", "BRAVE_API_KEY"):
            self.assertFalse(env[name] in result.stdout, "Restart exposed a key")
        return result, actions.read_text() if actions.exists() else ""

    def test_memory_requires_confirmation_then_reuses_key(self):
        key = self.repo / ".local/share/agentmakita/memory/encryption.key"
        old, port = self.listener("orchestrator.py")
        cancelled, actions = self.restart(port, answer="n", sourced=True)
        self.assertNotEqual(cancelled.returncode, 0)
        self.assertIn("Create a memory encryption key", cancelled.stdout)
        self.assertFalse(key.exists())
        self.assertEqual(actions, "")
        self.assertIsNone(old.poll())
        result, _ = self.restart(port, "--local", answer="yes\nn")
        self.assertIn("Restart cancelled", result.stdout)
        self.assertIsNone(old.poll())
        self.assertEqual(key.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(key.stat().st_mode & 0o777, 0o600)
        original = key.read_bytes()
        self.assertEqual(len(original), 32)
        result, _ = self.restart(port, answer="y")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertNotIn("Create a memory encryption key", result.stdout)
        self.assertTrue(key.read_bytes() == original)

    def test_memory_opt_out_skips_setup(self):
        for config in ("[memory]\nencryption = false", "[orchestrator]\npersistent_memory = false"):
            (self.repo / "config.toml").write_text(config)
            _, port = self.listener("orchestrator.py")
            result, _ = self.restart(port, answer="y")
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertNotIn("Create a memory encryption key", result.stdout)
            self.assertFalse((self.repo / ".local/share/agentmakita/memory").exists())

    def test_default_skips_debug_commands_logs_and_catalog(self):
        _, port = self.listener("orchestrator.py")
        result, actions = self.restart(port)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("OPA health endpoint is responding", result.stdout)
        self.assertNotIn("systemctl --user", result.stdout)
        self.assertNotIn("lms server start", result.stdout)
        self.assertNotIn("journalctl", actions)
        self.assertNotIn("lms log stream", actions)
        self.assertNotIn("--show-catalog", actions)

    def test_service_overrides(self):
        (self.repo / "missing_listener").touch()
        _, port = self.listener("orchestrator.py")
        (self.repo / "config.toml").write_text(
            "[infrastructure]\nlm_studio_port = 3210\nlm_studio_command_timeout_seconds = 17\n"
        )
        result, actions = self.restart(port, "-debug", "--local", sourced=True)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("lms server start --port 3210", result.stdout)
        self.assertIn("17s", result.stdout)

    def test_sourced_debug_with_either_mode_and_flag_order(self):
        for options in (("-debug", "--local"), ("--cloud", "-debug")):
            with self.subTest(options=options):
                _, port = self.listener("orchestrator.py")
                if "--local" in options:
                    (self.repo / "missing_listener").touch()
                result, actions = self.restart(port, *options, sourced=True)
                self.assertEqual(result.returncode, 0, result.stdout)
                self.assertIn("identity --check-opa 8181 --show-catalog", actions)
                self.assertIn("systemctl --user restart -- agentmakita-opa.service", result.stdout)
                self.assertIn("lms server start --port 1234", result.stdout)
                self.assertNotIn(str(self.bin) + ":", result.stdout)
                self.assertEqual("exec python3" in result.stdout, "--cloud" in options)
                (self.repo / "actions").unlink()

    def test_debug_rejects_conflicting_modes_before_startup(self):
        result, actions = self.restart("", "--cloud", "-debug", "--local")
        self.assertEqual(result.returncode, 2)
        self.assertIn("Usage:", result.stdout)
        self.assertEqual(actions, "")

    def test_debug_service_logs_reach_terminal_before_foreground_exit(self):
        for cmd, stream in (("lms", "log stream"), ("journalctl", "--follow")):
            self.stub(cmd, f"""
case "$*" in
    "{stream}"*)
        echo '{cmd} stdout'
        echo '{cmd} stderr' >&2
        echo $$ > '{cmd}.pid'
        exec sleep 60 ;;
esac
""")
        (self.repo / "orchestrator.py").write_text("""\
from pathlib import Path
import time
for _ in range(100):
    if all(Path(name).exists() for name in ("lms.pid", "journalctl.pid")):
        break
    time.sleep(0.02)
print("foreground exit")
""")
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = str(probe.getsockname()[1])
        result, _ = self.restart(port, "-debug")
        self.assertEqual(result.returncode, 0, result.stdout)
        before_exit, marker, _ = result.stdout.partition("foreground exit")
        self.assertTrue(marker)
        for cmd in ("lms", "journalctl"):
            self.assertIn(f"{cmd} stdout", before_exit)
            self.assertIn(f"{cmd} stderr", before_exit)
            with self.assertRaises(ProcessLookupError):
                os.kill(int((self.repo / f"{cmd}.pid").read_text()), 0)

    def test_replaces_foreground_on_same_port_after_confirmation(self):
        old, port = self.listener("orchestrator.py")
        cancelled, actions = self.restart(port, answer="y\nn")
        self.assertIn("Restart cancelled", cancelled.stdout)
        self.assertNotIn("identity", actions)
        self.assertNotIn("server stop", actions)
        self.assertIsNone(old.poll())
        result, actions = self.restart(port)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn(f"orchestrator.py (PID {old.pid}, port {port})", result.stdout)
        self.assertIn(f"\n{port}\n", result.stdout)
        self.assertIsNotNone(old.poll())
        self.assertNotIn("stop -- agentmakita-orchestrator.service", actions)

    def test_restart_after_python_upgrade(self):
        python = self.repo / "python3"
        shutil.copy(sys.executable, python)
        old, port = self.listener("orchestrator.py", python=python)
        python.unlink()
        result, _ = self.restart(port)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn(f"orchestrator.py (PID {old.pid}, port {port})", result.stdout)
        self.assertIsNotNone(old.poll())

    def test_literal_deleted_suffix_does_not_match_python(self):
        python = self.repo / "python3 (deleted)"
        shutil.copy(sys.executable, python)
        old, port = self.listener("orchestrator.py", python=python)
        result, _ = self.restart(port)
        self.assertIn("not this checkout", result.stdout)
        self.assertIsNone(old.poll())

    def test_restart_inherits_custom_ports_without_environment_overrides(self):
        old, port = self.listener("orchestrator.py")
        config = self.repo / ".config" / "agentmakita" / "config.toml"
        config.parent.mkdir(parents=True)
        config.write_text(f"[orchestrator]\nport = {port}\n[a2a]\nopa_port = 9101\n")
        result, actions = self.restart("")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn(f"orchestrator.py (PID {old.pid}, port {port})", result.stdout)
        self.assertIn("identity --check-opa 9101", actions)

    def test_new_unit_loads_public_file_and_checks_worker_identity(self):
        (self.repo / "absent").touch()
        _, port = self.listener("orchestrator.py")
        result, actions = self.restart(port)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn(f"{self.repo}/policies {self.repo}/verification.json", actions)
        self.assertIn("identity --check-opa 8181", actions)

    def test_loaded_unit_checks_keys_and_aborts_before_other_restarts_on_failure(self):
        (self.repo / "reject").touch()
        old, port = self.listener("orchestrator.py")
        result, actions = self.restart(port)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("verification.json", result.stdout)
        self.assertNotIn("journalctl", actions)
        restart = actions.index("restart -- agentmakita-opa.service")
        self.assertLess(actions.index("identity\n"), restart)
        self.assertLess(restart, actions.index("identity --check-opa 8181"))
        self.assertNotIn("systemd-run", actions)
        self.assertNotIn("server stop", actions)
        self.assertIsNone(old.poll())

    def test_only_exact_legacy_transient_command_is_recreated(self):
        # A shell waiting on stdin gives /proc the old service argv without starting OPA.
        opa = self.bin / "opa"
        opa.unlink()
        opa.symlink_to("/bin/sh")
        (self.repo / "check").write_text("exit 0\n")
        (self.repo / "run").write_text("echo ready; read line\n")
        for extra in ([], ["--custom"]):
            with self.subTest(extra=extra):
                args = [opa, "run", "--server", "--addr=127.0.0.1:8181", "--authorization=basic",
                        self.repo / "policies", *extra]
                with subprocess.Popen(args, cwd=self.repo, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
                    self.assertEqual(proc.stdout.readline(), b"ready\n")
                    (self.repo / "transient").write_text(str(proc.pid))
                    _, port = self.listener("orchestrator.py")
                    result, actions = self.restart(port)
                    self.assertEqual(result.returncode, 0, result.stdout)
                    self.assertIn("identity --check-opa 8181", actions)
                    if extra:
                        self.assertNotIn("cmp:", result.stdout)
                        self.assertIn("restart -- agentmakita-opa.service", actions)
                        self.assertNotIn("systemd-run", actions)
                    else:
                        self.assertIn("recreate legacy transient unit", result.stdout)
                        self.assertIn("stop -- agentmakita-opa.service", actions)
                        self.assertIn(f"{self.repo}/policies {self.repo}/verification.json", actions)
                    (self.repo / "actions").unlink()

    def test_stops_owning_unit_before_foreground_launch(self):
        old, port = self.listener("orchestrator.py")
        result, actions = self.restart(port, managed_pid=old.pid)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("systemctl --user stop -- agentmakita-orchestrator.service", actions)
        self.assertIn(f"\n{port}\n", result.stdout)
        self.assertIsNotNone(old.poll())

    def test_leaves_other_checkout_running(self):
        other = self.repo / "other"
        other.mkdir()
        (other / "orchestrator.py").write_text(LISTENER)
        old, port = self.listener("other/orchestrator.py")
        result, actions = self.restart(port)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not this checkout", result.stdout)
        self.assertIsNone(old.poll())
        self.assertNotIn("server stop", actions)
