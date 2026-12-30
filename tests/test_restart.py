"""Exercise restart_makita.sh with disposable listeners and simulated services."""

import os
from pathlib import Path
import pty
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
        for name in ("restart_makita.sh", "restart_listener.py"):
            shutil.copy(REPO / name, self.repo / name)
        (self.repo / "orchestrator.py").write_text(LISTENER)
        self.bin = self.repo / "bin"
        self.bin.mkdir()
        # Each system-facing command is confined to this fixture.
        self.stub("systemctl", """
case "$*" in
    *LoadState*agentmakita-orchestrator.service)
        if [ "$MANAGED_PID" = 0 ]; then echo not-found; exit 4; else echo loaded; fi ;;
    *LoadState*) echo loaded ;;
    *MainPID*) echo "$MANAGED_PID" ;;
    *ActiveState*) echo inactive ;;
    *'stop -- agentmakita-orchestrator.service') kill "$MANAGED_PID" ;;
esac
""")
        self.stub("curl", "exit 0")
        for cmd in ("systemd-run", "journalctl", "lms"):
            self.stub(cmd, "exit 0")

    def stub(self, command, body):
        path = self.bin / command
        path.write_text('#!/bin/sh\necho "$(basename "$0") $*" >> "$ACTIONS"\n' + body + "\n")
        path.chmod(0o755)

    def listener(self, script):
        proc = subprocess.Popen([sys.executable, "-B", script, "--port", "0", "--existing"], cwd=self.repo,
                                stdout=subprocess.PIPE, text=True)
        def cleanup():
            proc.terminate()
            proc.wait(timeout=5)
            proc.stdout.close()
        self.addCleanup(cleanup)
        return proc, proc.stdout.readline().strip()

    def restart(self, port, *, answer="y", managed_pid=0):
        actions = self.repo / "actions"
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            standalone_port = probe.getsockname()[1]
        env = {"PATH": f"{self.bin}:{os.defpath}", "HOME": str(self.repo), "LM_STUDIO_CLI": "lms",
               "CODEX_API_KEY": "", "ACTIONS": str(actions), "MANAGED_PID": str(managed_pid),
               "MAKITA_PORT": port, "MAKITA_STANDALONE_PORT": str(standalone_port)}
        primary, secondary = pty.openpty()
        try:
            os.write(primary, (answer + "\n").encode())
            result = subprocess.run(["bash", "restart_makita.sh"], cwd=self.repo, env=env, stdin=secondary,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=15)
        finally:
            os.close(secondary)
            os.close(primary)
        return result, actions.read_text() if actions.exists() else ""

    def test_replaces_foreground_on_same_port_after_confirmation(self):
        old, port = self.listener("orchestrator.py")
        cancelled, actions = self.restart(port, answer="n")
        self.assertIn("Restart cancelled", cancelled.stdout)
        self.assertNotIn("server stop", actions)
        self.assertIsNone(old.poll())
        result, actions = self.restart(port)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn(f"orchestrator.py (PID {old.pid}, port {port})", result.stdout)
        self.assertIn(f"\n{port}\n", result.stdout)
        self.assertIsNotNone(old.poll())
        self.assertNotIn("stop -- agentmakita-orchestrator.service", actions)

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
