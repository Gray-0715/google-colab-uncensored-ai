"""Loopback OpenAI API for OpenCode and Harness, with a private Colab transport."""

from __future__ import annotations

import hmac
import json
import re
import socket
import threading
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

import websocket

from muse_dsh import ALIAS, PLACEHOLDER

HOST = "127.0.0.1"
PORT = 8080
MAX_REQUEST = 16 * 1024 * 1024
IMAGE_BLOCK_TYPES = {"image_url", "input_image", "image"}
IMAGE_OMITTED_TEXT = (
    "[Image omitted: active Muse Colab runtime is text-only (no mmproj loaded). "
    "Do not take or retry screenshots; use DOM/UI-tree/OCR/text checks instead.]"
)
ROUTES = {("GET", "/v1/models"), ("POST", "/v1/chat/completions")}
CONTENT_TYPES = {"application/json", "text/event-stream", "text/plain"}
OPENCODE_KEY = "sk-colab-local"
WORKFLOW = "muse-colab-manual-v1"
CONTEXTS = {"Q2_K": {16384}, "Q4_K_M": {32768, 65536}, "Q8_0": {65536, 131072}}
STAGES = {"loading", "ready", "error", "shutting_down"}
UNSUPPORTED_SCHEMA = {"pattern", "patternProperties", "format", "minLength", "maxLength", "propertyNames"}
SCHEMA_MAPS = {"properties", "$defs", "definitions", "dependentSchemas"}
SCHEMA_BRANCHES = {
    "allOf", "anyOf", "oneOf", "not", "if", "then", "else", "items", "prefixItems", "contains",
    "additionalProperties", "additionalItems", "unevaluatedItems", "unevaluatedProperties",
}


def clean_schema(schema):
    if isinstance(schema, list):
        return [clean_schema(value) for value in schema]
    if not isinstance(schema, dict):
        return schema
    clean = {}
    for key, value in schema.items():
        if key in UNSUPPORTED_SCHEMA:
            continue
        if key in SCHEMA_MAPS and isinstance(value, dict):
            value = {name: clean_schema(nested) for name, nested in value.items()}
        elif key in SCHEMA_BRANCHES:
            value = clean_schema(value)
        clean[key] = value
    return clean


def sanitize_tools(body):
    tools = body.get("tools")
    if isinstance(tools, list):
        for tool in tools:
            function = tool.get("function") if isinstance(tool, dict) else None
            if isinstance(function, dict) and "parameters" in function:
                function["parameters"] = clean_schema(function["parameters"])


def _strip_image_items(items):
    """Replace multimodal image blocks in a content list with a text placeholder."""
    if not isinstance(items, list):
        return items, 0
    replaced = 0
    cleaned = []
    for item in items:
        if isinstance(item, dict) and (item.get("type") in IMAGE_BLOCK_TYPES or "image_url" in item):
            cleaned.append({"type": "text", "text": IMAGE_OMITTED_TEXT})
            replaced += 1
        elif isinstance(item, dict) and isinstance(item.get("content"), list):
            nested, nested_count = _strip_image_items(item["content"])
            if nested_count:
                item = dict(item, content=nested)
                replaced += nested_count
            cleaned.append(item)
        else:
            cleaned.append(item)
    return cleaned, replaced


