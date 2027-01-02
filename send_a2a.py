#!/usr/bin/env python3
# Contains the A2A command-line client. It sends text to a local listener and displays progress and replies.
"""Send text to agentMakita. Hosted Codex handles planning, workers and synthesis by default."""

import argparse
from contextlib import closing
import json
import sys
from unicodedata import category

from a2a_client import A2AClientError, client_chat, listener_options, reply_text, send_message, stream_message
from a2a_server import valid_chat_name
from makita_config import add_config_argument, configure_limits, limit, load_config
from orchestrator import request_timeout


# Escape control and formatting characters while preserving newlines and tabs.
def terminal_text(text: str) -> str:
    return "".join(
        char if char in "\n\t" or category(char) not in {"Cc", "Cf"} else ascii(char)[1:-1]
        for char in text
    )


# Print streamed progress and return the final reply, with a fallback for listeners without streaming.
def show_stream(port: int, prompt: str, timeout: int, *, public_planning: bool, chat: dict | None = None) -> str:
    with closing(stream_message(port, prompt, timeout, public_planning=public_planning, chat=chat)) as messages:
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
    return reply_text(send_message(port, prompt, timeout, public_planning=public_planning, chat=chat))


# Read the message and display options, check the local listener, and send the A2A request.
def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_config_argument(parser)
    parser.add_argument("text", nargs="?", help="Quoted text, or - to read from stdin")
    parser.add_argument("--port", type=int)
    parser.add_argument("--json", action="store_true", help="Print one non-streaming A2A response as JSON")
    parser.add_argument("--no-progress", action="store_true", help="Print only the final text answer")
    memory = parser.add_mutually_exclusive_group()
    memory.add_argument("--no-memory", action="store_true", help="Skip reading and saving this conversation")
    memory.add_argument("--new-chat", action="store_true",
                        help="Start without prior context and replace this mode's active chat after success")
    memory.add_argument("--archive-chat", metavar="NAME",
                        help="Save a named copy of the active chat without sending a prompt")
    memory.add_argument("--resume-chat", metavar="NAME",
                        help="Continue a named archive with a prompt and make the result active after success")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--local", dest="cloud", action="store_false",
                      help="Run planning, workers and synthesis locally. Use this for private messages.")
    mode.add_argument("--cloud", action="store_true",
                      help="Use hosted Codex for all roles (default on the orchestrator). Use only for public messages.")
    mode.add_argument("--local-planning", dest="cloud", action="store_false", help=argparse.SUPPRESS)
    mode.add_argument("--public-planning", dest="cloud", action="store_true", help=argparse.SUPPRESS)
    parser.set_defaults(cloud=None)
    args = parser.parse_args()
    config = load_config(parser, args)
    configure_limits(config)
    name = args.archive_chat if args.archive_chat is not None else args.resume_chat
    if name is not None and not valid_chat_name(name):
        parser.error(f"Use 1-{limit('memory', 'max_chat_name_length')} ASCII letters, digits, "
                     "underscores or hyphens, starting with a letter or digit.")
    if args.archive_chat:
        if args.text is not None:
            parser.error("--archive-chat takes a name only. Omit the message.")
        # A2A requires a nonempty text part. The orchestrator handles the metadata before inference.
        prompt = "Archive the active conversation."
    else:
        if args.text is None and sys.stdin.isatty():
            parser.error("Provide text or pipe it into this command.")
        prompt = sys.stdin.read(limit("a2a", "max_request_kib") * 1024 + 1) if args.text in (None, "-") else args.text
        if not prompt.strip():
            parser.error("Provide a non-empty message.")
    settings = config["orchestrator"]
    port = settings["port"] if args.port is None else args.port
    timeout = request_timeout(settings["worker_timeout_seconds"])

    try:
        if name and not config["memory"]["named_conversations"]:
            raise A2AClientError("Named conversations are disabled on this client.")
        cloud, supports_chat = listener_options(port, public_planning=args.cloud, require_named=name is not None)
        use_memory = settings["persistent_memory"] and supports_chat and not args.no_memory
        if (args.new_chat or name) and not use_memory:
            raise A2AClientError("This option requires persistent memory enabled on both the client and listener.")
        chat = client_chat(port, cloud, args.new_chat) if use_memory else None
        if name:
            chat["archive" if args.archive_chat else "resume"] = name
        if args.json or args.no_progress:
            reply = send_message(port, prompt, timeout, public_planning=cloud, chat=chat)
            if args.json:
                print(json.dumps(reply, indent=2, ensure_ascii=False))
                return int("error" in reply)
            answer = reply_text(reply)
        else:
            answer = show_stream(port, prompt, timeout, public_planning=cloud, chat=chat)
        print(terminal_text(answer))
    except KeyboardInterrupt:
        print("\nRequest cancelled.", file=sys.stderr)
        return 130
    except (A2AClientError, AttributeError, KeyError, TypeError) as error:
        print(f"Could not get a reply from agentMakita ({terminal_text(str(error))}).", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
