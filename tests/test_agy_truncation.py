# not Bend: pytest regression suite for Antigravity ACP truncation adapter and Freehand loop.
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import os
import stat
import sys
from pathlib import Path

import pytest

from fakes import load_runtime, make_session, meta, transcript
from freehand import acp_bridge, agy_turn as turn
from freehand.runtime import providers
from test_antigravity import permission


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=5))


def test_stop_and_settle_kernel_truth_tables():
    for ended in (False, True):
        for limited in (False, True):
            for cancelled in (False, True):
                expected = 3 if cancelled else (1 if (ended and not limited) else (2 if (limited and not ended) else 0))
                assert turn.stop(ended, limited, cancelled) == expected

    for stable in (False, True):
        for valid in (False, True):
            for limited in (False, True):
                for cancelled in (False, True):
                    expected = 3 if cancelled else (0 if (not stable or not valid) else (2 if limited else 1))
                    assert turn.settle(stable, valid, limited, cancelled) == expected


def test_max_tokens_preserves_partial_text_and_usage(monkeypatch):
    async def check():
        loop = asyncio.get_running_loop()
        acp = acp_bridge.ACPClient("unused", ".", set(), loop)
        acp.session_id = "s"
        mcp = acp_bridge.FreehandMCPServer(loop, [])
        events = []
        monkeypatch.setattr(acp_bridge, "emit", lambda **e: events.append(e))

        def start(method, params):
            acp.updates.put_nowait({"sessionUpdate": "agent_thought_chunk", "content": {"text": "plan"}})
            acp.updates.put_nowait({"sessionUpdate": "agent_message_chunk", "content": {"text": "partial answer"}})
            acp.updates.put_nowait({
                "sessionUpdate": "usage_update",
                "used": 145,
                "_meta": {"antigravity": {"turnUsage": {
                    "inputTokens": 100, "cachedReadTokens": 40, "cachedWriteTokens": 5,
                    "outputTokens": 30, "thoughtTokens": 12,
                }}},
            })
            async def finish():
                await asyncio.sleep(0)
                return {"result": {
                    "stopReason": "max_tokens",
                    "usage": {
                        "inputTokens": 100, "cachedReadTokens": 40, "cachedWriteTokens": 5,
                        "outputTokens": 32, "thoughtTokens": 12,
                    },
                }}

            return 1, asyncio.create_task(finish())

        acp.start_request = start
        req = {"items": [{"role": "user", "content": "write a long reply"}]}
        prev, out = await acp_bridge.query(acp, req, mcp, "gemini-4-neon")
        assert prev is req
        assert out == {"role": "assistant", "content": "partial answer"}

        results = [e["result"] for e in events if "result" in e]
        assert len(results) == 1
        res = results[0]
        assert res["status"] == "incomplete"
        assert res["incomplete_details"] == {"reason": "max_output_tokens"}
        assert res["output"] == {"role": "assistant", "content": "partial answer"}
        assert res["model"] == "gemini-4-neon"
        assert res["usage"] == {
            "input_tokens": 100,
            "cache_read_input_tokens": 40,
            "cache_creation_input_tokens": 5,
            "output_tokens": 32,
            "reasoning_tokens": 12,
        }
        assert res["_provider_context_tokens"] == 145
        assert not any(e.get("interrupted") for e in events)

    _run(check())


def test_max_tokens_without_text_emits_incomplete_while_end_turn_rejects_empty(monkeypatch):
    async def check(stop):
        loop = asyncio.get_running_loop()
        acp = acp_bridge.ACPClient("unused", ".", set(), loop)
        acp.session_id = "s"
        mcp = acp_bridge.FreehandMCPServer(loop, [])
        events = []
        monkeypatch.setattr(acp_bridge, "emit", lambda **e: events.append(e))

        def start(method, params):
            acp.updates.put_nowait({"sessionUpdate": "agent_thought_chunk", "content": {"text": "deep thought"}})
            fut = loop.create_future()
            fut.set_result({"result": {"stopReason": stop, "usage": {"inputTokens": 50, "thoughtTokens": 64}}})
            return 1, fut

        acp.start_request = start
        req = {"items": [{"role": "user", "content": "think hard"}]}
        if stop == "max_tokens":
            _, out = await acp_bridge.query(acp, req, mcp, "neon")
            assert out == {"role": "assistant", "content": ""}
            results = [e["result"] for e in events if "result" in e]
            assert len(results) == 1
            assert results[0]["status"] == "incomplete"
            assert results[0]["incomplete_details"] == {"reason": "max_output_tokens"}
            assert results[0]["usage"]["reasoning_tokens"] == 64
        else:
            with pytest.raises(acp_bridge.Problem, match="without an answer"):
                await acp_bridge.query(acp, req, mcp, "neon")
            assert not any("result" in e for e in events)

    _run(check("max_tokens"))
    _run(check("end_turn"))


