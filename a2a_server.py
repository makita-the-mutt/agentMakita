#!/usr/bin/env python3
"""Serve Makita over A2A 1.0 JSON-RPC on the local machine."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import tempfile
from threading import Lock
from uuid import uuid4

from run_agent import AGENT_DIR, codex_command

VERSION = "1.0"
PORT = 8765
RPC_PATH = "/a2a"
CARD_PATH = "/.well-known/agent-card.json"
MAX_BODY = 65536
INFERENCE_TIMEOUT = 180
INFERENCE_LOCK = Lock()


class RpcError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


def agent_card(port: int) -> dict:
    return {
        "name": "Makita",
        "description": "Local Codex agent powered by gpt-oss-20b through LM Studio.",
        "version": "1.0.0",
        "supportedInterfaces": [{
            "url": f"http://127.0.0.1:{port}{RPC_PATH}",
            "protocolBinding": "JSONRPC",
            "protocolVersion": VERSION,
        }],
        "capabilities": {"streaming": False, "pushNotifications": False},
        "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["text/plain"],
        "skills": [{
            "id": "local-assistant",
            "name": "Local assistant",
            "description": "Answer questions and perform read-only local tasks.",
            "tags": ["codex", "local"],
            "examples": ["Summarize disk usage."],
        }],
    }


def ask_codex(prompt: str) -> str:
    with tempfile.TemporaryDirectory(prefix="makita-") as directory:
        output = Path(directory) / "reply.txt"
        command = codex_command(
            "local", "read-only",
            "--ephemeral", "--ignore-user-config", "--web-search", "disabled",
            "-c", 'model_providers.lms_win.name="LM Studio"',
            "-c", 'model_providers.lms_win.base_url="http://localhost:1234/v1"',
            "-c", 'model_providers.lms_win.wire_api="responses"',
            "--output-last-message", str(output),
        )
        try:
            result = subprocess.run(
                command, input=prompt, text=True, cwd=AGENT_DIR,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=INFERENCE_TIMEOUT,
            )
            answer = output.read_text(encoding="utf-8").strip() if result.returncode == 0 else ""
        except subprocess.TimeoutExpired:
            raise RpcError(-32603, "The local Codex run timed out.") from None
        except (OSError, UnicodeError):
            answer = ""
        if not answer:
            raise RpcError(-32603, "No reply from local Codex. Check that LM Studio is serving gpt-oss-20b.")
        return answer


def dispatch(method: str, params: dict) -> dict:
    if method == "ListTasks":
        return {"tasks": [], "totalSize": 0, "pageSize": 0, "nextPageToken": ""}
    if method in {"GetTask", "CancelTask", "SubscribeToTask"}:
        raise RpcError(-32001, "Task not found. Makita returns direct messages.")
    if method == "SendStreamingMessage":
        raise RpcError(-32004, "Streaming is unavailable. Use SendMessage.")
    if method != "SendMessage":
        raise RpcError(-32601, "Method not found.")

    message = params.get("message")
    if not isinstance(message, dict) or message.get("role") != "ROLE_USER":
        raise RpcError(-32602, "Expected a user message.")
    message_id = message.get("messageId")
    if not isinstance(message_id, str) or not message_id.strip():
        raise RpcError(-32602, "A messageId is required.")
    if message.get("taskId"):
        raise RpcError(-32001, "Task not found. Send a new message without taskId.")
    parts = message.get("parts")
    if not isinstance(parts, list) or not parts:
        raise RpcError(-32602, "At least one text part is required.")
    if any(not isinstance(part, dict) or not isinstance(part.get("text"), str) for part in parts):
        raise RpcError(-32005, "Makita accepts text parts only.")
    prompt = "\n".join(part["text"] for part in parts)
    if not prompt.strip():
        raise RpcError(-32602, "The message text is empty.")

    if not INFERENCE_LOCK.acquire(blocking=False):
        raise RpcError(-32000, "Makita is busy. Try again when the current request finishes.")
    try:
        answer = ask_codex(prompt)
    finally:
        INFERENCE_LOCK.release()
    return {"message": {
        "role": "ROLE_AGENT", "messageId": str(uuid4()), "parts": [{"text": answer}],
    }}


class A2AHandler(BaseHTTPRequestHandler):
    timeout = 10

    def log_message(self, format, *args):
        # Request paths and content may contain private text.
        pass

    def allowed_host(self) -> bool:
        port = self.server.server_port
        return self.headers.get("Host") in {f"127.0.0.1:{port}", f"localhost:{port}"}

    def write_json(self, body: dict) -> None:
        payload = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:
        if not self.allowed_host() or self.path != CARD_PATH:
            self.send_error(404)
            return
        self.write_json(agent_card(self.server.server_port))

    def do_POST(self) -> None:
        if not self.allowed_host() or self.path != RPC_PATH:
            self.send_error(404)
            return
        if self.headers.get("Origin") is not None:
            self.send_error(403)
            return
        if self.headers.get_content_type() != "application/json":
            self.send_error(415)
            return

        request_id = None
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_BODY:
                raise RpcError(-32600, "Invalid request size.")
            request = json.loads(self.rfile.read(length))
            if not isinstance(request, dict) or request.get("jsonrpc") != "2.0":
                raise RpcError(-32600, "Expected a JSON-RPC 2.0 request.")
            if type(request.get("id")) not in (int, str):
                raise RpcError(-32600, "A numeric or string request id is required.")
            request_id = request["id"]
            version = self.headers.get("A2A-Version", VERSION)
            if version != VERSION:
                raise RpcError(-32009, "Makita supports A2A version 1.0.")
            method = request.get("method")
            params = request.get("params", {})
            if not isinstance(method, str) or not isinstance(params, dict):
                raise RpcError(-32600, "Expected a method and object params.")
            response = {"result": dispatch(method, params)}
        except (ValueError, RecursionError):
            response = {"error": {"code": -32700, "message": "Could not parse request."}}
        except RpcError as error:
            response = {"error": {"code": error.code, "message": str(error)}}
        self.write_json({"jsonrpc": "2.0", "id": request_id, **response})


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", args.port), A2AHandler) as server:
        print(f"Makita is listening at http://127.0.0.1:{server.server_port}{RPC_PATH}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
