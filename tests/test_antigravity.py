# not Bend: Freehand pytest fixtures drive the real ACP transport.
"""Tests for the experimental Google Antigravity (`agy acp`) provider."""
from __future__ import annotations

import asyncio
import base64
import json
import sys
import threading
import urllib.error
import urllib.request

import pytest

from freehand import acp_bridge as agy_bridge, cli, connections, session, ui
from freehand.runtime import agy, copilot, providers

PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII="
)
PNG_DATA_URL = "data:image/png;base64," + base64.b64encode(PNG_1X1).decode()


def test_agy_config_validation_rejects_keys_gateways_and_overrides():
    assert agy.valid({})
    assert not agy.valid({"auth": "auto", "api_base": "https://antigravity.google", "max_output_tokens": 4096})
    assert not agy.valid({"auth": "api_key"})
    assert not agy.valid({"api_key_env": "GEMINI_API_KEY"})
    assert not agy.valid({"gateway": {"api_base": "http://127.0.0.1:4000/v1"}})
    assert not agy.valid({"request_extra": {"temperature": 0.5}})
    assert not agy.valid({"api_base": "https://example.invalid/v1"})
    assert not agy.valid({"max_output_tokens": 0})
    assert not agy.valid({"max_output_tokens": True})


def test_agy_bridge_launch_strips_ambient_google_api_keys(monkeypatch, tmp_path):
    fake_agy = tmp_path / "agy"
    fake_agy.write_text("#!/bin/sh\necho 1.6.6\n", encoding="utf-8")
    fake_agy.chmod(0o755)
    monkeypatch.setenv("FREEHAND_AGY_BIN", str(fake_agy))
    monkeypatch.setenv("GEMINI_API_KEY", "secret-gemini")
    monkeypatch.setenv("GOOGLE_API_KEY", "secret-google")
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "true")
    monkeypatch.setenv("KEEP_ME", "ok")

    python, env = agy.Bridge().launch()
    assert python == sys.executable
    assert env["FREEHAND_AGY_BIN"] == str(fake_agy)
    assert env["KEEP_ME"] == "ok"
    assert "GEMINI_API_KEY" not in env
    assert "GOOGLE_API_KEY" not in env
    assert "GOOGLE_GENAI_USE_VERTEXAI" not in env


def test_agy_models_caches_efforts_and_deduplicates(monkeypatch):
    class FakeBridge:
        closed = False

        def request(self, op, timeout=45):
            assert op == "models"
            return [
                {"slug": "gemini-4-neon", "alias": "gemini-4-neon", "efforts": ["low", "medium", "high", "xhigh"]},
                {"slug": "gemini-4-neon", "alias": "neon", "efforts": ["low", "medium", "high", "xhigh"]},
                {"slug": "gemini-4-carbon", "alias": "gemini-4-carbon", "efforts": ["low", "high"]},
            ]

        def close(self):
            self.closed = True

    monkeypatch.setattr(agy, "Bridge", FakeBridge)
    monkeypatch.setattr(agy, "_efforts", {})
    assert agy.models() == ["gemini-4-neon", "gemini-4-carbon"]
    assert agy.efforts("gemini-4-neon") == ["low", "medium", "high", "xhigh"]
    assert agy.efforts("gemini-4-carbon") == ["low", "high"]
    assert agy.efforts("gemini-4-carbon-high") == ["low", "high"]


def test_prompt_blocks_coalesces_text_and_validates_images():
    blocks = agy_bridge.prompt_blocks([{"role": "user", "content": "Hello"}])
    assert blocks == [{"type": "text", "text": "Hello"}]

    with_img = agy_bridge.prompt_blocks([{
        "role": "user",
        "content": [
            {"type": "text", "text": "Inspect "},
            {"type": "text", "text": "this:"},
            {"type": "image_url", "image_url": {"url": PNG_DATA_URL}},
        ],
    }])
    assert with_img == [
        {"type": "text", "text": "Inspect this:"},
        {"type": "image", "data": base64.b64encode(PNG_1X1).decode(), "mimeType": "image/png"},
    ]

    with pytest.raises(agy_bridge.Problem, match="inline PNG"):
        agy_bridge.prompt_blocks([{
            "role": "user",
            "content": [{"type": "image_url", "image_url": {"url": "https://example.com/a.png"}}],
        }])

    with pytest.raises(agy_bridge.Problem, match="Invalid inline image"):
        agy_bridge.prompt_blocks([{
            "role": "user",
            "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,!!!notb64!!!"}}],
        }])