@pytest.mark.parametrize("payload", [
    {"result": {"stopReason": None}},
    {"result": {"stopReason": ""}},
    {"result": {"stopReason": "max_turn_requests"}},
    {"result": {"stopReason": "max_output_tokens"}},
    {"result": {"stopReason": "length"}},
    {"result": {"stopReason": "MAX_TOKENS"}},
    {"result": {"stopReason": "unknown"}},
    {"result": {"stopReason": 123}},
    {"result": {}},
    {"result": None},
    {"result": ["max_tokens"]},
    {"result": "max_tokens"},
])
def test_only_exact_max_tokens_becomes_incomplete(monkeypatch, payload):
    async def check():
        loop = asyncio.get_running_loop()
        acp = acp_bridge.ACPClient("unused", ".", set(), loop)
        acp.session_id = "s"
        mcp = acp_bridge.FreehandMCPServer(loop, [])
        events = []
        monkeypatch.setattr(acp_bridge, "emit", lambda **e: events.append(e))

        def start(method, params):
            acp.updates.put_nowait({"sessionUpdate": "agent_message_chunk", "content": {"text": "partial"}})
            fut = loop.create_future()
            fut.set_result(payload)
            return 1, fut

        acp.start_request = start
        with pytest.raises(acp_bridge.Problem, match="unfinished") as exc_info:
            await acp_bridge.query(acp, {"items": [{"role": "user", "content": "hi"}]}, mcp, "neon")
        assert exc_info.value.status == 422
        assert not any("result" in e for e in events)
        assert not any(e.get("interrupted") for e in events)

    _run(check())


@pytest.mark.parametrize("loose_end,match", [
    ("unconsumed_grant", "unfinished"),
    ("active_future_in_flight", "unfinished"),
    ("unfinished_future", "stopped before tool handoff|unfinished"),
    ("pending_queue_item", "stopped before tool handoff|unfinished"),
])
def test_max_tokens_with_loose_ends_is_rejected(monkeypatch, loose_end, match):
    async def check():
        loop = asyncio.get_running_loop()
        acp = acp_bridge.ACPClient("unused", ".", {"bash"}, loop)
        acp.session_id = "s"
        spec = {"name": "bash", "parameters": {"type": "object", "required": ["command"],
                "properties": {"command": {"type": "string"}}}}
        mcp = acp_bridge.FreehandMCPServer(loop, [spec])
        events = []
        monkeypatch.setattr(acp_bridge, "emit", lambda **e: events.append(e))

        def start(method, params):
            acp.updates.put_nowait({"sessionUpdate": "agent_message_chunk", "content": {"text": "partial"}})
            if loose_end == "unconsumed_grant":
                assert mcp.grant(permission({"command": "echo hi"}, cid="c1")) == "once"
            elif loose_end == "active_future_in_flight":
                mcp._active_futures.add(concurrent.futures.Future())
            elif loose_end == "unfinished_future":
                assert mcp.grant(permission({"command": "echo hi"}, cid="c1")) == "once"
                fut_tool = mcp.enqueue(1, "bash", {"command": "echo hi"})
                assert fut_tool is not None
            elif loose_end == "pending_queue_item":
                done_fut = concurrent.futures.Future()
                done_fut.set_result("done")
                mcp.pending.put_nowait(("c1", "bash", {"command": "echo hi"}, done_fut))
            fut = loop.create_future()
            fut.set_result({"result": {"stopReason": "max_tokens"}})
            return 1, fut

        acp.start_request = start
        with pytest.raises(acp_bridge.Problem, match=match) as exc_info:
            await acp_bridge.query(acp, {"items": [{"role": "user", "content": "hi"}]}, mcp, "neon")
        assert exc_info.value.status == 422
        assert not any("result" in e for e in events)
        assert not any(e.get("interrupted") for e in events)

    _run(check())


