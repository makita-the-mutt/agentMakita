#!/usr/bin/env python3
"""Send text to Makita as an A2A message and print its reply."""

import argparse
from http.client import HTTPConnection, HTTPException
import json
import sys
from uuid import uuid4

from a2a_server import INFERENCE_TIMEOUT, MAX_BODY, PORT, RPC_PATH, VERSION


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("text", nargs="?", help="Quoted text, or - to read from stdin")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--json", action="store_true", help="Print the full A2A response")
    args = parser.parse_args()
    if args.text is None and sys.stdin.isatty():
        parser.error("Provide text or pipe it into this command.")
    prompt = sys.stdin.read(MAX_BODY + 1) if args.text in (None, "-") else args.text
    if not prompt.strip():
        parser.error("Provide a non-empty message.")

    request_id = str(uuid4())
    request = {
        "jsonrpc": "2.0", "id": request_id, "method": "SendMessage",
        "params": {"message": {
            "role": "ROLE_USER", "messageId": str(uuid4()), "parts": [{"text": prompt}],
        }},
    }
    body = json.dumps(request, ensure_ascii=False).encode()
    if len(body) > MAX_BODY:
        parser.error("The A2A request exceeds 64 KiB. Shorten the message.")

    connection = HTTPConnection("127.0.0.1", args.port, timeout=INFERENCE_TIMEOUT + 15)
    try:
        connection.request("POST", RPC_PATH, body, {
            "Content-Type": "application/json", "A2A-Version": VERSION,
        })
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError(f"HTTP {response.status} {response.reason}")
        reply = json.load(response)
        if reply["jsonrpc"] != "2.0" or reply["id"] != request_id:
            raise ValueError("Unexpected JSON-RPC response.")
        if args.json:
            print(json.dumps(reply, indent=2, ensure_ascii=False))
        if "error" in reply:
            if not args.json:
                print(reply["error"]["message"], file=sys.stderr)
            return 1
        if not args.json:
            print("\n".join(part["text"] for part in reply["result"]["message"]["parts"]))
    except (OSError, HTTPException, ValueError, KeyError, TypeError) as error:
        print(f"Could not get a reply from Makita ({error}).", file=sys.stderr)
        return 1
    finally:
        connection.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