def sanitize_messages(body, *, vision_enabled=False):
    """Prevent llama-server 'image input is not supported' crashes on text-only runtimes."""
    if vision_enabled:
        return 0
    messages = body.get("messages")
    if not isinstance(messages, list):
        return 0
    total = 0
    for message in messages:
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if isinstance(content, list):
            cleaned, count = _strip_image_items(content)
            if count:
                message["content"] = cleaned
                total += count
    return total


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Relay:
    def __init__(self, manifest: dict, run_id: str):
        if not isinstance(manifest, dict):
            raise ValueError("The Colab session returned invalid connection details.")
        origin = manifest.get("origin", "")
        bearer = manifest.get("bearer", "")
        hostname = r"https://[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.trycloudflare\.com"
        if (not isinstance(run_id, str) or not re.fullmatch(r"[0-9a-f]{32}", run_id)
                or manifest.get("run_id") != run_id or manifest.get("version") != 1
                or manifest.get("workflow") != WORKFLOW
                or not isinstance(origin, str) or not re.fullmatch(hostname, origin)
                or not isinstance(bearer, str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", bearer)):
            raise ValueError("The Colab session returned invalid connection details.")
        self.origin = origin
        self.run_id = run_id
        self.headers = {"Authorization": "Bearer " + bearer, "X-Muse-Run-Id": run_id}
        self.opener = build_opener(NoRedirect())

    def health(self) -> dict:
        request = Request(self.origin + "/health", headers=self.headers)
        with self.opener.open(request, timeout=5) as response:
            metadata = json.loads(response.read(65536))
        if (not isinstance(metadata, dict) or metadata.get("version") != 1
                or metadata.get("run_id") != self.run_id or metadata.get("workflow") != WORKFLOW):
            raise ValueError("The Colab health check referred to a different run.")
        if metadata.get("stage") not in STAGES:
            raise ValueError("The Colab health check returned an invalid stage.")
        if metadata.get("stage") == "ready" and (
            metadata.get("alias") != ALIAS
            or metadata.get("context") not in CONTEXTS.get(metadata.get("quant"), set())
            or metadata.get("fallback_warning") is not (metadata.get("quant") == "Q2_K")
            or not isinstance(metadata.get("gpu"), str) or not metadata["gpu"].strip()
        ):
            raise ValueError("Colab reported unexpected model metadata.")
        return metadata

    def shutdown(self) -> bool:
        request = Request(self.origin + "/shutdown", headers=self.headers, method="POST", data=b"")
        try:
            with self.opener.open(request, timeout=5) as response:
                return response.status == 202
        except (OSError, URLError):
            return False

    def connect(self):
        return websocket.create_connection(
            "wss://" + self.origin.removeprefix("https://") + "/relay",
            header=self.headers, timeout=8, suppress_origin=True, enable_multithread=True,
            redirect_limit=0,
        )


class Bridge(ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.allow_reuse_address = False
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def __init__(self, relay: Relay | None = None, port: int = PORT):
        self.relay = relay
        self.vision_enabled = False
        self.stripped_images = 0
        self.connections = set()
        self.active_lock = threading.Lock()
        self.closed = False
        super().__init__((HOST, port), BridgeRequest)
        self.thread = threading.Thread(target=self.serve_forever, daemon=True)
        self.thread.start()

    def record_stripped_images(self, count: int):
        if count:
            with self.active_lock:
                self.stripped_images += count

    def set_vision_from_models(self, payload: dict):
        models = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(models, list) or not models:
            return
        arch = models[0].get("architecture") if isinstance(models[0], dict) else None
        modalities = arch.get("input_modalities") if isinstance(arch, dict) else None
        if isinstance(modalities, list):
            self.vision_enabled = "image" in modalities

    def add(self, connection):
        with self.active_lock:
            if self.closed:
                raise OSError("Bridge is shutting down")
            self.connections.add(connection)

    def remove(self, connection):
        with self.active_lock:
            self.connections.discard(connection)

    def close(self):
        with self.active_lock:
            self.closed = True
            connections = tuple(self.connections)
        for connection in connections:
            with suppress(OSError):
                connection.shutdown()
        self.shutdown()
        self.server_close()
        self.thread.join(timeout=2)


class BridgeRequest(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(30)

    def log_message(self, *_):
        pass

    def do_GET(self):
        self.forward()

    def do_POST(self):
        self.forward()

    def forward(self):
        valid_host = f"{HOST}:{self.server.server_port}"
        auth = self.headers.get("Authorization", "").encode("utf-8")
        if (self.headers.get("Host") != valid_host or self.headers.get("Origin")
                or not any(hmac.compare_digest(auth, f"Bearer {key}".encode())
                           for key in (OPENCODE_KEY, PLACEHOLDER))):
            self.send_error(401, "Local inference credentials required")
            return
        if (self.command, self.path) not in ROUTES:
            self.send_error(404, "Unsupported inference route")
            return
        relay = self.server.relay
        if relay is None:
            self.send_error(503, "Waiting for Muse in Colab")
            return

        body = None
        if self.command == "POST":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length < 1 or length > MAX_REQUEST:
                    self.send_error(413, "Unsupported request size")
                    return
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict) or body.get("model") != ALIAS:
                    raise ValueError("Unexpected model")
                sanitize_tools(body)
                stripped = sanitize_messages(body, vision_enabled=self.server.vision_enabled)
                if stripped:
                    self.server.record_stripped_images(stripped)
            except (ValueError, OSError, RecursionError):
                self.send_error(400, "Invalid Muse completion request")
                return

        connection = None
        has_headers = False
        try:
            connection = relay.connect()
            self.server.add(connection)
            connection.settimeout(180)
            connection.send(json.dumps({"method": self.command, "path": self.path, "body": body},
                                       ensure_ascii=False, separators=(",", ":")))
            header = self.read_frame(connection, websocket.ABNF.OPCODE_TEXT)
            status, content_type = header.get("status"), header.get("content_type", "")
            mime_type = content_type.split(";", 1)[0].strip()
            if header.get("type") != "response" or type(status) is not int or not 200 <= status <= 599:
                raise ValueError("Unexpected relay response")
            self.send_response(status)
            self.send_header("Content-Type", mime_type if mime_type in CONTENT_TYPES else "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            has_headers = True
            capture_models = (self.command, self.path) == ("GET", "/v1/models") and status == 200
            model_bytes = bytearray() if capture_models else None
            while True:
                opcode, data = connection.recv_data()
                if opcode == websocket.ABNF.OPCODE_BINARY:
                    if model_bytes is not None and len(model_bytes) < 65536:
                        model_bytes.extend(data[:65536 - len(model_bytes)])
                    self.wfile.write(data)
                    self.wfile.flush()
                elif opcode == websocket.ABNF.OPCODE_TEXT and json.loads(data) == {"type": "end"}:
                    if model_bytes:
                        with suppress(ValueError):
                            self.server.set_vision_from_models(json.loads(model_bytes))
                    break
                else:
                    raise OSError("Interrupted Colab response")
        except (OSError, ValueError, TypeError, AttributeError, RecursionError, websocket.WebSocketException):
            if not has_headers and not self.server.closed:
                try:
                    self.send_error(502, "Colab inference tunnel unavailable")
                except OSError:
                    pass
        finally:
            if connection:
                self.server.remove(connection)
                with suppress(OSError):
                    connection.shutdown()

    @staticmethod
    def read_frame(connection, expected_opcode):
        opcode, data = connection.recv_data()
        if opcode != expected_opcode:
            raise ValueError("Unexpected Colab relay frame")
        return json.loads(data)