def test_cancellation_wins_over_max_tokens_and_emits_no_result(monkeypatch):
    async def check():
        loop = asyncio.get_running_loop()
        acp = acp_bridge.ACPClient("unused", ".", set(), loop)
        acp.session_id = "s"
        cancelled_calls = []
        acp.cancel = lambda: cancelled_calls.append(True)
        control = acp_bridge._Control()
        mcp = acp_bridge.FreehandMCPServer(loop, [], control=control)
        events = []
        monkeypatch.setattr(acp_bridge, "emit", lambda **e: events.append(e))

        def start(method, params):
            acp.updates.put_nowait({"sessionUpdate": "agent_message_chunk", "content": {"text": "partial"}})

            async def resolve_with_interrupt():
                await asyncio.sleep(0)
                control.interrupted.set()
                return {"result": {"stopReason": "max_tokens"}}

            return 1, asyncio.create_task(resolve_with_interrupt())

        acp.start_request = start
        _, out = await acp_bridge.query(
            acp, {"items": [{"role": "user", "content": "hi"}]}, mcp, "neon", control=control,
        )
        assert out is acp_bridge.INTERRUPTED
        assert not any("result" in e for e in events)
        assert any(e.get("interrupted") for e in events)
        assert cancelled_calls

    _run(check())


@pytest.mark.parametrize("stops,expected", [
    (("end_turn", "end_turn"), "completed"),
    (("end_turn", "max_tokens"), "incomplete"),
    (("max_tokens", "end_turn"), "incomplete"),
    (("max_tokens", "max_tokens"), "incomplete"),
    (("max_tokens", "refusal"), "error"),
    (("max_tokens", "max_turn_requests"), "error"),
    (("max_tokens", None), "error"),
    (("end_turn", "refusal"), "error"),
    (("end_turn", None), "error"),
    (("max_tokens", "cancelled"), "cancelled"),
    (("refusal", "cancelled"), "cancelled"),
    (("cancelled", "waiting"), "cancelled"),
])
def test_multi_prompt_stop_aggregation(monkeypatch, stops, expected):
    """Mid-turn steering opens a second session/prompt; settlement must aggregate every prompt's stopReason."""
    monkeypatch.setattr(acp_bridge, "_DRAIN_TIMEOUT", 0.05)
    async def check():
        loop = asyncio.get_running_loop()
        acp = acp_bridge.ACPClient("unused", ".", {"bash"}, loop)
        acp.session_id = "s"
        acp.cancel = lambda: None
        spec = {"name": "bash", "parameters": {"type": "object", "required": ["command"],
                "properties": {"command": {"type": "string"}}}}
        mcp = acp_bridge.FreehandMCPServer(loop, [spec])
        events = []
        monkeypatch.setattr(acp_bridge, "emit", lambda **e: events.append(e))

        first_req = {"items": [{"role": "user", "content": "start"}], "model": "neon", "tools": [spec]}
        steer_started = asyncio.Event()
        prompts = []

        def start(method, params):
            idx = len(prompts)
            prompts.append(params["prompt"])
            if idx == 0:
                async def main_prompt():
                    args = {"command": "echo ok"}
                    assert mcp.grant(permission(args, cid="c1")) == "once"
                    cfut = mcp.enqueue(1, "bash", args)
                    await asyncio.wait_for(asyncio.wrap_future(cfut), timeout=2)
                    await steer_started.wait()
                    acp.updates.put_nowait({"sessionUpdate": "agent_message_chunk", "content": {"text": "part1 "}})
                    return {"result": {"stopReason": stops[0], "usage": {"inputTokens": 20, "outputTokens": 10}}}

                return 1, asyncio.create_task(main_prompt())

            steer_started.set()

            async def steer_prompt():
                if stops[1] == "waiting":
                    await asyncio.Event().wait()
                await asyncio.sleep(0)
                acp.updates.put_nowait({"sessionUpdate": "agent_message_chunk", "content": {"text": "part2"}})
                return {"result": {"stopReason": stops[1], "usage": {"inputTokens": 30, "outputTokens": 15}}}

            return 2, asyncio.create_task(steer_prompt())

        async def fake_read():
            tool_out = events[-1]["result"]["output"]
            return {
                **first_req,
                "items": [
                    *first_req["items"],
                    tool_out,
                    {"role": "tool", "tool_call_id": "c1", "content": "ok"},
                    {"role": "user", "content": "steer"},
                ],
            }

        acp.start_request = start
        monkeypatch.setattr(acp_bridge, "read", fake_read)

        task = acp_bridge.query(acp, first_req, mcp, "neon")
        if expected == "error":
            with pytest.raises(acp_bridge.Problem, match="unfinished") as exc_info:
                await task
            assert exc_info.value.status == 422
            # Only the intermediate tool-handoff result was emitted; no final/incomplete result.
            assert len([e for e in events if "result" in e]) == 1
            assert not any(e.get("interrupted") for e in events)
        elif expected == "cancelled":
            _, out = await task
            assert out is acp_bridge.INTERRUPTED
            assert len([e for e in events if "result" in e]) == 1
            assert any(e.get("interrupted") for e in events)
        else:
            _, out = await task
            results = [e["result"] for e in events if "result" in e]
            assert len(results) == 2
            final = results[-1]
            assert final["status"] == expected
            if expected == "incomplete":
                assert final["incomplete_details"] == {"reason": "max_output_tokens"}
            else:
                assert final.get("incomplete_details") is None
            assert final["output"] == out

    _run(check())


