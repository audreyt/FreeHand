# not Bend: Freehand owns ACP framing, MCP delivery and transcript IO. acp_turn is generated.
"""ACP client transport and Freehand-owned tool handoff. Adapted from Arthur Drozdov’s #1277."""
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
import sys
import tempfile
import threading
import time
import traceback

from . import acp_binding, acp_turn as turn


INTERRUPTED = object()


class Problem(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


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


class _Control:
    """Coordinate live interrupts sent over stdin without killing the warm ACP subprocess."""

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
        raise Problem("Vibe needs inline PNG, JPEG, WebP or GIF images, not links.")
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
        if item.get("role") != "user":
            raise Problem("Only user messages can contain images.")
        if len(items) > 1:
            add_text("user:\n")
        for part in content:
            if part.get("type") == "text":
                add_text(part["text"])
            else:
                media_type, encoded = _image_part(part)
                parts.append({"type": "image", "data": encoded, "mimeType": media_type})
    return parts or [{"type": "text", "text": ""}]


def suffix(request: dict, output: dict, following: dict | None) -> list[dict]:
    keys = ("operation", "model", "tools", "prompt", "effort", "max_output_tokens")
    if not following or any(request.get(k) != following.get(k) for k in keys):
        return []
    history = request["items"] + [output]
    return following["items"][len(history):] if following["items"][:len(history)] == history else []


def interrupted_suffix(previous: dict, following: dict | None) -> list[dict]:
    """Items to send on the same live ACP session after an interrupted model call."""
    keys = ("operation", "model", "tools", "prompt", "effort", "max_output_tokens")
    if not following or any(previous.get(k) != following.get(k) for k in keys):
        return []
    base = previous["items"]
    items = following["items"]
    if items[:len(base)] != base:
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
    if items[:len(base)] == base:
        after = items[len(base):]
    else:
        # A tool edited the earlier transcript. Its own call/result pair still belongs to this prompt.
        matches = [i for i, row in enumerate(items) if row == output]
        if len(matches) != 1:
            return None
        after = items[matches[0]:]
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


class FreehandMCPServer:
    """Loopback-only Streamable HTTP MCP server bridging the external ACP agent tool calls to Freehand."""

    scoped = False

    def __init__(self, loop: asyncio.AbstractEventLoop, tool_specs: list[dict], control: _Control | None = None):
        self.loop = loop
        self.tool_specs = {spec["name"]: spec for spec in tool_specs}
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
        cid, tool, args = call['toolCallId'], params['tool'], params['arguments']
        try:
            signature = (tool, _canonical(args))
        except ValueError:
            return None
        with self._lock:
            bound = bool(self._session) and params.get("sessionId") == self._session
            if self.control and self.control.interrupted.is_set():
                bound = False
            fresh = isinstance(cid, str) and bool(cid) and cid not in self._calls
            if not turn.route(tool in self.tool_specs, bound, offered, fresh):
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
            # A rejected call consumes its permission too. Send the schema error back over MCP
            # so the model can correct its own arguments, without dispatching anything to the host.
            error = _validate_tool_args(self.tool_specs[name], args)
            if error:
                raise ValueError(error)
            future = concurrent.futures.Future()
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
                            "result": {"content": blocks, "isError": False},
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
        threading.Thread(target=srv.serve_forever, name="freehand-acp-mcp", daemon=True).start()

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


class ACPClient:
    """Async JSON-RPC 2.0 client over stdio to the external ACP agent."""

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

    prefix = ""

    async def start(self) -> None:
        self.proc = await asyncio.create_subprocess_exec(
            *self.command(),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            cwd=self.cwd,
            env=dict(os.environ),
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
                try:
                    msg = json.loads(line)
                except ValueError:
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


async def query(acp: ACPClient, request: dict, mcp: FreehandMCPServer, resolved_model: str,
                items: list[dict] | None = None, control: _Control | None = None):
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

        text = ""
        in_thinking = False
        in_writing = False
        tracker = Usage()
        ended = True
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
                tracker.observe(None, used=u.get("used"), turn_key=current_turn_key)

        def drain_updates() -> None:
            while not acp.updates.empty():
                handle_update(acp.updates.get_nowait())

        while active_prompts:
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

            if int_task is not None and int_task in done and control.interrupted.is_set():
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
                    if not cfut.done():
                        cfut.set_result("[cancelled]")
                    acp.cancel()
                    try:
                        await asyncio.wait_for(asyncio.gather(*active_prompts.keys(), return_exceptions=True), timeout=4.0)
                    except asyncio.TimeoutError:
                        pass
                    return following, None
                if following["items"][:len(request["items"])] != request["items"]:
                    acp.edited = True
                tool_blocks, user_msgs = parts
                if user_msgs:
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
                    res = msg.get("result") or {}
                    ended = ended and res.get("stopReason") == "end_turn"
                    cancelled = cancelled or res.get("stopReason") == "cancelled"
                    tracker.observe(res.get("usage"), turn_key=finished_pid)
                    if active_prompts:
                        current_turn_key = next(iter(active_prompts.values()))

        drain_updates()
        close_thinking()

        if (control and control.interrupted.is_set()) or cancelled:
            mcp.abort()
            acp.cancel()
            timed_out = False
            if active_prompts:
                try:
                    await asyncio.wait_for(asyncio.gather(*active_prompts.keys(), return_exceptions=True), timeout=4.0)
                except asyncio.TimeoutError:
                    timed_out = True
            acp.edited = acp_binding.rebuild(acp.edited, timed_out)
            if control is not None:
                control.interrupted.clear()
            emit(interrupted=True)
            return request, INTERRUPTED

        if not mcp.finish_turn(ended):
            raise Problem("ACP returned an unfinished turn; not retried.", status=422)
        if not text:
            raise Problem("ACP ended without an answer. Check the provider login and usage.", status=422)
        output = {"role": "assistant", "content": text}
        emit(result=tracker.response(output, resolved_model))
        return request, output
    finally:
        acp.mcp = None
        mcp.abort()
        if control is not None:
            control.in_query = False
            control.in_handoff = False


async def run(request: dict, control: _Control | None, dialect) -> None:
    discover, hint, client, server = dialect
    cli = discover()
    if not cli:
        raise Problem(hint)

    loop = asyncio.get_running_loop()
    while request:
        if control and control.interrupted.is_set():
            control.interrupted.clear()
            emit(interrupted=True)
            return
        tool_specs = request.get("tools") or []
        mcp = server(loop, tool_specs, control=control)
        if tool_specs:
            mcp.start()
        with tempfile.TemporaryDirectory(prefix="freehand-acp-") as cwd:
            acp = client(cli, cwd, {spec["name"] for spec in tool_specs}, loop)
            try:
                await acp.start()
                await acp.request("initialize", {
                    "protocolVersion": 1,
                    "clientCapabilities": {},
                    "clientInfo": {"name": "freehand", "version": "0.1.6"},
                }, timeout=30.0)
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
                    acp.prepare(session_params, str(request.get("prompt") or ""), tool_specs)
                sess = await acp.request("session/new", session_params, timeout=45.0)
                acp.session_id = sess.get("sessionId")
                if not acp.session_id:
                    raise Problem("ACP server did not return a sessionId.", status=502)

                if request.get("operation") == "models":
                    emit(result=acp.models(sess))
                    return

                resolved_model = await acp.configure(sess, request)
                items = None
                while request:
                    previous, output = await query(acp, request, mcp, resolved_model, items, control=control)
                    if output is None:
                        request = previous
                        break
                    request = await read()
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
            finally:
                if control is not None:
                    control.acp = None
                mcp.close()
                await acp.close()


async def main(dialect) -> None:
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
