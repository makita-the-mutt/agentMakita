#!/usr/bin/env python3
"""Run a one-shot Makita task with Codex in the foreground."""

import argparse
from pathlib import Path
import subprocess
import sys


AGENT_DIR = Path(__file__).resolve().parent

BACKEND_ARGS = {
    "local": ["-c", 'model_provider="lms_win"', "--model", "openai/gpt-oss-20b"],
    "cloud": ["--profile", "cloud"],
}


def codex_command(mode: str, sandbox: str, *options: str) -> list[str]:
    return [
        "codex",
        "exec",
        "-c", 'approval_policy="never"',
        "--sandbox", sandbox,
        "--skip-git-repo-check",
        *BACKEND_ARGS[mode],
        *options,
        "-",
    ]


def run_codex(mode: str, prompt: str, sandbox: str) -> int:
    command = codex_command(mode, sandbox)
    print(f"Makita is running in {mode} mode ({sandbox}).", file=sys.stderr, flush=True)
    try:
        result = subprocess.run(command, cwd=AGENT_DIR, input=prompt, text=True)
    except OSError as error:
        print(f"Could not start Codex ({error}).", file=sys.stderr)
        return 127 if isinstance(error, FileNotFoundError) else 1
    return result.returncode if result.returncode >= 0 else 128 - result.returncode


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("local", "cloud", "auto"))
    parser.add_argument("prompt", help="Task for Makita")
    parser.add_argument("--edit", action="store_true", help="Use the workspace-write sandbox")
    args = parser.parse_args()
    if not args.prompt.strip():
        parser.error("Provide a non-empty task prompt.")

    sandbox = "workspace-write" if args.edit else "read-only"
    if args.mode != "auto":
        return run_codex(args.mode, args.prompt, sandbox)

    status = run_codex("local", args.prompt, sandbox)
    if status == 130 or not sys.stdin.isatty():
        return status

    try:
        reply = input("Run the same task with OpenAI via the cloud profile? [y/N] ")
    except EOFError:
        return status
    if reply.strip().lower() in {"y", "yes"}:
        return run_codex("cloud", args.prompt, sandbox)
    return status


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print(file=sys.stderr)
        sys.exit(130)
