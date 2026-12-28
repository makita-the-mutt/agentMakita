#!/usr/bin/env python3
"""Send text to Makita as an A2A message and print its reply."""

import argparse
from contextlib import closing
import json
import sys
from unicodedata import category

from a2a_client import A2AClientError, cloud_routes, reply_text, send_message, stream_message
from a2a_server import MAX_BODY
from makita_config import add_config_argument, load_config
from orchestrator import PORT, REQUEST_TIMEOUT


def terminal_text(text: str) -> str:
    return "".join(
        char if char in "\n\t" or category(char) not in {"Cc", "Cf"} else ascii(char)[1:-1]
        for char in text
    )


def show_stream(port: int, prompt: str, *, allow_cloud: bool = False) -> str:
    with closing(stream_message(port, prompt, REQUEST_TIMEOUT, allow_cloud=allow_cloud)) as messages:
        for event in messages:
            if event.get("error", {}).get("code") == -32004:
                break
            result = event.get("result", {})
            if "task" in result:
                continue
            if "statusUpdate" not in result:
                return reply_text(event)
            status = result["statusUpdate"]["status"]
            text = reply_text({"result": {"message": status["message"]}})
            if status["state"] == "TASK_STATE_COMPLETED":
                return text
            if status["state"] == "TASK_STATE_FAILED":
                raise A2AClientError(terminal_text(text))
            print(terminal_text(text), file=sys.stderr, flush=True)
        else:
            raise A2AClientError("The A2A stream ended without a final answer.")
    return reply_text(send_message(port, prompt, REQUEST_TIMEOUT, allow_cloud=allow_cloud))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_config_argument(parser)
    parser.add_argument("text", nargs="?", help="Quoted text, or - to read from stdin")
    parser.add_argument("--port", type=int)
    parser.add_argument("--json", action="store_true", help="Print one non-streaming A2A response as JSON")
    parser.add_argument("--no-progress", action="store_true", help="Print only the final text answer")
    parser.add_argument("--allow-cloud", action="store_true", help="Approve cloud use for this non-interactive request")
    args = parser.parse_args()
    if args.text is None and sys.stdin.isatty():
        parser.error("Provide text or pipe it into this command.")
    prompt = sys.stdin.read(MAX_BODY + 1) if args.text in (None, "-") else args.text
    if not prompt.strip():
        parser.error("Provide a non-empty message.")
    port = args.port
    if port is None:
        port = load_config(parser, args).get("orchestrator", {}).get("port", PORT)

    try:
        routes = cloud_routes(port)
        if routes:
            print(f"OpenAI cloud inference is enabled for {terminal_text(', '.join(routes))}. "
                  "The task or parts of it may be sent to OpenAI.", file=sys.stderr)
            if sys.stdin.isatty():
                print("Is this task safe to share with OpenAI? [y/N] ", end="", file=sys.stderr, flush=True)
                if sys.stdin.readline().strip().lower() not in {"y", "yes"}:
                    print("Request cancelled.", file=sys.stderr)
                    return 1
            elif not args.allow_cloud:
                raise A2AClientError("Cloud confirmation is required. Use --allow-cloud for a non-interactive request.")
        if args.json:
            reply = send_message(port, prompt, REQUEST_TIMEOUT, allow_cloud=bool(routes))
            print(json.dumps(reply, indent=2, ensure_ascii=False))
            return int("error" in reply)
        answer = (reply_text(send_message(port, prompt, REQUEST_TIMEOUT, allow_cloud=bool(routes)))
                  if args.no_progress else show_stream(port, prompt, allow_cloud=bool(routes)))
        print(terminal_text(answer))
    except KeyboardInterrupt:
        print("\nRequest cancelled.", file=sys.stderr)
        return 130
    except (A2AClientError, AttributeError, KeyError, TypeError) as error:
        print(f"Could not get a reply from Makita ({terminal_text(str(error))}).", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
