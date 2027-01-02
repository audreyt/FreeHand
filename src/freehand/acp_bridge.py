# not Bend: Freehand owns ACP framing, MCP delivery and transcript IO. agy_turn is generated.
"""Shared ACP lifecycle, MCP transport and editable history. Default dialect: Google Antigravity."""
from __future__ import annotations

import asyncio
import base64
import concurrent.futures
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
import os
from pathlib import Path
import secrets
import shutil
import sys
import tempfile
import threading
import time
import traceback

from . import acp_binding, agy_turn as turn
from .runtime import agy, agy_policy


INTERRUPTED = object()
_DRAIN_TIMEOUT = 4.0
CLI_DIR_NAME = "freehand-acp"
AGENT_PROFILE = '''---
name: freehand
description: "Freehand client, host tools only"
mainAgent: true
subagent: false
tools: []
inheritCustomizations: false
excludeDefaultComponents: true
commandExecutionPolicy: "off"
---
'''
EFFORT_ORDER = ("low", "medium", "high", "xhigh")
PREFERRED_MODELS = ("gemini-4-neon", "gemini-helium", "gemini-4-carbon", "gemini-4-hydrogen")
BUILTIN_DENY = [
    "read_file(*)", "write_file(*)", "edit_file(*)", "run_command(*)", "command(*)",
    "read_url(*)", "execute_url(*)", "search_web(*)", "browser(*)",
    "subagent(*)", "invoke_subagent(*)", "define_subagent(*)", "manage_subagents(*)",
    "schedule(*)", "manage_task(*)", "ask_question(*)", "update_steps(*)", "run_workflow(*)",
    "swarm(*)", "send_message(*)", "view_file(*)", "create_file(*)",
]
FREEHAND_ROUTING_HEADER = (
    "Freehand owns the workspace and executes tools. "
    "Its tools are available through the freehand MCP server."
)


