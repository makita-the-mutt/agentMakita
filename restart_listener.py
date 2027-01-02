"""Identify the agentMakita process on a Linux loopback port for restart_makita.sh."""

import argparse
import errno
import os
from pathlib import Path
import re
import select
import signal
import socket
import subprocess
import sys

from makita_config import shared_defaults


def listener_pid(port: int) -> int | None:
    # Match the bind performed by ThreadingHTTPServer, including SO_REUSEADDR.
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, True)
        try:
            probe.bind(("127.0.0.1", port))
            return None
        except OSError as error:
            if error.errno != errno.EADDRINUSE:
                raise

    result = subprocess.run(["ss", "-H", "-4ltnp", f"sport = :{port}"], check=True,
                            stdout=subprocess.PIPE, text=True)
    rows = [row.split(maxsplit=5) for row in result.stdout.splitlines()]
    owners = [row for row in rows if row[3] == f"127.0.0.1:{port}"]
    if len(owners) == 1 and len(owners[0]) == 6:
        pids = re.findall(r"\bpid=(\d+),", owners[0][5])
        if len(pids) == 1:
            return int(pids[0])
    raise ValueError(f"Cannot identify a single loopback listener on port {port}.")


def identify(pid: int, script: Path) -> str:
    proc = Path("/proc") / str(pid)
    argv = (proc / "cmdline").read_bytes().split(b"\0")[1:]
    # Accept the Python invocations used by the CLI and the systemd unit.
    while argv and re.fullmatch(rb"-[Bu]+", argv[0]):
        argv.pop(0)
    if argv and argv[0] == b"--":
        argv.pop(0)
    # Linux appends " (deleted)" when an upgrade unlinks a running interpreter.
    exe = proc / "exe"
    interpreter = exe.readlink().name
    if interpreter.endswith(" (deleted)") and exe.stat().st_nlink == 0:
        interpreter = interpreter.removesuffix(" (deleted)")
    if (proc.stat().st_uid != os.getuid()
            or not re.fullmatch(r"python3(?:\.\d+)?", interpreter)
            or not argv or not argv[0] or argv[0].startswith(b"-")
            or (proc / "cwd" / os.fsdecode(argv[0])).resolve() != script.resolve()
            or any(arg.split(b"=", 1)[0] == b"--worker-run-id" for arg in argv[1:])):
        raise ValueError(f"PID {pid} is not this checkout's {script.name} listener.")
    # Field 22 distinguishes a reused PID between discovery and confirmation.
    start_time = (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]
    return f"{pid}:{start_time}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("port", type=int)
    parser.add_argument("script", type=Path)
    parser.add_argument("--stop", metavar="EXPECTED_PROCESS")
    parser.add_argument("--timeout", type=int, default=shared_defaults()["infrastructure"]["listener_shutdown_timeout_seconds"])
    args = parser.parse_args()
    if not 1 <= args.timeout <= (2**31 - 1) // 1000:
        parser.error("Invalid shutdown timeout")
    pid = listener_pid(args.port)
    if pid is None:
        return
    if args.stop is None:
        print(identify(pid, args.script))
        return

    fd = os.pidfd_open(pid)
    try:
        if identify(pid, args.script) != args.stop or listener_pid(args.port) != pid:
            raise ValueError("The listener changed since restart confirmation.")
        signal.pidfd_send_signal(fd, signal.SIGTERM)
        stopped = select.poll()
        stopped.register(fd, select.POLLIN)
        if not stopped.poll(args.timeout * 1000):
            raise ValueError(f"PID {pid} did not exit within {args.timeout} seconds.")
    finally:
        os.close(fd)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"Listener restart check failed: {error}")