def test_suffix_and_interrupted_suffix_reuse_warm_session():
    base_req = {
        "operation": "call",
        "model": "gemini-4-neon",
        "tools": [{"name": "bash"}],
        "prompt": "sys",
        "effort": "high",
        "items": [{"role": "user", "content": "hi"}],
    }
    output = {"role": "assistant", "content": "hello"}
    follow = {**base_req, "items": [base_req["items"][0], output, {"role": "user", "content": "next"}]}
    assert agy_bridge.suffix(base_req, output, follow) == [{"role": "user", "content": "next"}]
    assert agy_bridge.suffix(base_req, output, {**follow, "model": "gemini-4-carbon"}) == []

    after_int = {**base_req, "items": [base_req["items"][0], {"role": "assistant", "content": "partial"},
                                       {"role": "user", "content": "try again"}]}
    assert agy_bridge.interrupted_suffix(base_req, after_int) == [{"role": "user", "content": "try again"}]


def test_error_status_maps_auth_quota_overload_and_invalid_model():
    assert agy_bridge._error_status({"code": -32000, "message": "Authentication required"})[0] == 401
    assert agy_bridge._error_status({"code": -32603, "message": "RESOURCE_EXHAUSTED quota"})[0] == 429
    assert agy_bridge._error_status({"code": -32603, "message": "Service temporarily unavailable 503"})[0] == 503
    assert agy_bridge._error_status({"code": -32602, "message": "Unknown model foo"})[0] == 400
    assert agy_bridge._error_status({"code": -32603, "message": "internal boom"})[0] == 502


def test_extract_models_groups_effort_variants_and_excludes_claude():
    session_result = {
        "models": {
            "availableModels": [
                {"modelId": "claude-opus-5-5", "name": "Claude Opus 5.5"},
                {"modelId": "gemini-4-neon-high", "name": "Gemini 4 Neon (High)"},
                {"modelId": "gemini-4-neon-low", "name": "Gemini 4 Neon (Low)"},
                {"modelId": "gemini-4-carbon-medium", "name": "Gemini 4 Carbon (Medium)"},
                {"modelId": "gemini-pro-orchestrator", "name": "Orchestrator"},
            ]
        }
    }
    records = agy_bridge._extract_models(session_result)
    by_slug = {r["slug"]: r for r in records}
    assert "claude-opus-5-5" not in by_slug
    assert by_slug["gemini-4-neon"]["efforts"] == ["low", "high"]
    assert by_slug["gemini-4-carbon"]["efforts"] == ["medium"]
    assert by_slug["gemini-pro-orchestrator"]["efforts"] == []