class Problem(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def find_cli() -> str | None:
    explicit = os.environ.get("FREEHAND_AGY_BIN")
    if explicit and Path(explicit).is_file() and os.access(explicit, os.X_OK):
        return explicit
    found = shutil.which("agy")
    if found:
        return found
    for candidate in (
        Path.home() / ".local/bin/agy",
        Path("/opt/homebrew/bin/agy"),
        Path("/usr/local/bin/agy"),
    ):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def log_exception(exc: BaseException) -> None:
    """Record exception class and frame locations without request/prompt content."""
    try:
        home = Path(os.environ.get("FREEHAND_HOME") or (Path.home() / ".freehand"))
        home.mkdir(parents=True, exist_ok=True)
        frames = [f"{Path(f.filename).name}:{f.lineno} in {f.name}"
                  for f in traceback.extract_tb(exc.__traceback__)[-8:]]
        entry = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {type(exc).__name__} | {' -> '.join(frames)}\n"
        log_path = home / "acp-bridge.log"
        fd = os.open(str(log_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(entry)
    except OSError:
        pass


def ensure_isolated_settings() -> None:
    """Write a strict per-client settings.json under ~/.gemini/antigravity-cli/freehand-acp/
    so built-in AGY tools are hard-denied while reusing the user's `agy login` credentials."""
    settings_dir = Path.home() / ".gemini" / "antigravity-cli" / CLI_DIR_NAME
    settings_dir.mkdir(parents=True, exist_ok=True)
    path = settings_dir / "settings.json"
    desired = {
        "toolPermission": "strict",
        "allowNonWorkspaceAccess": False,
        "permissions": {
            "deny": BUILTIN_DENY,
            "allow": [],  # Require a per-call request_permission even for host tools.
        },
    }
    encoded = json.dumps(desired, indent=2) + "\n"
    try:
        if path.exists() and path.read_text(encoding="utf-8") == encoded:
            return
    except OSError:
        pass
    tmp = path.with_name(f".settings.{os.getpid()}.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, encoded.encode("utf-8"))
    finally:
        os.close(fd)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


class _Control:
    """Coordinate live interrupts sent over stdin without killing the warm agy acp subprocess."""

    def __init__(self) -> None:
        self.acp: ACPClient | None = None
        self.in_query = False
        self.in_handoff = False
        self.waiting_read = False
        self.received = 0
        self.active_id = 0
        self.cancel_up_to = 0
        self.interrupted = asyncio.Event()

    def trigger(self) -> None:
        self.cancel_up_to = self.received
        if self.active_id < self.received:
            return
        if self.in_query and not self.in_handoff and self.acp is not None:
            self.interrupted.set()
            self.acp.cancel()
        elif self.in_handoff:
            self.interrupted.set()
            emit(error="Interrupted during tool handoff.", status=499)
        elif self.waiting_read:
            emit(interrupted=True)
        else:
            self.interrupted.set()


_inbox: asyncio.Queue | None = None
_control: _Control | None = None


def emit(**message) -> None:
    print(json.dumps(message, ensure_ascii=False), flush=True)


async def read():
    if _inbox is None:
        line = await asyncio.to_thread(sys.stdin.buffer.readline)
        return json.loads(line) if line else None
    while True:
        _control.waiting_read = True
        try:
            item = await _inbox.get()
        finally:
            _control.waiting_read = False
        if item is None:
            return None
        msg_id, msg = item
        if msg_id <= _control.cancel_up_to:
            emit(interrupted=True)
            continue
        _control.active_id = msg_id
        return msg


def _image_part(part: dict) -> tuple[str, str]:
    url = part.get("image_url") or {}
    data = url.get("url", "") if isinstance(url, dict) else url
    header, _, encoded = data.partition(";base64,")
    if (part.get("type") != "image_url" or not encoded or header not in
            ("data:image/png", "data:image/jpeg", "data:image/webp", "data:image/gif")):
        raise Problem("Antigravity needs inline PNG, JPEG, WebP or GIF images, not links.")
    try:
        base64.b64decode(encoded, validate=True)
    except ValueError:
        raise Problem("Invalid inline image encoding.") from None
    return header[5:], encoded


def prompt_blocks(items: list[dict]) -> list[dict]:
    """Convert Freehand Chat items to ACP prompt content blocks. Coalesce adjacent text; never stringify pixels."""
    parts: list[dict] = []

    def add_text(chunk: str) -> None:
        if not chunk:
            return
        if parts and parts[-1]["type"] == "text":
            parts[-1]["text"] += chunk
        else:
            parts.append({"type": "text", "text": chunk})

    for item in items:
        content = item.get("content")
        if not isinstance(content, list):
            if len(items) == 1 and item.get("role") == "user" and isinstance(content, str):
                add_text(content)
            else:
                add_text(json.dumps(item, ensure_ascii=False) + "\n")
            continue
        role = item.get("role")
        if role not in ("user", "tool"):
            raise Problem("Only user and tool messages can contain images.")
        if role == "tool":
            # Preserve the call ID on replay, but route pixels through the image channel only.
            add_text(json.dumps({k: v for k, v in item.items() if k != "content"}, ensure_ascii=False) + "\n")
        elif len(items) > 1:
            add_text("user:\n")
        for part in content:
            if part.get("type") == "text":
                add_text(part["text"])
            else:
                media_type, encoded = _image_part(part)
                parts.append({"type": "image", "data": encoded, "mimeType": media_type})
        if role == "tool":
            add_text("\n")
    return parts or [{"type": "text", "text": ""}]


def _same_history(request: dict, following: dict, base: list) -> bool:
    changed = (request.get("transcript_edits") != following.get("transcript_edits")
               or following["items"][:len(base)] != base)
    return turn.boundary(True, changed, True, False) != 2


def suffix(request: dict, output: dict, following: dict | None) -> list[dict]:
    keys = ("operation", "model", "tools", "prompt", "effort", "max_output_tokens")
    if not following or any(request.get(k) != following.get(k) for k in keys):
        return []
    history = request["items"] + [output]
    return following["items"][len(history):] if _same_history(request, following, history) else []


def interrupted_suffix(previous: dict, following: dict | None) -> list[dict]:
    """Items to send on the same live ACP session after an interrupted model call."""
    keys = ("operation", "model", "tools", "prompt", "effort", "max_output_tokens")
    if not following or any(previous.get(k) != following.get(k) for k in keys):
        return []
    base = previous["items"]
    items = following["items"]
    if not _same_history(previous, following, base):
        return []
    extra = items[len(base):]
    if extra and extra[0].get("role") == "assistant" and not extra[0].get("tool_calls"):
        extra = extra[1:]
    if not extra or any(row.get("role") != "user" for row in extra):
        return []
    return extra


def _is_harness_note(row: dict) -> bool:
    content = row.get("content")
    return row.get("role") == "user" and isinstance(content, str) and content.startswith("[harness]")


def _tool_blocks(rows: list[dict]) -> list[dict] | None:
    blocks: list[dict] = []
    for row in rows:
        content = row.get("content")
        if isinstance(content, str):
            blocks.append({"type": "text", "text": content})
        elif isinstance(content, list):
            for part in content:
                if part.get("type") == "text":
                    blocks.append({"type": "text", "text": part["text"]})
                else:
                    media_type, encoded = _image_part(part)
                    blocks.append({"type": "image", "data": encoded, "mimeType": media_type})
        else:
            return None
    return blocks or [{"type": "text", "text": ""}]


def continuation_parts(request: dict, output: dict, following: dict | None):
    """Split a matching mid-turn follow-up into (mcp_content_blocks, human_user_messages)."""
    keys = ("operation", "model", "tools", "prompt", "effort", "max_output_tokens")
    if not following or any(request.get(k) != following.get(k) for k in keys):
        return None
    base = request["items"]
    items = following["items"]
    # Freehand already preserved the in-flight call and result in the edited snapshot.
    # Returning no suffix makes run() replay that snapshot before another model step.
    if not _same_history(request, following, base):
        return None
    after = items[len(base):]
    out_idx = next((i for i, row in enumerate(after) if row == output), None)
    if out_idx is None:
        return None
    added_before = after[:out_idx]
    if any(row.get("role") != "user" for row in added_before):
        return None
    tail = after[out_idx + 1:]
    if not tail or tail[0].get("tool_call_id") != output["tool_calls"][0]["id"] or tail[0].get("role") != "tool":
        return None
    if any(row.get("role") != "user" for row in tail[1:]):
        return None
    harness_notes = [row for row in tail[1:] if _is_harness_note(row)]
    user_msgs = [row for row in tail[1:] if not _is_harness_note(row)]
    tool_blocks = _tool_blocks([tail[0], *added_before, *harness_notes])
    if tool_blocks is None:
        return None
    return tool_blocks, user_msgs


def _validate_tool_args(spec: dict, args) -> str | None:
    if not isinstance(args, dict):
        return "Tool arguments must be a JSON object."
    schema = spec.get("parameters") or {}
    if not isinstance(schema, dict):
        return None
    try:
        import jsonschema  # type: ignore[import-not-found]
    except ImportError:
        jsonschema = None
    if jsonschema is not None:
        try:
            jsonschema.validate(instance=args, schema=schema)
            return None
        except jsonschema.ValidationError as exc:
            return exc.message
    required = schema.get("required") or []
    missing = [k for k in required if k not in args]
    if missing:
        return f"Missing required parameter(s): {', '.join(missing)}"
    if schema.get("additionalProperties") is False:
        allowed = set((schema.get("properties") or {}).keys())
        extra = [k for k in args if k not in allowed]
        if extra:
            return f"Unexpected parameter(s): {', '.join(extra)}"
    return None


class Usage:
    """Track per-step usage deltas across tool handoffs inside one or more ACP prompts."""

    def __init__(self) -> None:
        self.turn_key: int | None = None
        self.previous: dict[str, int] = {}
        self.latest: dict[str, int] = {}
        self.context_used: int = 0

    def observe(self, turn_usage: dict | None, *, used: int | None = None, turn_key: int | None = None) -> None:
        if isinstance(used, int) and used > 0:
            self.context_used = used
        if not isinstance(turn_usage, dict):
            return
        counts = {
            "input_tokens": int(turn_usage.get("inputTokens") or 0),
            "cache_read_input_tokens": int(turn_usage.get("cachedReadTokens") or 0),
            "cache_creation_input_tokens": int(turn_usage.get("cachedWriteTokens") or 0),
            "output_tokens": int(turn_usage.get("outputTokens") or 0),
            "reasoning_tokens": int(turn_usage.get("thoughtTokens") or 0),
        }
        prev_total = sum(self.previous.values())
        new_total = sum(counts.values())
        if (turn_key is not None and turn_key != self.turn_key) or new_total < prev_total:
            self.turn_key = turn_key
            self.previous = {}
        self.latest = {k: max(v, self.previous.get(k, 0)) for k, v in counts.items()}

    def response(self, output: dict, model: str) -> dict:
        delta = {k: max(0, self.latest.get(k, 0) - self.previous.get(k, 0))
                 for k in ("input_tokens", "cache_read_input_tokens",
                           "cache_creation_input_tokens", "output_tokens", "reasoning_tokens")}
        self.previous = dict(self.latest)
        context = self.context_used or (
            delta["input_tokens"] + delta["cache_read_input_tokens"] + delta["cache_creation_input_tokens"]
        )
        return {
            "output": output,
            "usage": delta,
            "model": model,
            "status": "completed",
            "_provider_context_tokens": context,
        }


def _canonical(value: object) -> str:
    # Python's equality conflates true with 1. Compare typed JSON, ignoring only object key order.
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))


def _eager(spec: dict, enabled: bool) -> bool:
    schema = spec.get("parameters") or {}
    props = schema.get("properties") if isinstance(schema, dict) else None
    closed = isinstance(props, dict) and schema.get("additionalProperties") is False
    return turn.eager(enabled, spec["name"] == "bash", closed,
                      isinstance(props, dict) and "toolSummary" in props)


class Delivery(concurrent.futures.Future):
    def __init__(self, invalid: str | None):
        super().__init__()
        self.invalid = invalid


class FreehandMCPServer:
    """Loopback-only Streamable HTTP MCP server bridging `agy acp` tool calls to Freehand."""

    scoped = False
    antigravity = True

    def __init__(self, loop: asyncio.AbstractEventLoop, tool_specs: list[dict], control: _Control | None = None):
        self.loop = loop
        self.tool_specs = {spec["name"]: spec for spec in tool_specs}
        enabled = self.eager_enabled()
        self.eager = {name for name, spec in self.tool_specs.items() if _eager(spec, enabled)}
        self.control = control
        self.token = secrets.token_hex(24)
        self.pending: asyncio.Queue = asyncio.Queue()
        self._active_futures: set[concurrent.futures.Future] = set()
        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None
        self.url = ""
        self._session = None
        self._grants: dict[str, tuple[str, str]] = {}
        self._calls: set[str] = set()
        self._deliveries: set = set()
        self._scopes: set[str] = set()

    def eager_enabled(self):
        return os.environ.get("FREEHAND_AGY_LAZY") != "1"

    def new_scope(self):
        if self.scoped:
            with self._lock:
                scope = secrets.token_hex(20)
                self._scopes.add(scope)
                return scope

    def begin_turn(self, session_id: str) -> None:
        with self._lock:
            self._session = session_id

    def observe(self, event):
        pass

    def grant(self, params: dict) -> str | None:
        call = params.get("toolCall")
        options = params.get("options")
        if not isinstance(call, dict) or not isinstance(options, list) or not all(isinstance(o, dict) for o in options):
            return None
        once = [o.get("optionId") for o in options if o.get("kind") == "allow_once"]
        option = once[0] if len(once) == 1 else None
        offered = isinstance(option, str) and bool(option) and sum(o.get("optionId") == option for o in options) == 1
        bags = [call[k] for k in ("rawInput", "args") if k in call]
        if not bags or not all(isinstance(b, dict) for b in bags):
            return None
        bag = bags[0]
        name = call.get("name")
        if name == "call_mcp_tool" and bag.get("ServerName") == "freehand":
            tool, args = bag.get("ToolName"), bag.get("Arguments", {})
        elif isinstance(name, str) and name.startswith("mcp_freehand_"):
            tool = name[len("mcp_freehand_"):]
            kind = call.get("kind")
            binding = turn.direct(tool in self.eager, kind == "execute", kind == "other",
                                  "toolSummary" in bag, isinstance(bag.get("toolSummary"), str))
            if not binding:
                return None
            # agy adds this description only to the direct ACP request. Compare both original
            # bags below, then bind the exact MCP payload. Never normalize a delivery.
            args = {k: v for k, v in bag.items() if k != "toolSummary"} if binding == 2 else bag
        else:
            return None
        if not isinstance(tool, str) or not isinstance(args, dict):
            return None
        cid = call.get("toolCallId")
        try:
            consistent = _canonical(bags[0]) == _canonical(bags[-1])
            signature = (tool, _canonical(args))
        except ValueError:
            return None
        with self._lock:
            bound = bool(self._session) and params.get("sessionId") == self._session
            if self.control and self.control.interrupted.is_set():
                bound = False
            fresh = isinstance(cid, str) and bool(cid) and cid not in self._calls
            if not turn.route(tool in self.tool_specs, bound, offered, fresh and consistent):
                return None
            self._calls.add(cid)
            self._grants[cid] = signature
            return option

    def enqueue(self, mid, name: str, args: dict, scope=None) -> concurrent.futures.Future | None:
        if type(mid) not in (str, int):
            return None
        try:
            signature = (name, _canonical(args))
        except ValueError:
            return None
        with self._lock:
            cid = next((k for k, v in self._grants.items() if v == signature), None)
            active = bool(self._session) and not (self.control and self.control.interrupted.is_set())
            delivery = (scope if self.scoped else None, mid)
            fresh = acp_binding.fresh(self.scoped, scope in self._scopes, delivery not in self._deliveries)
            if not turn.claim(active, cid is not None, fresh, name in self.tool_specs):
                return None
            del self._grants[cid]
            self._deliveries.add(delivery)
            # Record the schema failure separately from editable assistant messages. The
            # host counts the call and returns the error without invoking the tool.
            error = _validate_tool_args(self.tool_specs[name], args)
            action = agy_policy.delivery(self.antigravity, not error)
            if action == 2:
                raise ValueError(error)
            future = Delivery(f"Invalid arguments for {name}: {error}; nothing was run." if action == 1 else None)
            self._active_futures.add(future)
            self.loop.call_soon_threadsafe(self._queue_live, cid, name, args, future)
            return future

    def _queue_live(self, cid, name, args, future):
        # Abort can resolve a delivery while its callback is still waiting for the event loop.
        if not future.done():
            self.pending.put_nowait((cid, name, args, future))

    def finish_turn(self, ended: bool) -> bool:
        with self._lock:
            stable = not self._grants and all(f.done() for f in self._active_futures)
            active = bool(self._session)
            self._session = None
            self._grants.clear()
            return turn.accept(stable, ended, active)

    def start(self) -> None:
        parent = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args) -> None:
                return

            def _send(self, code: int, payload: dict | None = None, scope=None) -> None:
                data = b"" if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                if scope is not None:
                    self.send_header("Mcp-Session-Id", scope)
                if payload is not None:
                    self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if data:
                    self.wfile.write(data)

            def do_POST(self) -> None:
                if not hmac.compare_digest(self.headers.get("Authorization") or "", f"Bearer {parent.token}"):
                    self._send(401, {"error": "unauthorized"})
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    self._send(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Invalid Content-Length"}})
                    return
                if length < 0 or length > 16 * 1024 * 1024:
                    self._send(413, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Payload too large"}})
                    return
                try:
                    body = json.loads(self.rfile.read(length) or b"{}")
                except ValueError:
                    self._send(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Invalid JSON"}})
                    return
                method = body.get("method")
                mid = body.get("id")
                if method == "initialize":
                    self._send(200, {
                        "jsonrpc": "2.0",
                        "id": mid,
                        "result": {
                            "protocolVersion": "2025-03-26",
                            "capabilities": {"tools": {}},
                            "serverInfo": {"name": "freehand", "version": "1.0"},
                        },
                    }, scope=parent.new_scope())
                elif method in ("notifications/initialized", "notifications/roots/list_changed"):
                    self._send(202)
                elif method == "tools/list":
                    tools = [
                        {
                            "name": spec["name"],
                            **({"_meta": {"antigravity/alwaysLoad": True}} if spec["name"] in parent.eager else {}),
                            "description": spec.get("description") or "",
                            "inputSchema": spec.get("parameters") or {"type": "object", "properties": {}},
                        }
                        for spec in parent.tool_specs.values()
                    ]
                    self._send(200, {"jsonrpc": "2.0", "id": mid, "result": {"tools": tools}})
                elif method == "tools/call":
                    params = body.get("params") or {}
                    name = str(params.get("name") or "")
                    args = params.get("arguments")
                    if args is None:
                        args = {}
                    spec = parent.tool_specs.get(name)
                    if spec is None:
                        self._send(200, {
                            "jsonrpc": "2.0",
                            "id": mid,
                            "result": {
                                "content": [{"type": "text", "text": f"Unknown tool: {name}"}],
                                "isError": True,
                            },
                        })
                        return
                    try:
                        cfut = parent.enqueue(mid, name, args, self.headers.get("Mcp-Session-Id"))
                    except ValueError as exc:
                        self._send(200, {
                            "jsonrpc": "2.0", "id": mid,
                            "result": {"isError": True, "content": [
                                {"type": "text", "text": f"Invalid arguments for {name}: {exc}"},
                            ]},
                        })
                        return
                    if cfut is None:
                        self._send(200, {"jsonrpc": "2.0", "id": mid, "result": {
                            "content": [{"type": "text", "text": "No matching one-time permission."}],
                            "isError": True,
                        }})
                        return
                    try:
                        value = cfut.result()
                        blocks = value if isinstance(value, list) else [{"type": "text", "text": str(value)}]
                        self._send(200, {
                            "jsonrpc": "2.0",
                            "id": mid,
                            "result": {"content": blocks, "isError": bool(cfut.invalid)},
                        })
                    except Exception:
                        self._send(200, {
                            "jsonrpc": "2.0",
                            "id": mid,
                            "result": {
                                "content": [{"type": "text", "text": "[interrupted by the user]"}],
                                "isError": True,
                            },
                        })
                    finally:
                        with parent._lock:
                            parent._active_futures.discard(cfut)
                else:
                    if mid is None:
                        self._send(202)
                    else:
                        self._send(200, {
                            "jsonrpc": "2.0",
                            "id": mid,
                            "error": {"code": -32601, "message": f"Method not found: {method}"},
                        })

            def do_GET(self) -> None:
                self._send(405)

            def do_DELETE(self) -> None:
                self._send(200)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        srv.daemon_threads = True
        self._server = srv
        port = srv.server_address[1]
        self.url = f"http://127.0.0.1:{port}/mcp"
        threading.Thread(target=srv.serve_forever, name="freehand-agy-mcp", daemon=True).start()

    def abort(self) -> None:
        self.finish_turn(False)
        while not self.pending.empty():
            try:
                _, _, _, cfut = self.pending.get_nowait()
                if not cfut.done():
                    cfut.set_result("[interrupted by the user]")
            except asyncio.QueueEmpty:
                break
        with self._lock:
            for cfut in list(self._active_futures):
                if not cfut.done():
                    cfut.set_result("[interrupted by the user]")

    def close(self) -> None:
        self.abort()
        srv, self._server = self._server, None
        if srv is not None:
            try:
                srv.shutdown()
                srv.server_close()
            except OSError:
                pass


def _error_status(err: dict) -> tuple[int, str]:
    code = err.get("code")
    msg = str(err.get("message") or "Antigravity request failed.")
    low = msg.lower()
    if code == -32000 or "authentication required" in low or "unauthorized" in low or "login" in low:
        return 401, "Sign in to Google Antigravity with `agy login` before using Antigravity."
    if "rate" in low or "quota" in low or "429" in low or "resource_exhausted" in low:
        return 429, f"Antigravity rate limit or quota reached: {msg}"
    if "overload" in low or "503" in low or "unavailable" in low:
        return 503, f"Antigravity is temporarily unavailable: {msg}"
    if "not recognized" in low or "unknown model" in low or "invalid model" in low:
        return 400, msg
    return 502, msg


def _extract_models(session_result: dict) -> list[dict]:
    """Build model records with supported efforts from `session/new`."""
    avail = (session_result.get("models") or {}).get("availableModels") or []
    families: dict[str, list[str]] = {}
    names: dict[str, str] = {}
    for row in avail:
        mid = str(row.get("modelId") or "")
        if not mid or mid.startswith("claude-"):
            continue
        matched = False
        for lvl in EFFORT_ORDER:
            suffix_str = f"-{lvl}"
            if mid.endswith(suffix_str):
                base = mid[:-len(suffix_str)]
                families.setdefault(base, [])
                if lvl not in families[base]:
                    families[base].append(lvl)
                names.setdefault(base, str(row.get("name") or base).split(" (")[0])
                matched = True
                break
        if not matched:
            families.setdefault(mid, [])
            names.setdefault(mid, str(row.get("name") or mid))

    # Newer clients also advertise selectable models that have no legacy effort variants.
    live = _controls(session_result).get("model", {}).get("options", [])
    if live:
        families = {row["value"]: families.get(row["value"], []) for row in live}
        names.update({row["value"]: row.get("name") or row["value"] for row in live})
    ordered_keys = [m for m in PREFERRED_MODELS if m in families] + [
        m for m in families if m not in PREFERRED_MODELS
    ]
    records = []
    for base in ordered_keys:
        effs = [lvl for lvl in EFFORT_ORDER if lvl in families[base]]
        records.append({
            "slug": base,
            "alias": base,
            "name": names.get(base, base),
            "efforts": effs,
        })
    return records


class ACPClient:
    """Async JSON-RPC 2.0 client over stdio to `agy acp`."""

    def __init__(self, cli: str, cwd: str, allowed_tools: set[str], loop: asyncio.AbstractEventLoop):
        self.cli = cli
        self.cwd = cwd
        self.allowed_tools = allowed_tools
        self.loop = loop
        self.proc: asyncio.subprocess.Process | None = None
        self._next_id = 1
        self._waiters: dict[int, asyncio.Future] = {}
        self.updates: asyncio.Queue = asyncio.Queue()
        self._reader_task: asyncio.Task | None = None
        self.session_id: str | None = None
        self._closed = False
        self.mcp: FreehandMCPServer | None = None
        self.edited = False
        self.expected: dict[str, str] = {}
        self.supports_close = False
        self.ephemeral_closed = False

    label = "Antigravity"
    prefix = ""

    def check_initialize(self, result):
        info = result.get("agentInfo") if isinstance(result, dict) else None
        if not agy.supported(info.get("version") if isinstance(info, dict) else None):
            raise Problem("Could not verify ACP agentInfo.version. " + agy.INSTALL)

    def command(self):
        ensure_isolated_settings()
        folder = Path(self.cwd) / ".agents" / "agents" / "freehand"
        folder.mkdir(parents=True, mode=0o700)
        (folder / "agent.md").write_text(AGENT_PROFILE, encoding="utf-8")
        return [self.cli, "acp", "--agent", "freehand", "--disable-telemetry",
                "--include-default-customizations=false", "--cli_dir_name", CLI_DIR_NAME]

    def error(self, err):
        return _error_status(err)

    def prepare(self, params, prompt, tools, *, ephemeral: bool = False):
        text = FREEHAND_ROUTING_HEADER + "\n\n" + prompt if acp_binding.route_tools(ephemeral, bool(tools)) else prompt
        params["_meta"] = {"antigravity": {"systemPrompt": {"append": text}}}

    def models(self, sess):
        return _extract_models(sess)

    async def configure(self, sess, request):
        return await configure_model(self, sess, str(request.get("model") or "gemini-4-neon"), request.get("effort"))

    def environment(self) -> dict[str, str]:
        return dict(os.environ)

    def decode_frame(self, line: bytes) -> dict | None:
        try:
            return json.loads(line)
        except ValueError:
            return None

    async def start(self) -> None:
        self.proc = await asyncio.create_subprocess_exec(
            *self.command(),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            cwd=self.cwd,
            env=self.environment(),
            limit=16 * 1024 * 1024,
        )
        self._reader_task = asyncio.create_task(self._read_loop())

    def _write(self, obj: dict) -> None:
        if self.proc is None or self.proc.stdin is None or self._closed:
            return
        self.proc.stdin.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))

    async def send_notification(self, method: str, params: dict) -> None:
        self._write({"jsonrpc": "2.0", "method": method, "params": params})
        if self.proc and self.proc.stdin:
            await self.proc.stdin.drain()

    def start_request(self, method: str, params: dict) -> tuple[int, asyncio.Future]:
        mid = self._next_id
        self._next_id += 1
        fut = self.loop.create_future()
        self._waiters[mid] = fut
        self._write({"jsonrpc": "2.0", "id": mid, "method": method, "params": params})
        return mid, fut

    async def request(self, method: str, params: dict, timeout: float = 60.0) -> dict:
        mid, fut = self.start_request(method, params)
        if self.proc and self.proc.stdin:
            await self.proc.stdin.drain()
        try:
            msg = await asyncio.wait_for(fut, timeout=timeout)
        except asyncio.TimeoutError:
            self._waiters.pop(mid, None)
            raise Problem(f"ACP timed out during {method}.", status=504) from None
        if "error" in msg:
            status, detail = self.error(msg["error"])
            raise Problem(detail, status=status)
        return msg.get("result") or {}

    async def _drain(self) -> None:
        if self.proc and self.proc.stdin and not self._closed:
            try:
                await self.proc.stdin.drain()
            except OSError:
                pass

    def cancel(self) -> None:
        if self.session_id and not self._closed:
            self._write({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": self.session_id}})
            self.loop.create_task(self._drain())

    async def close_session(self) -> bool:
        sid, self.session_id = self.session_id, None
        self.expected = {}
        self.prefix = ""
        if not sid or not self.supports_close or self._closed or self.proc is None or self.proc.returncode is not None:
            return False
        try:
            await self.request("session/close", {"sessionId": sid}, timeout=5.0)
            return True
        except Problem:
            return False

    async def _handle_server_request(self, msg: dict) -> None:
        mid = msg["id"]
        method = msg.get("method")
        if method == "session/request_permission":
            params = msg.get("params") or {}
            chosen = self.mcp.grant(params) if self.mcp and isinstance(params, dict) else None
            outcome = {"outcome": "selected", "optionId": chosen} if chosen else {"outcome": "cancelled"}
            self._write({"jsonrpc": "2.0", "id": mid, "result": {"outcome": outcome}})
        else:
            self._write({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Unsupported: {method}"}})
        if self.proc and self.proc.stdin:
            try:
                await self.proc.stdin.drain()
            except OSError:
                pass

    async def _read_loop(self) -> None:
        assert self.proc is not None and self.proc.stdout is not None
        try:
            while line := await self.proc.stdout.readline():
                if not line.strip():
                    continue
                msg = self.decode_frame(line)
                if msg is None:
                    continue
                if "method" in msg and "id" in msg:
                    await self._handle_server_request(msg)
                elif "id" in msg:
                    fut = self._waiters.pop(msg["id"], None)
                    if fut is not None and not fut.done():
                        fut.set_result(msg)
                elif msg.get("method") == "session/update":
                    params = msg.get("params") or {}
                    if not self.session_id or params.get("sessionId") != self.session_id:
                        continue
                    update = params.get("update")
                    if isinstance(update, dict):
                        if self.mcp is not None:
                            self.mcp.observe(update)
                        self.updates.put_nowait(update)
        finally:
            err = Problem("ACP server exited unexpectedly.", status=502)
            for fut in list(self._waiters.values()):
                if not fut.done():
                    fut.set_exception(err)
            self._waiters.clear()

    async def close(self) -> None:
        self._closed = True
        proc, self.proc = self.proc, None
        if proc is not None:
            try:
                if proc.stdin and not proc.stdin.is_closing():
                    proc.stdin.close()
            except OSError:
                pass
            if proc.returncode is None:
                try:
                    proc.terminate()
                    await asyncio.wait_for(proc.wait(), timeout=3.0)
                except (ProcessLookupError, asyncio.TimeoutError):
                    try:
                        proc.kill()
                        await proc.wait()
                    except ProcessLookupError:
                        pass
        if self._reader_task is not None:
            self._reader_task.cancel()
            try:
                await self._reader_task
            except (asyncio.CancelledError, Exception):
                pass
            self._reader_task = None


def _controls(result: dict) -> dict:
    controls = {}
    for option in result.get("configOptions") or []:
        key = option.get("id")
        if key in controls:
            raise Problem("Ambiguous ACP controls.", status=422)
        controls[key] = option
    return controls


def _readback(controls: dict, expected: dict) -> None:
    for key, value in expected.items():
        if controls.get(key, {}).get("currentValue") != value:
            raise Problem(f"ACP did not retain the selected {key}.", status=422)


async def configure_model(acp: ACPClient, session_result: dict, requested_model: str, requested_effort: str | None) -> str:
    """Use only live controls. The model can change which thought levels exist."""
    controls = _controls(session_result)
    known = {row["value"] for row in controls.get("model", {}).get("options", [])}
    model, _, suffix_level = requested_model.rpartition("-")
    if requested_model not in known and model in known and suffix_level in EFFORT_ORDER:
        requested_model, requested_effort = model, suffix_level
    for key, value in (("model", requested_model), ("thought_level", requested_effort)):
        option = controls.get(key, {})
        choices = [row["value"] for row in option.get("options", [])]
        if key == "thought_level" and value == "max" and choices:
            value = choices[-1]
        elif key == "thought_level" and value == "lowest":
            value = next((lvl for lvl in EFFORT_ORDER if lvl in choices), choices[0] if choices else None)
        needed = key == "model" or (key in controls and bool(value))
        action = turn.plan(needed, value in choices, option.get("currentValue") == value)
        if action == 2:
            raise Problem(f"Unsupported Antigravity {key}. Check the live model controls.", status=422)
        if action == 1:
            result = await acp.request("session/set_config_option", {
                "sessionId": acp.session_id, "configId": key, "value": value,
            }, timeout=30.0)
            controls = _controls(result)
        if needed:
            acp.expected[key] = value
            _readback(controls, acp.expected)
    return requested_model


async def query(acp: ACPClient, request: dict, mcp: FreehandMCPServer, resolved_model: str,
                items: list[dict] | None = None, control: _Control | None = None):
    ephemeral = bool(request.get("ephemeral"))
    acp.ephemeral_closed = False
    if control is not None:
        control.acp = acp
        control.in_query = True
        if control.interrupted.is_set():
            control.interrupted.clear()
            emit(interrupted=True)
            base_items = request["items"][:-len(items)] if items else []
            return {**request, "items": base_items}, INTERRUPTED

    try:
        # Clear any stale notifications from previous setup calls
        while not acp.updates.empty():
            acp.updates.get_nowait()

        blocks = prompt_blocks(items or request["items"])
        if acp.prefix:
            blocks.insert(0, {"type": "text", "text": acp.prefix})
            acp.prefix = ""
        acp.mcp = mcp
        mcp.begin_turn(acp.session_id)
        pid, pfut = acp.start_request("session/prompt", {"sessionId": acp.session_id, "prompt": blocks})
        if acp.proc and acp.proc.stdin:
            await acp.proc.stdin.drain()
        active_prompts: dict[asyncio.Future, int] = {pfut: pid}
        current_turn_key = pid
        single = True
        refused = False

        text = ""
        in_thinking = False
        in_writing = False
        tracker = Usage()
        valid = True
        limited = False
        cancelled = False

        def close_thinking() -> None:
            nonlocal in_thinking
            if in_thinking:
                emit(event="response.reasoning_summary_part.done", data={})
                in_thinking = False

        def handle_update(u: dict) -> None:
            nonlocal text, in_thinking, in_writing
            su = u.get("sessionUpdate")
            if su == "config_option_update" or "configOptions" in u:
                _readback(_controls(u), acp.expected)
            if su == "agent_thought_chunk":
                chunk = str((u.get("content") or {}).get("text") or "")
                if chunk:
                    if not in_thinking:
                        emit(event="response.status", data={"phase": "thinking"})
                        emit(event="response.reasoning_summary_part.added", data={})
                        in_thinking = True
                    emit(event="response.reasoning_summary_text.delta", data={"delta": chunk})
                    emit(event="response.generation.progress", data={"chars": len(chunk)})
            elif su == "agent_message_chunk":
                chunk = str((u.get("content") or {}).get("text") or "")
                if chunk:
                    close_thinking()
                    if not in_writing:
                        emit(event="response.status", data={"phase": "writing"})
                        in_writing = True
                    text += chunk
                    emit(event="response.output_text.delta", data={"delta": chunk})
            elif su == "tool_call":
                close_thinking()
                in_writing = False
                if u.get("name") == "call_mcp_tool":
                    args = u.get("args") or {}
                    if args.get("ServerName") == "freehand":
                        tname = str(args.get("ToolName") or "")
                        emit(event="response.status", data={"phase": "tool_args", "tool": tname})
            elif su == "usage_update":
                tu = ((u.get("_meta") or {}).get("antigravity") or {}).get("turnUsage")
                tracker.observe(tu, used=u.get("used"), turn_key=current_turn_key)

        def drain_updates() -> None:
            while not acp.updates.empty():
                handle_update(acp.updates.get_nowait())

        async def retire_prompts() -> None:
            # Revoke old permissions before releasing any HTTP waiter. Neither late calls
            # nor queued text from this session belong in a replacement session.
            acp.mcp = None
            acp.cancel()
            mcp.abort()
            timed_out = False
            if active_prompts:
                try:
                    await asyncio.wait_for(asyncio.gather(*active_prompts, return_exceptions=True), _DRAIN_TIMEOUT)
                except asyncio.TimeoutError:
                    timed_out = True
                finally:
                    for stale_id in active_prompts.values():
                        acp._waiters.pop(stale_id, None)
            acp.edited = acp_binding.rebuild(acp.edited, timed_out)

        while active_prompts and not cancelled:
            if control and control.interrupted.is_set():
                break
            upd_task = asyncio.create_task(acp.updates.get())
            tool_task = asyncio.create_task(mcp.pending.get())
            wait_set: set[asyncio.Future] = {upd_task, tool_task, *active_prompts.keys()}
            int_task = asyncio.create_task(control.interrupted.wait()) if control is not None else None
            if int_task is not None:
                wait_set.add(int_task)

            done, pending = await asyncio.wait(wait_set, return_when=asyncio.FIRST_COMPLETED)
            for t in (upd_task, tool_task, int_task):
                if t is not None and t in pending:
                    t.cancel()

            if control and control.interrupted.is_set():
                break

            if upd_task in done and not upd_task.cancelled():
                handle_update(upd_task.result())
                drain_updates()

            if tool_task in done and not tool_task.cancelled():
                call_id, tname, targs, cfut = tool_task.result()
                if cfut.done() or any(f.done() for f in active_prompts):
                    raise Problem("ACP stopped before tool handoff.", status=422)
                drain_updates()
                close_thinking()
                call = {"id": call_id, "type": "function",
                        "function": {"name": tname, "arguments": json.dumps(targs, ensure_ascii=False)}}
                output = {"role": "assistant", "content": text, "tool_calls": [call]}
                response = tracker.response(output, resolved_model)
                if cfut.invalid:
                    response["invalid"] = cfut.invalid
                emit(result=response)
                if control is not None:
                    control.in_handoff = True
                try:
                    following = await read()
                finally:
                    if control is not None:
                        control.in_handoff = False
                if control and control.interrupted.is_set():
                    if not cfut.done():
                        cfut.set_result("[interrupted by the user]")
                    break
                parts = continuation_parts(request, output, following)
                if parts is None:
                    acp.mcp = None
                    if not cfut.done():
                        cfut.set_result("[cancelled]")
                    await retire_prompts()
                    if control and control.interrupted.is_set():
                        control.interrupted.clear()
                        emit(interrupted=True)
                        return None, None
                    return following, None
                tool_blocks, user_msgs = parts
                if user_msgs:
                    single = False
                    steer_blocks = prompt_blocks(user_msgs)
                    spid, spfut = acp.start_request("session/prompt", {"sessionId": acp.session_id, "prompt": steer_blocks})
                    if acp.proc and acp.proc.stdin:
                        await acp.proc.stdin.drain()
                    active_prompts[spfut] = spid
                if not cfut.done():
                    cfut.set_result(tool_blocks)
                request = following
                text = ""
                in_writing = False
                continue

            for fut in list(active_prompts.keys()):
                if fut in done:
                    finished_pid = active_prompts.pop(fut)
                    msg = fut.result()
                    if "error" in msg:
                        status, detail = acp.error(msg["error"])
                        raise Problem(detail, status=status)
                    res = msg.get("result")
                    res = res if isinstance(res, dict) else {}
                    reason = res.get("stopReason")
                    refused = refused or reason == "refusal"
                    code = turn.stop(reason == "end_turn", reason == "max_tokens", reason == "cancelled")
                    valid = valid and code in (1, 2)
                    limited = limited or code == 2
                    cancelled = cancelled or code == 3
                    tracker.observe(res.get("usage"), turn_key=finished_pid)
                    if active_prompts:
                        current_turn_key = next(iter(active_prompts.values()))

        drain_updates()
        close_thinking()

        stable = mcp.finish_turn(not active_prompts) and mcp.pending.empty()
        interrupted = cancelled or bool(control and control.interrupted.is_set())
        outcome = turn.settle(stable, valid and not active_prompts, limited, interrupted)
        if outcome == 3:
            await retire_prompts()
            if ephemeral:
                acp.ephemeral_closed = await acp.close_session()
            if control is not None:
                control.interrupted.clear()
            emit(interrupted=True)
            return request, INTERRUPTED
        if agy_policy.refusal(mcp.antigravity, refused, single, stable):
            if ephemeral:
                acp.ephemeral_closed = await acp.close_session()
            emit(result={**tracker.response({}, resolved_model), "refusal": {"type": "refusal"},
                         "stop_reason": "refusal"})
            return None, None
        if outcome not in (1, 2):
            raise Problem("ACP returned an unfinished turn; not retried.", status=422)
        if not text and outcome == 1 and not ephemeral:
            raise Problem("ACP ended without an answer. Check the provider login and usage.", status=422)
        output = {"role": "assistant", "content": text}
        response = tracker.response(output, resolved_model)
        if outcome == 2:
            response.update(status="incomplete", incomplete_details={"reason": "max_output_tokens"})
        if ephemeral:
            acp.ephemeral_closed = await acp.close_session()
        emit(result=response)
        return request, output
    finally:
        acp.mcp = None
        mcp.abort()
        if control is not None:
            control.in_query = False
            control.in_handoff = False


async def run(request: dict, control: _Control | None = None, dialect=None) -> None:
    discover, hint, client, server = dialect or (
        find_cli, "Install Google Antigravity CLI (`agy`) and run `agy login` first.", ACPClient, FreehandMCPServer)
    cli = discover()
    if not cli:
        raise Problem(hint)

    loop = asyncio.get_running_loop()
    while request:
        if control and control.interrupted.is_set():
            control.interrupted.clear()
            emit(interrupted=True)
            return
        ephemeral = bool(request.get("ephemeral"))
        tool_specs = request.get("tools") or []
        if not acp_binding.admit_ephemeral(ephemeral, bool(tool_specs)):
            raise Problem("Ephemeral ACP requests cannot register tools.", status=400)
        mcp = server(loop, tool_specs, control=control)
        if tool_specs:
            mcp.start()
        with tempfile.TemporaryDirectory(prefix="freehand-acp-") as cwd:
            acp = client(cli, cwd, {spec["name"] for spec in tool_specs}, loop)
            try:
                await acp.start()
                initialized = await acp.request("initialize", {
                    "protocolVersion": 1,
                    "clientCapabilities": {},
                    "clientInfo": {"name": "freehand", "version": "0.1.6"},
                }, timeout=30.0)
                acp.check_initialize(initialized)
                caps = initialized.get("agentCapabilities") if isinstance(initialized, dict) else None
                scaps = (caps.get("sessionCapabilities") or caps.get("session_capabilities")
                         if isinstance(caps, dict) else None)
                acp.supports_close = isinstance(scaps, dict) and "close" in scaps

                while request:
                    if control and control.interrupted.is_set():
                        control.interrupted.clear()
                        emit(interrupted=True)
                        return
                    ephemeral = bool(request.get("ephemeral"))
                    tool_specs = request.get("tools") or []
                    if not acp_binding.admit_ephemeral(ephemeral, bool(tool_specs)):
                        raise Problem("Ephemeral ACP requests cannot register tools.", status=400)
                    mcp_servers = (
                        [{
                            "type": "http",
                            "name": "freehand",
                            "url": mcp.url,
                            "headers": [{"name": "Authorization", "value": f"Bearer {mcp.token}"}],
                        }]
                        if tool_specs else []
                    )
                    session_params: dict = {"cwd": cwd, "mcpServers": mcp_servers}
                    if request.get("operation") != "models":
                        acp.prepare(session_params, str(request.get("prompt") or ""), tool_specs,
                                    ephemeral=ephemeral)
                    sess = await acp.request("session/new", session_params, timeout=45.0)
                    acp.session_id = sess.get("sessionId")
                    if not acp.session_id:
                        raise Problem("ACP server did not return a sessionId.", status=502)

                    if request.get("operation") == "models":
                        emit(result=acp.models(sess))
                        return

                    resolved_model = await acp.configure(sess, request)
                    if ephemeral:
                        _, output = await query(acp, request, mcp, resolved_model, None, control=control)
                        closed_ok = acp.ephemeral_closed or await acp.close_session()
                        clean = (
                            output is not None
                            and closed_ok
                            and not acp.edited
                            and not acp._closed
                            and acp.proc is not None
                            and acp.proc.returncode is None
                        )
                        request = await read()
                        if request is None:
                            return
                        next_ephemeral = bool(request.get("ephemeral"))
                        next_has_tools = bool(request.get("tools") or [])
                        if acp_binding.keep_sidecar(True, next_ephemeral, clean, next_has_tools):
                            continue
                        break

                    items = None
                    while request:
                        previous, output = await query(acp, request, mcp, resolved_model, items, control=control)
                        if output is None:
                            request = previous
                            break
                        request = await read()
                        # A prompt that missed the cancellation deadline can still write to its session.
                        if turn.boundary(True, acp.edited, False, False) == 1:
                            break
                        if output is INTERRUPTED:
                            items = interrupted_suffix(previous, request)
                            if not items:
                                break
                            continue
                        items = suffix(previous, output, request)
                        if not items or any(row.get("role") != "user" for row in items):
                            break
                    break
            finally:
                if control is not None:
                    control.acp = None
                mcp.close()
                await acp.close()


async def main(dialect=None) -> None:
    global _inbox, _control
    loop = asyncio.get_running_loop()
    _inbox = asyncio.Queue()
    _control = _Control()

    def on_message(msg) -> None:
        if isinstance(msg, dict) and msg.get("operation") == "interrupt":
            _control.trigger()
        else:
            _control.received += 1
            _inbox.put_nowait((_control.received, msg))

    def reader() -> None:
        try:
            while line := sys.stdin.buffer.readline():
                loop.call_soon_threadsafe(on_message, json.loads(line))
        finally:
            loop.call_soon_threadsafe(_inbox.put_nowait, None)

    threading.Thread(target=reader, name="acp-bridge-stdin", daemon=True).start()
    while (request := await read()) is not None:
        try:
            await run(request, control=_control, dialect=dialect)
        except Problem as exc:
            emit(error=str(exc), status=exc.status)
        except asyncio.TimeoutError as exc:
            log_exception(exc)
            emit(error="ACP timed out; see ~/.freehand/acp-bridge.log.", status=504)
        except Exception as exc:
            log_exception(exc)
            emit(error=f"ACP failed ({type(exc).__name__}); see ~/.freehand/acp-bridge.log.", status=502)


if __name__ == "__main__":
    asyncio.run(main())
