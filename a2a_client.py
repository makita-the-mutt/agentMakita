"""Send A2A messages to local Makita endpoints."""

from contextlib import contextmanager
from http.client import HTTPConnection, HTTPException
import json
from uuid import uuid4

from a2a_server import CARD_PATH, CLOUD_CONSENT, CLOUD_EXTENSION, DIAGNOSTIC_PART, MAX_BODY, RPC_PATH, VERSION


class A2AClientError(Exception):
    pass


def cloud_routes(port: int) -> list[str]:
    connection = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("GET", CARD_PATH)
        response = connection.getresponse()
        if response.status != 200:
            raise A2AClientError(f"Could not read the Agent Card (HTTP {response.status}).")
        card = json.loads(response.read(MAX_BODY + 1))
        for extension in card["capabilities"].get("extensions", []):
            if extension.get("uri") == CLOUD_EXTENSION:
                routes = extension["params"]["routes"]
                if (not isinstance(routes, list) or any(not isinstance(route, str) for route in routes)
                        or extension.get("required") is not bool(routes)):
                    raise ValueError("Invalid cloud route declaration.")
                return routes
        return []
    except (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError, RecursionError) as error:
        raise A2AClientError(f"Could not check the listener's cloud routes ({error}).") from error
    finally:
        connection.close()


@contextmanager
def request_message(port: int, prompt: str, timeout: float, method: str, *, allow_cloud: bool = False,
                    worker_token: str | None = None):
    request_id = str(uuid4())
    request = {
        "jsonrpc": "2.0", "id": request_id, "method": method,
        "params": {"message": {
            "role": "ROLE_USER", "messageId": str(uuid4()), "parts": [{"text": prompt}],
        }},
    }
    headers = {"Content-Type": "application/json", "A2A-Version": VERSION}
    if worker_token:
        headers["Authorization"] = f"Bearer {worker_token}"
    if allow_cloud:
        request["params"]["metadata"] = {CLOUD_CONSENT: True}
        headers["A2A-Extensions"] = CLOUD_EXTENSION
    body = json.dumps(request, ensure_ascii=False).encode()
    if len(body) > MAX_BODY:
        raise A2AClientError("The A2A request exceeds 64 KiB. Shorten the message.")

    connection = HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        connection.request("POST", RPC_PATH, body, headers)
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


def send_message(port: int, prompt: str, timeout: float, *, allow_cloud: bool = False,
                 worker_token: str | None = None) -> dict:
    with request_message(port, prompt, timeout, "SendMessage", allow_cloud=allow_cloud,
                         worker_token=worker_token) as (response, request_id):
        return check_envelope(json.load(response), request_id)


def stream_message(port: int, prompt: str, timeout: float, *, allow_cloud: bool = False):
    with request_message(port, prompt, timeout, "SendStreamingMessage", allow_cloud=allow_cloud) as (response, request_id):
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


def reply_text(reply: dict, *, diagnostics: list[str] | None = None) -> str:
    try:
        if "error" in reply:
            raise A2AClientError(reply["error"]["message"])
        message = reply["result"]["message"]
        if message["role"] != "ROLE_AGENT":
            raise ValueError
        texts = []
        notes = []
        for part in message["parts"]:
            text = part["text"]
            if not isinstance(text, str):
                raise ValueError
            part_notes = part.get("metadata", {}).get(DIAGNOSTIC_PART)
            if diagnostics is not None and isinstance(part_notes, list) and all(
                isinstance(note, str) for note in part_notes
            ):
                notes.extend(part_notes)
            else:
                texts.append(text)
        if diagnostics is not None:
            diagnostics.extend(notes)
        return "\n".join(texts)
    except (AttributeError, KeyError, TypeError, ValueError):
        raise A2AClientError("Unexpected A2A message.") from None