def test_providers_antigravity_preserves_incomplete_and_converts_usage():
    events = []

    class FakeBridge:
        def request(self, op, data=None, timeout=60, notify=None, check=None):
            notify({"event": "response.output_text.delta", "data": {"delta": "half"}})
            return {
                "output": {"role": "assistant", "content": "half"},
                "usage": {
                    "input_tokens": 100, "cache_read_input_tokens": 20, "cache_creation_input_tokens": 5,
                    "output_tokens": 40, "reasoning_tokens": 8,
                },
                "model": "gemini-4-neon",
                "status": "incomplete",
                "incomplete_details": {"reason": "max_output_tokens"},
                "_provider_context_tokens": 125,
            }

        def close(self):
            pass

    class FakeAgent:
        cfg = {"provider": "antigravity", "model": "gemini-4-neon", "api_base": "https://antigravity.google"}
        prompt = "sys"
        items = [{"role": "user", "content": "go"}]
        tools = []
        _last_transport = None
        _response_started = False

        def sending(self, body, key):
            pass

        def _on_stream(self, ev, data):
            events.append((ev, data))

        def _check_cancel(self):
            pass

    prov = providers.Antigravity()
    prov.bridge = FakeBridge()
    res = prov.send(FakeAgent(), None, "antigravity")
    assert res["status"] == "incomplete"
    assert res["incomplete_details"] == {"reason": "max_output_tokens"}
    assert res["output"] == {"role": "assistant", "content": "half"}
    assert res["_provider_context_tokens"] == 125
    assert res["usage"] == {
        "input_tokens": 125,
        "input_tokens_details": {"cached_tokens": 20, "cache_write_tokens": 5},
        "output_tokens": 40,
        "output_tokens_details": {"reasoning_tokens": 8},
    }
    assert providers.context_exhausted(res) is False
    assert any(ev == "response.output_text.delta" for ev, _ in events)


def _write_fake_agy_cli(tmp_path: Path, script_turns: list[dict], log_path: Path, on_prompt="") -> Path:
    cli = tmp_path / "fake-agy"
    cli.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "if '--version' in sys.argv: print('1.6.6'); sys.exit(0)\n"
        f"TURNS = {json.dumps(script_turns)}\n"
        f"LOG = {str(log_path)!r}\n"
        "state = {'sessions': 0, 'prompts': []}\n"
        "def save():\n"
        "    with open(LOG, 'w', encoding='utf-8') as f:\n"
        "        json.dump(state, f)\n"
        "def send(obj):\n"
        "    sys.stdout.write(json.dumps(obj) + '\\n')\n"
        "    sys.stdout.flush()\n"
        "for line in sys.stdin:\n"
        "    line = line.strip()\n"
        "    if not line:\n"
        "        continue\n"
        "    msg = json.loads(line)\n"
        "    method = msg.get('method')\n"
        "    mid = msg.get('id')\n"
        "    if method == 'initialize':\n"
        "        send({'jsonrpc': '2.0', 'id': mid, 'result': "
        "{'protocolVersion': 1, 'agentInfo': {'version': '1.6.6'}}})\n"
        "    elif method == 'session/new':\n"
        "        servers = msg['params']['mcpServers']\n"
        "        state['sessions'] += 1\n"
        "        save()\n"
        "        send({'jsonrpc': '2.0', 'id': mid, 'result': {\n"
        "            'sessionId': f'sess-{state[\"sessions\"]}',\n"
        "            'configOptions': [{'id': 'model', 'currentValue': 'gemini-4-neon',\n"
        "                               'options': [{'value': 'gemini-4-neon'}]}],\n"
        "        }})\n"
        "    elif method == 'session/prompt':\n"
        f"{on_prompt}\n"
        "        idx = len(state['prompts'])\n"
        "        state['prompts'].append(msg['params']['prompt'])\n"
        "        save()\n"
        "        turn = TURNS[idx]\n"
        "        if turn.get('text'):\n"
        "            send({'jsonrpc': '2.0', 'method': 'session/update', 'params': {\n"
        "                'sessionId': msg['params']['sessionId'],\n"
        "                'update': {'sessionUpdate': 'agent_message_chunk',\n"
        "                           'content': {'text': turn['text']}},\n"
        "            }})\n"
        "        if turn.get('usage'):\n"
        "            send({'jsonrpc': '2.0', 'method': 'session/update', 'params': {\n"
        "                'sessionId': msg['params']['sessionId'],\n"
        "                'update': {'sessionUpdate': 'usage_update', 'used': turn.get('used', 0),\n"
        "                           '_meta': {'antigravity': {'turnUsage': turn['usage']}}},\n"
        "            }})\n"
        "        send({'jsonrpc': '2.0', 'id': mid, 'result': {\n"
        "            'stopReason': turn.get('stop'),\n"
        "            'usage': turn.get('usage'),\n"
        "        }})\n",
        encoding="utf-8",
    )
    cli.chmod(cli.stat().st_mode | stat.S_IXUSR)
    return cli


