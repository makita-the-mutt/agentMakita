"""Send A2A messages to local Makita endpoints."""

from contextlib import contextmanager
from http.client import HTTPConnection, HTTPException
import json
from uuid import uuid4

from a2a_server import MAX_BODY, RPC_PATH, VERSION


class A2AClientError(Exception):
    pass


@contextmanager
def request_message(port: int, prompt: str, timeout: float, method: str):
    request_id = str(uuid4())
    request = {
        "jsonrpc": "2.0", "id": request_id, "method": method,
        "params": {"message": {
            "role": "ROLE_USER", "messageId": str(uuid4()), "parts": [{"text": prompt}],
        }},
    }
    body = json.dumps(request, ensure_ascii=False).encode()
    if len(body) > MAX_BODY:
        raise A2AClientError("The A2A request exceeds 64 KiB. Shorten the message.")

    connection = HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        connection.request("POST", RPC_PATH, body, {
            "Content-Type": "application/json", "A2A-Version": VERSION,
        })
        response = connection.getresponse()
        if response.status != 200:
            raise A2AClientError(f"HTTP {response.status} {response.reason}")
        yield response, request_id
    except (OSError, HTTPException, ValueError, RecursionError) as error:
        raise A2AClientError(str(error)) from error
    finally:
        connection.close()


def check_envelope(reply: dict, request_id: str) -> dict:
    if not isinstance(reply, dict) or reply.get("jsonrpc") != "2.0" or reply.get("id") != request_id:
        raise A2AClientError("Unexpected JSON-RPC response.")
    return reply


def send_message(port: int, prompt: str, timeout: float) -> dict:
    with request_message(port, prompt, timeout, "SendMessage") as (response, request_id):
        return check_envelope(json.load(response), request_id)


def stream_message(port: int, prompt: str, timeout: float):
    with request_message(port, prompt, timeout, "SendStreamingMessage") as (response, request_id):
        if response.headers.get_content_type() != "text/event-stream":
            yield check_envelope(json.load(response), request_id)
            return
        data = []
        for line in response:
            if line.startswith(b"data:"):
                data.append(line[5:].strip())
            elif not line.strip() and data:
                yield check_envelope(json.loads(b"\n".join(data)), request_id)
                data.clear()


def reply_text(reply: dict) -> str:
    try:
        if "error" in reply:
            raise A2AClientError(reply["error"]["message"])
        message = reply["result"]["message"]
        if message["role"] != "ROLE_AGENT":
            raise ValueError
        return "\n".join(part["text"] for part in message["parts"])
    except (KeyError, TypeError, ValueError):
        raise A2AClientError("Unexpected A2A message.") from None
