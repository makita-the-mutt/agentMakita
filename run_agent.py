#!/usr/bin/env python3
# Contains the one-off CLI. It runs a task with local inference and OPA lookup authorization.
"""Run a one-off Makita task with local inference and OPA authorization."""

import argparse
import sys
from uuid import uuid4

from a2a_server import RpcError, ask_codex, diagnostic_text
from makita_config import MODEL_HELP, add_config_argument, add_opa_argument, load_config, opa_port
from opa_broker import PolicySession


# Read the task and settings, run local inference with an OPA session, and print the result.
def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, epilog=MODEL_HELP)
    add_config_argument(parser)
    add_opa_argument(parser)
    parser.add_argument("prompt", help="Task for Makita")
    parser.add_argument("--model", help="Override the LM Studio model ID")
    args = parser.parse_args()
    if not args.prompt.strip():
        parser.error("Provide a non-empty task prompt.")

    config = load_config(parser, args)
    settings = config.get("one_off", {})
    model = args.model or settings.get("model") or settings.get("local", {}).get("model")
    policy = PolicySession(opa_port(parser, args, config), str(uuid4()), "standalone")
    try:
        reply = ask_codex(args.prompt, model=model, policy=policy)
    except RpcError as error:
        print(error, file=sys.stderr)
        return 1
    if reply.diagnostics:
        print(diagnostic_text(reply.diagnostics), file=sys.stderr)
    print(reply.text)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print(file=sys.stderr)
        sys.exit(130)