def _configure_antigravity_env(monkeypatch, tmp_path: Path, fake_cli: Path) -> None:
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    src_dir = str(Path(__file__).resolve().parents[1] / "src")
    cur_pp = os.environ.get("PYTHONPATH", "")
    monkeypatch.setenv("PYTHONPATH", src_dir + (os.pathsep + cur_pp if cur_pp else ""))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("FREEHAND_HOME", str(home / ".freehand"))
    monkeypatch.setenv("FREEHAND_AGY_BIN", str(fake_cli))


def test_native_agent_loop_continues_after_antigravity_max_tokens(monkeypatch, tmp_path):
    """Real Agent loop + Antigravity provider + acp_bridge subprocess continues on max_tokens and reuses warm ACP."""
    log_path = tmp_path / "acp_log.json"
    fake_cli = _write_fake_agy_cli(tmp_path, [
        {
            "text": "first half",
            "stop": "max_tokens",
            "used": 125,
            "usage": {"inputTokens": 100, "cachedReadTokens": 20, "cachedWriteTokens": 5,
                      "outputTokens": 40, "thoughtTokens": 10},
        },
        {
            "text": "second half",
            "stop": "end_turn",
            "used": 210,
            "usage": {"inputTokens": 180, "cachedReadTokens": 30, "cachedWriteTokens": 0,
                      "outputTokens": 25, "thoughtTokens": 5},
        },
    ], log_path)
    _configure_antigravity_env(monkeypatch, tmp_path, fake_cli)

    h = make_session(
        tmp_path,
        "https://antigravity.google",
        provider="antigravity",
        model="gemini-4-neon",
        status_line=False,
    )
    runtime = load_runtime(h)
    agent = runtime.Agent(h)
    try:
        rc = agent.run()
    finally:
        agent.provider.close()

    assert rc == 0
    m = meta(h)
    assert m["status"] == "done"
    assert m["finish_summary"] == "second half"
    assert m["turn"] == m["model_calls"] == 2
    assert m["output_tokens"] == 65
    assert m["reasoning_tokens"] == 15

    items = transcript(h)
    assert {"role": "assistant", "content": "first half"} in items
    assert {"role": "assistant", "content": "second half"} in items
    cutoff_notes = [
        it["content"] for it in items
        if it.get("role") == "user" and isinstance(it.get("content"), str)
        and "the model response was cut off" in it["content"]
    ]
    assert len(cutoff_notes) == 1
    assert '"reason": "max_output_tokens"' in cutoff_notes[0]

    acp_log = json.loads(log_path.read_text(encoding="utf-8"))
    assert acp_log["sessions"] == 1
    assert len(acp_log["prompts"]) == 2
    assert "max_output_tokens" in acp_log["prompts"][1][0]["text"]


@pytest.mark.parametrize("reason,status", [("refusal", "stopped_refusal"), ("unknown", "error"),
                                            ("max_turn_requests", "error")])
