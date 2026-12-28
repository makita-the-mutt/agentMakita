#!/usr/bin/env python3
"""Run a one-shot Makita task with Codex in the foreground."""

import argparse
import os
from pathlib import Path
import subprocess
import sys

from makita_config import add_config_argument, load_config


AGENT_DIR = Path(__file__).resolve().parent

LOCAL_MODEL_ENV = "MAKITA_LOCAL_MODEL"
CLOUD_MODEL_ENV = "MAKITA_CLOUD_MODEL"
DEFAULT_LOCAL_MODEL = "openai/gpt-oss-20b"
MODEL_HELP = (
    f"If no model is set in the settings file or CLI, local uses {LOCAL_MODEL_ENV} "
    f"or {DEFAULT_LOCAL_MODEL}, and cloud uses {CLOUD_MODEL_ENV}."
)


def model_for(mode: str, override: str | None = None) -> str | None:
    variable = LOCAL_MODEL_ENV if mode == "local" else CLOUD_MODEL_ENV
    default = DEFAULT_LOCAL_MODEL if mode == "local" else None
    return (override or "").strip() or os.environ.get(variable, "").strip() or default


def codex_command(mode: str, sandbox: str | None, *options: str, model: str | None = None,
                  managed: bool = False) -> list[str]:
    if mode == "local":
        backend_args = ["-c", 'model_provider="lms_win"']
    elif managed:
        backend_args = ["-c", 'model_provider="openai"']
    else:
        backend_args = ["--profile", "cloud"]
    selected_model = model_for(mode, model)
    if selected_model:
        backend_args.extend(("--model", selected_model))
    sandbox_args = ["--sandbox", sandbox] if sandbox is not None else []
    return [
        "codex",
        "exec",
        "-c", 'approval_policy="never"',
        *sandbox_args,
        "--skip-git-repo-check",
        *backend_args,
        *options,
        "-",
    ]


def run_codex(mode: str, prompt: str, sandbox: str, model: str | None = None) -> int:
    command = codex_command(mode, sandbox, model=model)
    print(f"Makita is running in {mode} mode ({sandbox}).", file=sys.stderr, flush=True)
    try:
        result = subprocess.run(command, cwd=AGENT_DIR, input=prompt, text=True)
    except OSError as error:
        print(f"Could not start Codex ({error}).", file=sys.stderr)
        return 127 if isinstance(error, FileNotFoundError) else 1
    return result.returncode if result.returncode >= 0 else 128 - result.returncode


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, epilog=MODEL_HELP)
    add_config_argument(parser)
    parser.add_argument("mode", choices=("local", "cloud", "auto"))
    parser.add_argument("prompt", help="Task for Makita")
    parser.add_argument("--model", help="Override the model for a local or cloud run")
    parser.add_argument("--edit", action="store_true", help="Use the workspace-write sandbox")
    args = parser.parse_args()
    if not args.prompt.strip():
        parser.error("Provide a non-empty task prompt.")
    if args.mode == "auto" and args.model is not None:
        parser.error("Use the one_off tables or the model environment variables to configure auto mode.")

    models = load_config(parser, args).get("one_off", {})
    sandbox = "workspace-write" if args.edit else "read-only"
    if args.mode != "auto":
        model = args.model if args.model is not None else models.get(args.mode, {}).get("model")
        return run_codex(args.mode, args.prompt, sandbox, model)

    status = run_codex("local", args.prompt, sandbox, models.get("local", {}).get("model"))
    if status == 130 or not sys.stdin.isatty():
        return status

    try:
        reply = input("Run the same task with OpenAI via the cloud profile? [y/N] ")
    except EOFError:
        return status
    if reply.strip().lower() in {"y", "yes"}:
        return run_codex("cloud", args.prompt, sandbox, models.get("cloud", {}).get("model"))
    return status


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print(file=sys.stderr)
        sys.exit(130)
