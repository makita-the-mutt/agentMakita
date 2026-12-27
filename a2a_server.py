#!/usr/bin/env python3
"""Serve Makita over A2A 1.0 JSON-RPC on the local machine."""

import argparse
from collections.abc import Callable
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


def ask_codex(prompt: str, schema: dict | None = None) -> str:
    with tempfile.TemporaryDirectory(prefix="makita-") as directory:
        output = Path(directory) / "reply.txt"
        schema_options = []
        if schema is not None:
            schema_path = Path(directory) / "schema.json"
            schema_path.write_text(json.dumps(schema), encoding="utf-8")
            schema_options = ["--output-schema", str(schema_path)]
        command = codex_command(
            "local", "read-only",
            "--ephemeral", "--ignore-user-config", "--web-search", "disabled",
            "-c", 'model_providers.lms_win.name="LM Studio"',
            "-c", 'model_providers.lms_win.base_url="http://localhost:1234/v1"',
            "-c", 'model_providers.lms_win.wire_api="responses"',
            "--output-last-message", str(output),
            *schema_options,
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


def message_prompt(params: dict) -> str:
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
    return prompt


def agent_message(text: str) -> dict:
    return {"role": "ROLE_AGENT", "messageId": str(uuid4()), "parts": [{"text": text}]}


def dispatch(method: str, params: dict, answer: Callable[[str], str]) -> dict:
    if method == "ListTasks":
        return {"tasks": [], "totalSize": 0, "pageSize": 0, "nextPageToken": ""}
    if method in {"GetTask", "CancelTask", "SubscribeToTask"}:
        raise RpcError(-32001, "Task not found.")
    if method == "SendStreamingMessage":
        raise RpcError(-32004, "Streaming is unavailable. Use SendMessage.")
    if method != "SendMessage":
        raise RpcError(-32601, "Method not found.")
    prompt = message_prompt(params)
    if not INFERENCE_LOCK.acquire(blocking=False):
        raise RpcError(-32000, "Makita is busy. Try again when the current request finishes.")
    try:
        reply = answer(prompt)
    finally:
        INFERENCE_LOCK.release()
    return {"message": agent_message(reply)}


class A2AServer(ThreadingHTTPServer):
    daemon_threads = False

    def __init__(self, port: int, answer: Callable[[str], str], describe: Callable[[int], dict],
                 stream: Callable[[str, Callable[[str], None]], str] | None):
        self.answer = answer
        self.describe = describe
        self.stream = stream
        super().__init__(("127.0.0.1", port), A2AHandler)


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

    def stream_message(self, request_id: str | int, params: dict) -> None:
        prompt = message_prompt(params)
        if not INFERENCE_LOCK.acquire(blocking=False):
            raise RpcError(-32000, "Makita is busy. Try again when the current request finishes.")
        task_id = str(uuid4())
        context_id = str(uuid4())
        write_lock = Lock()
        disconnected = False

        def event(result: dict) -> None:
            nonlocal disconnected
            with write_lock:
                if disconnected:
                    return
                envelope = {"jsonrpc": "2.0", "id": request_id, "result": result}
                try:
                    self.wfile.write(f"data: {json.dumps(envelope)}\n\n".encode())
                    self.wfile.flush()
                except OSError:
                    disconnected = True

        def update(state: str, text: str) -> None:
            message = {**agent_message(text), "taskId": task_id, "contextId": context_id}
            event({"statusUpdate": {
                "taskId": task_id, "contextId": context_id,
                "status": {"state": state, "message": message},
            }})

        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            event({"task": {
                "id": task_id, "contextId": context_id, "status": {"state": "TASK_STATE_WORKING"},
            }})
            try:
                reply = self.server.stream(prompt, lambda text: update("TASK_STATE_WORKING", text))
            except RpcError as error:
                update("TASK_STATE_FAILED", str(error))
            else:
                update("TASK_STATE_COMPLETED", reply)
        except OSError:
            pass
        finally:
            INFERENCE_LOCK.release()

    def do_GET(self) -> None:
        if not self.allowed_host() or self.path != CARD_PATH:
            self.send_error(404)
            return
        self.write_json(self.server.describe(self.server.server_port))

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
            if method == "SendStreamingMessage" and self.server.stream is not None:
                self.stream_message(request_id, params)
                return
            response = {"result": dispatch(method, params, self.server.answer)}
        except (ValueError, RecursionError):
            response = {"error": {"code": -32700, "message": "Could not parse request."}}
        except RpcError as error:
            response = {"error": {"code": error.code, "message": str(error)}}
        self.write_json({"jsonrpc": "2.0", "id": request_id, **response})


def serve(port: int, answer: Callable[[str], str] = ask_codex,
          describe: Callable[[int], dict] = agent_card, *, print_port: bool = False,
          stream: Callable[[str, Callable[[str], None]], str] | None = None) -> None:
    with A2AServer(port, answer, describe, stream) as server:
        if print_port:
            print(server.server_port, flush=True)
        else:
            name = describe(server.server_port)["name"]
            print(f"{name} is listening at http://127.0.0.1:{server.server_port}{RPC_PATH}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--print-port", action="store_true", help="Print only the bound port on startup")
    args = parser.parse_args()
    serve(args.port, print_port=args.print_port)


if __name__ == "__main__":
    main()