def test_native_agent_loop_fails_without_retry_on_abnormal_stop(monkeypatch, tmp_path, reason, status):
    """A known refusal is distinct from a malformed stop or a per-turn request limit."""
    log_path = tmp_path / "acp_log.json"
    fake_cli = _write_fake_agy_cli(tmp_path, [
        {"text": "partial", "stop": reason, "usage": {"inputTokens": 50, "outputTokens": 10}},
    ], log_path)
    _configure_antigravity_env(monkeypatch, tmp_path, fake_cli)

    h = make_session(
        tmp_path,
        "https://antigravity.google",
        provider="antigravity",
        model="gemini-4-neon",
        status_line=False,
    )
    runtime = load_runtime(h)
    agent = runtime.Agent(h)
    try:
        rc = agent.run()
    finally:
        agent.provider.close()

    assert rc == (0 if status == "stopped_refusal" else 1)
    m = meta(h)
    assert m["status"] == status
    assert "partial" not in json.dumps(transcript(h))
    acp_log = json.loads(log_path.read_text(encoding="utf-8"))
    assert len(acp_log["prompts"]) == 1


def test_query_delegates_decision_to_agy_turn_kernel(monkeypatch):
    """Breaking turn.stop or turn.settle must change acp_bridge.query's behavior (no duplicated policy)."""
    async def run_once():
        loop = asyncio.get_running_loop()
        acp = acp_bridge.ACPClient("unused", ".", set(), loop)
        acp.session_id = "s"
        mcp = acp_bridge.FreehandMCPServer(loop, [])
        events = []
        monkeypatch.setattr(acp_bridge, "emit", lambda **e: events.append(e))

        def start(method, params):
            acp.updates.put_nowait({"sessionUpdate": "agent_message_chunk", "content": {"text": "partial"}})
            fut = loop.create_future()
            fut.set_result({"result": {"stopReason": "max_tokens"}})
            return 1, fut

        acp.start_request = start
        await acp_bridge.query(acp, {"items": [{"role": "user", "content": "hi"}]}, mcp, "neon")
        return events

    with monkeypatch.context() as mp:
        mp.setattr(acp_bridge.turn, "settle", lambda stable, valid, limited, cancelled: 0)
        with pytest.raises(acp_bridge.Problem, match="unfinished"):
            _run(run_once())

    with monkeypatch.context() as mp:
        mp.setattr(acp_bridge.turn, "stop", lambda ended, limited, cancelled: 0)
        with pytest.raises(acp_bridge.Problem, match="unfinished"):
            _run(run_once())


def test_invalid_handoff_is_recorded_once_then_corrected(monkeypatch, tmp_path):
    """Exercise actual MCP, bridge, digest and headless loop. A valid command with an extra field must not run."""
    path = tmp_path / "acp_log.json"
    cli = _write_fake_agy_cli(tmp_path, [{"text": "done", "stop": "end_turn"}], path, on_prompt="""
        server, = servers
        import urllib.request
        for n in (1, 2):
            args = {'command': 'echo OK >> marker'}
            if n == 1:
                args['description'] = 'not declared in headless mode'
            call = {'name': 'mcp_freehand_bash', 'kind': 'other', 'toolCallId': str(n), 'args': args}
            send({'id': 100 + n, 'method': 'session/request_permission', 'params': {
                'sessionId': msg['params']['sessionId'], 'toolCall': call,
                'options': [{'kind': 'allow_once', 'optionId': 'once'}]}})
            assert json.loads(next(sys.stdin))['result']['outcome']['optionId'] == 'once'
            body = {'id': n, 'method': 'tools/call', 'params': {'name': 'bash', 'arguments': args}}
            headers = {h['name']: h['value'] for h in server['headers']}
            req = urllib.request.Request(server['url'], json.dumps(body).encode(), headers)
            with urllib.request.urlopen(req, timeout=8) as r:
                result = json.load(r)['result']
                assert result['isError'] == (n == 1)
""")
    _configure_antigravity_env(monkeypatch, tmp_path, cli)
    monkeypatch.delenv("FREEHAND_AGY_LAZY", raising=False)
    h = make_session(tmp_path, "https://antigravity.google", provider="antigravity", model="gemini-4-neon",
                     status_line=False, max_turns=4)
    agent = load_runtime(h).Agent(h)
    try:
        assert agent.run() == 0
    finally:
        agent.provider.close()
    assert meta(h)["tool_calls"] == 2
    assert meta(h)["model_calls"] == 3
    assert (tmp_path / "work" / "marker").read_text().splitlines() == ["OK"]
    results = [it for it in transcript(h) if it.get("role") == "tool"]
    assert [it["tool_call_id"] for it in results] == ["1", "2"]
    assert "description" in results[0]["content"] and "nothing was run" in results[0]["content"]
    assert json.loads(path.read_text())["sessions"] == 1