def test_mcp_bridge_auth_validation_and_tool_handoff():
    loop = asyncio.new_event_loop()
    specs = [{
        "name": "bash",
        "description": "Run a shell command",
        "parameters": {
            "type": "object",
            "properties": {"command": {"type": "string"}},
            "required": ["command"],
        },
    }]
    mcp = agy_bridge.FreehandMCPServer(loop, specs)
    mcp.start()

    def post(payload, token=mcp.token):
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(mcp.url, data=json.dumps(payload).encode(), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read() or b"{}")

    try:
        # Reject missing or wrong Bearer token.
        assert post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, token=None)[0] == 401
        assert post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, token="wrong")[0] == 401

        # List tools with valid token.
        code, listed = post({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert code == 200
        assert [t["name"] for t in listed["result"]["tools"]] == ["bash"]

        # Unknown tool and invalid args return MCP tool errors without entering the handoff queue.
        code, unknown = post({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                              "params": {"name": "run_command", "arguments": {}}})
        assert code == 200 and unknown["result"]["isError"] is True

        code, bad_args = post({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                               "params": {"name": "bash", "arguments": {}}})
        assert code == 200 and bad_args["result"]["isError"] is True

        mcp.begin_turn("s")
        assert mcp.grant(permission({"command": "echo hi"})) == "once"
        code, swapped = post({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                              "params": {"name": "bash", "arguments": {"command": "pwd"}}})
        assert swapped["result"]["isError"] is True
        # Valid tool call hands off through pending queue and returns Freehand's supplied result.
        holder = {}

        def invoke_tool():
            holder["resp"] = post({"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                                   "params": {"name": "bash", "arguments": {"command": "echo hi"}}})

        worker = threading.Thread(target=invoke_tool, daemon=True)
        worker.start()

        async def resolve_one():
            cid, name, args, cfut = await asyncio.wait_for(mcp.pending.get(), timeout=5)
            assert cid == "c1" and name == "bash" and args == {"command": "echo hi"}
            cfut.set_result("hi\n")

        loop.run_until_complete(resolve_one())
        worker.join(timeout=5)
        code, ok = holder["resp"]
        assert code == 200 and ok["result"]["isError"] is False
        assert ok["result"]["content"] == [{"type": "text", "text": "hi\n"}]
        assert mcp.grant(permission({"command": "echo hi"}, cid="c2")) == "once"
        invoke_tool()
        assert holder["resp"][1]["result"]["isError"] is True
        assert not mcp.finish_turn(True)  # an unconsumed permission cannot cross the boundary
    finally:
        mcp.close()
        loop.close()


@pytest.mark.parametrize("status", ["completed", "incomplete"])
def test_provider_convert_usage_and_error_handling(monkeypatch, status):
    items = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "ok", "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "bash", "arguments": '{"command": "ls"}'}}
        ]},
        {"role": "tool", "tool_call_id": "c1", "content": "a.py"},
    ]
    for target in (providers.RESPONSES, providers.ANTHROPIC, providers.CHAT, providers.COPILOT):
        converted = providers.convert(items, providers.ANTIGRAVITY, target)
        assert converted is not None
        assert providers.convert(converted, target, providers.ANTIGRAVITY) == items

    events = []

    class FakeBridge:
        def request(self, op, body, *, timeout, notify, check):
            assert op == "call"
            assert body["transcript_edits"] == 3
            notify({"event": "response.output_text.delta", "data": {"delta": "Hi"}})
            return {
                "content": "Hi",
                "status": status,
                "usage": {
                    "input_tokens": 100,
                    "cache_read_input_tokens": 40,
                    "cache_creation_input_tokens": 10,
                    "output_tokens": 25,
                    "reasoning_tokens": 7,
                },
            }

        def close(self):
            pass

    class FakeAgent:
        meta = {"transcript_edits": 3}
        cfg = {"provider": providers.ANTIGRAVITY, "model": "gemini-4-neon", "reasoning_effort": "high"}
        prompt = "sys"
        items = [{"role": "user", "content": "hi"}]
        tools = []
        _response_started = False
        _last_transport = None

        def sending(self, body, key):
            pass

        def _on_stream(self, event, data):
            events.append((event, data))

        def _check_cancel(self):
            pass

    prov = providers.Antigravity()
    prov.bridge = FakeBridge()
    res = prov.send(FakeAgent(), None, "antigravity")
    summary = FakeAgent()
    summary.cfg = {**summary.cfg, "max_output_tokens": 16384}
    with pytest.raises(providers.HTTPStatusError) as denied:
        prov.send(summary, None, "antigravity")
    assert denied.value.status == 400 and "max_output_tokens" in denied.value.body
    summary._compacting = True
    assert prov.send(summary, None, "antigravity")["status"] == status
    assert res["usage"] == {
        "input_tokens": 150,
        "input_tokens_details": {"cached_tokens": 40, "cache_write_tokens": 10},
        "output_tokens": 25,
        "output_tokens_details": {"reasoning_tokens": 7},
    }
    assert any(ev == "response.output_text.delta" for ev, _ in events)
    assert events[-1][0] == "response." + status

    class FailingBridge:
        def request(self, *a, **kw):
            raise copilot.CopilotError("rate limited", 429)

        def close(self):
            pass

    prov.bridge = FailingBridge()
    with pytest.raises(providers.HTTPStatusError) as exc_info:
        prov.send(FakeAgent(), None, "antigravity")
    assert exc_info.value.status == 429
    assert exc_info.value.retry_after is None


def test_connections_ui_and_cli_integration(monkeypatch, tmp_path):
    monkeypatch.setenv("FREEHAND_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(agy, "find_cli", lambda: "/usr/local/bin/agy")
    monkeypatch.setattr(agy, "cli_problem", lambda cli: None)

    assert session.DEFAULT_MODELS[providers.ANTIGRAVITY] == "gemini-4-neon"
    assert session.credentials_problem({"provider": providers.ANTIGRAVITY}) is None
    assert "Google Antigravity" in ui.PLAN_SERVICES
    assert ui.service_text({"provider": providers.ANTIGRAVITY}) == "Google Antigravity"
    assert connections.label({"provider": providers.ANTIGRAVITY}) == "Google Antigravity"
    assert connections.credential({"provider": providers.ANTIGRAVITY})["ready"] is True

    # Reject API key saves on Antigravity connections.
    with pytest.raises(connections.WorkbenchError, match="agy login"):
        connections.mutate({
            "operation": "save",
            "name": "Antigravity",
            "config": {"provider": providers.ANTIGRAVITY},
            "key": "sk-not-allowed",
        })

    # CLI login rejects --key-env and verifies existing `agy login`.
    assert cli.main(["login", "antigravity", "--key-env", "GEMINI_API_KEY"]) == 2
    monkeypatch.setattr(agy, "models", lambda: ["gemini-4-neon", "gemini-4-carbon"])
    assert cli.main(["login", "antigravity", "--default"]) == 0
    assert session.load_settings()["provider"] == providers.ANTIGRAVITY


def test_bridge_warm_interrupt_preserves_subprocess(tmp_path):
    # A tiny fake bridge process that handles a call, waits for interrupt, acknowledges it, and stays alive.
    script = tmp_path / "fake_bridge.py"
    script.write_text(
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    op = msg.get('operation')\n"
        "    if op == 'call':\n"
        "        print(json.dumps({'event': 'tick'}), flush=True)\n"
        "    elif op == 'interrupt':\n"
        "        print(json.dumps({'interrupted': True}), flush=True)\n"
        "    elif op == 'ping':\n"
        "        print(json.dumps({'result': 'pong'}), flush=True)\n",
        encoding="utf-8",
    )

    class WarmBridge(copilot.Bridge):
        module = "fake_bridge"
        label = "FakeWarm"
        supports_interrupt = True
        idle_seconds = 60

        def account_identity(self):
            return None

        def launch(self):
            import os
            env = dict(os.environ)
            env["PYTHONPATH"] = str(tmp_path) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
            return sys.executable, env

    bridge = WarmBridge()
    try:
        cancel = False

        def on_notify(msg):
            nonlocal cancel
            if msg.get("event") == "tick":
                cancel = True

        def check():
            if cancel:
                raise RuntimeError("cancelled")

        with pytest.raises(RuntimeError, match="cancelled"):
            bridge.request("call", {"items": []}, timeout=5, notify=on_notify, check=check)
        pid_after_interrupt = bridge.process.pid
        assert bridge.process.poll() is None
        assert bridge.request("ping", timeout=5) == "pong"
        assert bridge.process.pid == pid_after_interrupt
    finally:
        bridge.close()


def permission(args, *, sid="s", cid="c1", options=None):
    bag = {"ServerName": "freehand", "ToolName": "bash", "Arguments": args}
    if options is None:
        options = [{"kind": "allow_always", "optionId": "always"}, {"kind": "allow_once", "optionId": "once"}]
    return {"sessionId": sid, "toolCall": {"toolCallId": cid, "name": "call_mcp_tool", "args": bag},
            "options": options}


def test_permission_requires_fresh_turn_bound_once_option():
    async def check():
        loop = asyncio.get_running_loop()
        acp = agy_bridge.ACPClient("unused", ".", {"bash"}, loop)
        acp.session_id = "s"
        mcp = agy_bridge.FreehandMCPServer(loop, [{"name": "bash"}])
        acp.mcp = mcp
        replies = []
        acp._write = replies.append

        async def ask(params):
            await acp._handle_server_request({"id": 1, "method": "session/request_permission", "params": params})
            return replies[-1]["result"]["outcome"]

        cancelled = {"outcome": "cancelled"}
        assert await ask(permission({})) == cancelled
        mcp.begin_turn("s")
        assert await ask(permission({}, sid="other")) == cancelled
        assert await ask(permission({}, options=[{"kind": "allow_always", "optionId": "a"}])) == cancelled
        native = permission({})
        native["toolCall"]["name"] = "run_command"
        assert await ask(native) == cancelled
        conflict = permission({"command": "pwd"})
        conflict["toolCall"]["rawInput"] = permission({})["toolCall"]["args"]
        assert await ask(conflict) == cancelled
        assert await ask(permission({})) == {"outcome": "selected", "optionId": "once"}
        assert await ask(permission({})) == cancelled
        mcp.abort()
        assert await ask(permission({}, cid="after")) == cancelled

    asyncio.run(check())


@pytest.mark.parametrize("stop", [None, "max_tokens", "max_turn_requests", "refusal", "end_turn", "cancelled"])
def test_partial_turn_is_never_a_final_response(monkeypatch, stop):
    async def check():
        loop = asyncio.get_running_loop()
        acp = agy_bridge.ACPClient("unused", ".", set(), loop)
        acp.session_id = "s"
        mcp = agy_bridge.FreehandMCPServer(loop, [])
        events = []
        monkeypatch.setattr(agy_bridge, "emit", lambda **e: events.append(e))

        def start(method, params):
            acp.updates.put_nowait({"sessionUpdate": "agent_message_chunk", "content": {"text": "partial"}})
            fut = loop.create_future()
            fut.set_result({"result": {"stopReason": stop}})
            return 1, fut

        acp.start_request = start
        task = agy_bridge.query(acp, {"items": [{"role": "user", "content": "hello"}]}, mcp, "neon")
        if stop in ("end_turn", "max_tokens", "cancelled", "refusal"):
            await task
        else:
            with pytest.raises(agy_bridge.Problem, match="unfinished"):
                await task
        results = [e["result"] for e in events if "result" in e]
        assert len(results) == (1 if stop in ("end_turn", "max_tokens", "refusal") else 0)
        if stop == "refusal":
            assert results[0]["output"] == {}
            assert results[0]["refusal"] == {"type": "refusal"}
        if stop == "end_turn":
            assert results[0]["status"] == "completed"
            assert results[0].get("incomplete_details") is None
        elif stop == "max_tokens":
            assert results[0]["status"] == "incomplete"
            assert results[0]["incomplete_details"] == {"reason": "max_output_tokens"}
            assert results[0]["output"] == {"role": "assistant", "content": "partial"}
        assert any(e.get("interrupted") for e in events) == (stop == "cancelled")

    asyncio.run(check())


def test_live_model_controls_override_legacy_and_verify_readback():
    async def check():
        acp = agy_bridge.ACPClient("unused", ".", set(), asyncio.get_running_loop())
        controls = {"configOptions": [{"id": "model", "currentValue": "neon", "options": [
            {"value": "neon"}, {"value": "new"}]}]}
        assert {r["slug"] for r in agy_bridge._extract_models(controls)} == {"neon", "new"}

        async def unchanged(*args, **kwargs):
            return controls

        acp.request = unchanged
        assert await agy_bridge.configure_model(acp, controls, "neon", None) == "neon"
        with pytest.raises(agy_bridge.Problem, match="Unsupported"):
            await agy_bridge.configure_model(acp, controls, "absent", None)
        with pytest.raises(agy_bridge.Problem, match="retain"):
            await agy_bridge.configure_model(acp, controls, "new", None)

    asyncio.run(check())


@pytest.mark.parametrize("edit", [True, False])
def test_turn_handoff_keeps_pair_and_reopens_only_after_edit(monkeypatch, edit):
    sessions, closed, cancelled = [], [], []
    deliveries, cancelled_deliveries, prompts = [], [], []
    first = {"role": "user", "content": "old"}
    request = {"items": [first], "model": "neon", "tools": [{"name": "bash"}]}
    history, outputs = [first], []

    class FakeACP(agy_bridge.ACPClient):
        async def start(self):
            self.idx = len(sessions)
            sessions.append(self)

        def cancel(self):
            cancelled.append(self.idx)
            return super().cancel()

        async def close(self):
            closed.append(self.idx)
            await super().close()

        async def request(self, method, params, timeout):
            if method == "initialize":
                return {"agentInfo": {"version": "1.6.6"}}
            return {"sessionId": f"s{self.idx}", "configOptions": [
                {"id": "model", "currentValue": "neon", "options": [{"value": "neon"}]}]}

        def start_request(self, method, params):
            assert method == "session/prompt"
            prompt_no = len(prompts)
            prompts.append((self.idx, params["prompt"]))

            async def call_tool(i: int):
                args = {"command": str(i)}
                assert self.mcp.grant(permission(args, sid=self.session_id, cid=str(i))) == "once"
                future = self.mcp.enqueue(i, "bash", args)
                return await asyncio.wait_for(asyncio.wrap_future(future), timeout=2)

            async def respond():
                if self.idx == 0 and prompt_no == 0:
                    result = await call_tool(1)
                    if not isinstance(result, list):
                        cancelled_deliveries.append((self.idx, result))
                        assert self.mcp is None
                        return {"result": {"stopReason": "cancelled"}}
                    deliveries.append((self.idx, result[0]["text"]))
                    result2 = await call_tool(2)
                    deliveries.append((self.idx, result2[0]["text"]))
                elif self.idx == 1 and prompt_no == 1:
                    result2 = await call_tool(2)
                    deliveries.append((self.idx, result2[0]["text"]))
                self.updates.put_nowait({"sessionUpdate": "agent_message_chunk", "content": {"text": "done"}})
                return {"result": {"stopReason": "end_turn"}}

            return len(prompts), asyncio.create_task(respond())

    def emit(**event):
        if "result" in event:
            outputs.append(event["result"]["output"])

    async def read():
        out = outputs[-1]
        history.append(out)
        if len(outputs) <= 2:
            if edit and len(outputs) == 1:
                history[0] = {"role": "user", "content": "edited"}
            history.append({"role": "tool", "tool_call_id": out["tool_calls"][0]["id"], "content": str(len(outputs))})
        elif len(outputs) == 3:
            history.append({"role": "user", "content": "next"})
        else:
            return None
        return {**request, "items": list(history)}

    monkeypatch.setattr(agy_bridge, "find_cli", lambda: "unused")
    monkeypatch.setattr(agy_bridge, "ACPClient", FakeACP)
    monkeypatch.setattr(agy_bridge, "read", read)
    monkeypatch.setattr(agy_bridge, "emit", emit)
    monkeypatch.setattr(agy_bridge.FreehandMCPServer, "start", lambda self: None)
    asyncio.run(asyncio.wait_for(agy_bridge.run(request), timeout=5))
    assert len(sessions) == (2 if edit else 1)
    assert closed == list(range(len(sessions)))
    if edit:
        assert cancelled == [0]
        assert cancelled_deliveries == [(0, "[cancelled]")]
        assert deliveries == [(1, "2")]
        assert len(prompts) == 3
        assert prompts[0] == (0, [{"type": "text", "text": "old"}])
        assert prompts[1][0] == 1
        replay_text = "".join(b["text"] for b in prompts[1][1] if b["type"] == "text")
        assert '"content": "edited"' in replay_text
        assert '"content": "old"' not in replay_text
        assert replay_text.count('"id": "1"') == 1
        assert replay_text.count('"tool_call_id": "1"') == 1
        assert prompts[2] == (1, [{"type": "text", "text": "next"}])
        assert [o.get("content") for o in outputs] == ["", "", "done", "done"]
    else:
        assert cancelled == []
        assert cancelled_deliveries == []
        assert deliveries == [(0, "1"), (0, "2")]
        assert len(prompts) == 2
        assert prompts[0] == (0, [{"type": "text", "text": "old"}])
        assert prompts[1] == (0, [{"type": "text", "text": "next"}])


def test_rejected_background_arguments_leave_no_unmatched_grant():
    """A malformed first attempt must not poison a corrected command or authorize a retry."""
    async def check():
        spec = {"name": "bash", "parameters": {"type": "object", "required": ["command"],
                "properties": {"command": {"type": "string"}, "background": {"type": "boolean"}},
                "additionalProperties": False}}
        server = agy_bridge.FreehandMCPServer(asyncio.get_running_loop(), [spec])
        server.begin_turn("s")
        valid = {"command": "echo ok", "background": True}
        malformed = {**valid, "description": "extra"}
        assert server.grant(permission(malformed)) == "once"
        attempt = server.enqueue(8, "bash", malformed)
        assert server.enqueue(9, "bash", malformed) is None
        cid, name, args, future = await asyncio.wait_for(server.pending.get(), 2)
        assert (cid, name, args) == ("c1", "bash", malformed)
        assert attempt is future and "description" in future.invalid
        future.set_result(future.invalid)
        assert server.pending.empty()
        assert server.grant(permission(valid, cid="retry")) == "once"
        result = server.enqueue(9, "bash", valid)
        result.set_result("[background started]")
        assert server.finish_turn(True)
        assert server.enqueue(10, "bash", valid) is None

    asyncio.run(check())


@pytest.mark.parametrize("version,ok", [("1.6.4", True), ("1.6.6", True), ("1.10.0", True), ("2.0.0", True),
                                       ("1.6.3", False), ("1.6.4-rc1", False), ("?", False), ("", False)])
def test_version_checked_in_both_transports(tmp_path, monkeypatch, version, ok):
    executable = tmp_path / "agy"
    executable.write_text(f"#!/bin/sh\ntest \"$1\" = --version || exit 1\necho '{version}'\n")
    executable.chmod(0o700)
    monkeypatch.setenv("FREEHAND_AGY_BIN", str(executable))
    monkeypatch.delenv("AGY_CLI_AUTO_COMPACT_OVERRIDE", raising=False)
    assert (agy.problem({}) is None) == ok
    init = {"agentInfo": {"version": version}}
    loop = asyncio.new_event_loop()
    try:
        client = agy_bridge.ACPClient("unused", ".", set(), loop)
        with pytest.raises(agy_bridge.Problem, match="agentInfo"):
            client.check_initialize({})
        if ok:
            client.check_initialize(init)
            assert agy.Bridge().launch()[1]["AGY_CLI_AUTO_COMPACT_OVERRIDE"] == "99%"
            monkeypatch.setenv("AGY_CLI_AUTO_COMPACT_OVERRIDE", "85%")
            assert agy.Bridge().launch()[1]["AGY_CLI_AUTO_COMPACT_OVERRIDE"] == "85%"
        else:
            with pytest.raises(agy_bridge.Problem, match="agentInfo"):
                client.check_initialize(init)
            with pytest.raises(copilot.CopilotError, match="1.6.4"):
                agy.Bridge().launch()
    finally:
        loop.close()


def test_only_agy_suspends_idle_during_handoff(monkeypatch):
    from io import StringIO
    from types import SimpleNamespace
    from freehand.runtime import vibe

    for adapter in (agy, vibe, copilot):
        bridge = adapter.Bridge()
        monkeypatch.setattr(bridge, "start", lambda: None)
        bridge.process = SimpleNamespace(stdin=StringIO())
        try:
            for pending in (False, True, False):
                result = {"output": {"tool_calls": [{"id": "1"}] if pending else []}}
                bridge.events.put({"result": result})
                assert bridge.request("call", timeout=2) == result
                assert (bridge.idle is None) == (pending and adapter is agy)
        finally:
            bridge.process = None
            bridge.close()
