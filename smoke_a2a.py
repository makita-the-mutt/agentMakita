"""Check request, worker replies, shutdown, and completion on a local agentMakita orchestrator."""

import argparse
from contextlib import closing
import re
import socket
import sys

from a2a_client import A2AClientError, check_local_listener, reply_text, stream_message
from makita_config import add_config_argument, configure_limits, load_config
from orchestrator import request_timeout


# Send two arithmetic tasks with known results and no need for external data.
PROMPT = (
    "Run a synthetic text-only A2A smoke test. Delegate two independent tasks to local workers. "
    "Ask one to add 17 and 25 and the other to add 8 and 9. Use only the numbers in this prompt "
    "and do no lookups. In the final answer include the sum from each worker."
)
# Capture the worker ID and loopback port from a dispatch event.
SENT = re.compile(r"Sending to agentMakita worker (\d+) \(local, [^\n]+\) over A2A on port (\d+):")
# Capture the worker ID from a reply event so it can be matched to its dispatch.
RECEIVED = re.compile(r"Received from agentMakita worker (\d+) over A2A:")


# Check worker replies, shutdown, closed ports, and final sums. Return a reason if any check fails.
def check_smoke(events):
    sent = {}
    received = set()
    stopped = False
    for event in events:
        result = event.get("result", {})
        if "task" in result:
            continue
        status = result["statusUpdate"]["status"]
        text = reply_text({"result": {"message": status["message"]}})
        if status["state"] == "TASK_STATE_FAILED":
            return "The orchestrator reported a failed request."
        if status["state"] == "TASK_STATE_COMPLETED":
            if len(sent) < 2 or sent.keys() != received or not stopped:
                return "The stream did not confirm two worker replies and shutdown."
            if not re.search(r"\b42\b", text) or not re.search(r"\b17\b", text):
                return "The final answer is missing an expected sum."
            for port in sent.values():
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=2):
                        return "A worker's loopback port still accepts connections."
                except ConnectionRefusedError:
                    continue
            return None
        if match := SENT.match(text):
            sent[match[1]] = int(match[2])
        if match := RECEIVED.match(text):
            received.add(match[1])
        if text.startswith("Workers have stopped."):
            stopped = True
    return "The stream ended without completing the request."


# Verify the loopback listener, send the synthetic request, and report the smoke test result.
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_config_argument(parser)
    parser.add_argument("--port", type=int, choices=range(1, 65536), metavar="PORT")
    args = parser.parse_args()
    config = load_config(parser, args)
    configure_limits(config)
    settings = config["orchestrator"]
    if args.port is None:
        args.port = settings["port"]
    timeout = request_timeout(settings["worker_timeout_seconds"])
    try:
        check_local_listener(args.port)
    except A2AClientError:
        print("Could not verify a local agentMakita listener on the requested port.", file=sys.stderr)
        return 1
    try:
        with closing(stream_message(args.port, PROMPT, timeout)) as events:
            failure = check_smoke(events)
    except (A2AClientError, OSError, ValueError, KeyError, TypeError):
        failure = "Could not verify the orchestrator's A2A stream or worker ports."
    if failure:
        print(failure, file=sys.stderr)
        return 1
    print("A2A smoke test passed. Two or more workers replied, their ports closed, and the final answer contained both sums.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
