# Contains the loopback A2A HTTP client. It sends requests and decodes replies and progress events.
"""Send A2A messages to local agentMakita endpoints."""

from contextlib import contextmanager
from http.client import HTTPConnection, HTTPException
import json
from uuid import uuid4

from makita_config import limit
from a2a_server import (
    CARD_PATH, CHAT, CHAT_ID, DIAGNOSTIC_PART, PUBLIC_PLANNING, RPC_PATH, VERSION,
    chat_directory, read_private, write_private,
)


class A2AClientError(Exception):
    pass


# Resolve the requested route before sending any prompt. Standalone agents have no planner.
def check_local_listener(port: int, *, public_planning: bool | None = False) -> bool:
    return listener_options(port, public_planning=public_planning)[0]


def listener_options(port: int, *, public_planning: bool | None, require_named: bool = False) -> tuple[bool, bool]:
    connection = HTTPConnection("127.0.0.1", port, timeout=limit("a2a", "agent_card_timeout_seconds"))
    try:
        connection.request("GET", CARD_PATH)
        response = connection.getresponse()
        if response.status != 200:
            raise A2AClientError(f"Could not read the Agent Card (HTTP {response.status}).")
        card = json.loads(response.read(64 * 1024 + 1))
        extensions = card["capabilities"].get("extensions", [])
        for extension in extensions:
            if extension.get("uri") == "urn:agentmakita:cloud-consent" and extension.get("required") is not False:
                raise A2AClientError("This listener requires cloud inference. Restart it with the current agentMakita code.")
        if public_planning is None:
            public_planning = card.get("name") != "agentMakita"
        if public_planning and not any(extension.get("uri") == PUBLIC_PLANNING for extension in extensions):
            raise A2AClientError("Cloud planning is unavailable on this listener. "
                                 "Use --local or select a cloud-capable orchestrator.")
        chat = next((extension for extension in extensions if extension.get("uri") == CHAT), None)
        if require_named and (not chat or chat.get("params", {}).get("namedConversations") is not True):
            raise A2AClientError("This listener does not support named conversations or has disabled them.")
        return public_planning, chat is not None
    except (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError, RecursionError) as error:
        raise A2AClientError(f"Could not check the listener's cloud routes ({error}).") from error
    finally:
        connection.close()


def client_chat(port: int, cloud: bool, new: bool) -> dict:
    """Keep a private random conversation identifier across CLI invocations."""
    try:
        directory = chat_directory(port, cloud)
        path = directory / "client"
        if not path.exists():
            try:
                write_private(path, uuid4().hex.encode())
            except FileExistsError:
                pass
        identifier = read_private(path, 33).decode("ascii")
        if not CHAT_ID.fullmatch(identifier):
            raise ValueError
        return {"id": identifier, "new": new}
    except (OSError, ValueError):
        raise A2AClientError("Cannot access the private chat identifier. Use --no-memory to bypass it.") from None


# Open a size-limited JSON-RPC request, yield its response and ID, and close the connection afterward.
@contextmanager
def request_message(port: int, prompt: str, timeout: float, method: str, *,
                    worker_token: str | None = None, public_planning: bool = False, chat: dict | None = None):
    request_id = str(uuid4())
    request = {
        "jsonrpc": "2.0", "id": request_id, "method": method,
        "params": {"message": {
            "role": "ROLE_USER", "messageId": str(uuid4()), "parts": [{"text": prompt}],
        }},
    }
    if public_planning:
        request["params"]["metadata"] = {PUBLIC_PLANNING: True}
    if chat is not None:
        request["params"].setdefault("metadata", {})[CHAT] = chat
    headers = {"Content-Type": "application/json", "A2A-Version": VERSION}
    if worker_token:
        headers["Authorization"] = f"Bearer {worker_token}"
    body = json.dumps(request, ensure_ascii=False).encode()
    request_kib = limit("a2a", "max_request_kib")
    if len(body) > request_kib * 1024:
        raise A2AClientError(f"The A2A request exceeds {request_kib} KiB. Shorten the message.")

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


# Verify that a JSON-RPC response uses version 2.0 and matches the request ID.
def check_envelope(reply: dict, request_id: str) -> dict:
    if not isinstance(reply, dict) or reply.get("jsonrpc") != "2.0" or reply.get("id") != request_id:
        raise A2AClientError("Unexpected JSON-RPC response.")
    return reply


# Send a non-streaming message and return its validated JSON-RPC response.
def send_message(port: int, prompt: str, timeout: float, *,
                 worker_token: str | None = None, public_planning: bool = False, chat: dict | None = None) -> dict:
    with request_message(port, prompt, timeout, "SendMessage",
                         worker_token=worker_token, public_planning=public_planning, chat=chat) as (response, request_id):
        return check_envelope(json.load(response), request_id)


# Yield validated server-sent events, or one JSON response if the server returns JSON.
def stream_message(port: int, prompt: str, timeout: float, *, public_planning: bool = False, chat: dict | None = None):
    with request_message(port, prompt, timeout, "SendStreamingMessage",
                         public_planning=public_planning, chat=chat) as (response, request_id):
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


# Extract agent text and optionally collect diagnostic metadata in the supplied list.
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
