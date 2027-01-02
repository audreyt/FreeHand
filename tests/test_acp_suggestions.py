# not Bend: pytest drives Freehand's shared ACP bridge, suggestions manager, /btw, and TUI offline.
"""Stateless warm ACP sidecar support for next-question suggestions and /btw."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
import textwrap

import pytest

import test_next_question as existing
from freehand import acp_binding, acp_bridge, btw, session, suggestions, vibe_bridge
from freehand.runtime import providers
from freehand.runtime.agent import Agent
from repl_driver import Driver, wait_until

pytestmark = pytest.mark.skipif(os.name == "nt", reason="ACP sidecar tests use POSIX fake CLI scripts")


def _write_fake_cli(path: Path, log_path: Path, *, kind: str, replies: list[str],
                    supports_close: bool = True, efforts: list[str] | None = None,
                    block_first_prompt: bool = False, fail_close: bool = False) -> Path:
    """Create an offline fake `agy` or `vibe-acp` stdio JSON-RPC peer that logs every request."""
    assert kind in ("agy", "vibe")
    if efforts is None:
        efforts = ["medium", "high"] if kind == "agy" else ["off", "low", "high"]
    script = textwrap.dedent(f"""\
        #!{sys.executable}
        # not Bend: offline test-only fake ACP CLI responder.
        import json, os, sys, threading, time
        from pathlib import Path

        if "--version" in sys.argv:
            print("1.6.7")
            sys.exit(0)

        LOG = Path({str(log_path)!r})
        KIND = {kind!r}
        REPLIES = {replies!r}
        SUPPORTS_CLOSE = {supports_close!r}
        EFFORTS = {efforts!r}
        BLOCK_FIRST = {block_first_prompt!r}
        FAIL_CLOSE = {fail_close!r}
        PID = os.getpid()
        STATE = Path({str(log_path.with_suffix(".state.json"))!r})

        def record(entry):
            entry["pid"] = PID
            entry["kind"] = KIND
            with LOG.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\\n")

        def next_reply():
            idx = 0
            if STATE.exists():
                idx = json.loads(STATE.read_text(encoding="utf-8")).get("idx", 0)
            reply = REPLIES[min(idx, len(REPLIES) - 1)]
            STATE.write_text(json.dumps({{"idx": idx + 1}}), encoding="utf-8")
            return idx, reply

        def send(obj):
            sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\\n")
            sys.stdout.flush()

        sess_counter = 0
        cancel_events = {{}}
        inbox = []
        lock = threading.Lock()

        def handle_prompt(mid, sid, prompt_blocks):
            idx, reply = next_reply()
            record({{"method": "session/prompt", "sessionId": sid, "prompt": prompt_blocks, "idx": idx}})
            ev = cancel_events.setdefault(sid, threading.Event())
            if BLOCK_FIRST and idx == 0:
                ev.wait(10.0)
                send({{"jsonrpc": "2.0", "id": mid, "result": {{"stopReason": "cancelled"}}}})
                return
            if reply:
                half = max(1, len(reply) // 2)
                for chunk in (reply[:half], reply[half:]):
                    if chunk:
                        send({{
                            "jsonrpc": "2.0",
                            "method": "session/update",
                            "params": {{
                                "sessionId": sid,
                                "update": {{
                                    "sessionUpdate": "agent_message_chunk",
                                    "content": {{"type": "text", "text": chunk}},
                                }},
                            }},
                        }})
            send({{"jsonrpc": "2.0", "id": mid, "result": {{"stopReason": "end_turn"}}}})

        for raw in sys.stdin:
            if not raw.strip():
                continue
            msg = json.loads(raw)
            method = msg.get("method")
            mid = msg.get("id")
            params = msg.get("params") or {{}}
            if method == "initialize":
                record({{"method": "initialize"}})
                scaps = {{"close": {{}}}} if SUPPORTS_CLOSE else {{}}
                res = {{
                    "protocolVersion": 1,
                    "agentCapabilities": {{"sessionCapabilities": scaps}},
                }}
                if KIND == "agy":
                    res["agentInfo"] = {{"name": "Fake Agy", "version": "1.6.7"}}
                send({{"jsonrpc": "2.0", "id": mid, "result": res}})
            elif method == "session/new":
                sess_counter += 1
                sid = f"{{KIND}}-{{PID}}-{{sess_counter}}"
                record({{"method": "session/new", "sessionId": sid, "params": params}})
                model_val = "gemini-4-neon" if KIND == "agy" else "vibe-local"
                cfg_opts = [{{"id": "model", "currentValue": model_val,
                             "options": [{{"value": model_val}}]}}]
                if KIND == "agy":
                    if EFFORTS:
                        cfg_opts.append({{"id": "thought_level", "currentValue": EFFORTS[-1],
                                         "options": [{{"value": v}} for v in EFFORTS]}})
                else:
                    cfg_opts.append({{"id": "mode", "currentValue": "ask",
                                     "options": [{{"value": "ask"}}]}})
                    if EFFORTS:
                        cfg_opts.append({{"id": "thinking", "currentValue": EFFORTS[-1],
                                         "options": [{{"value": v}} for v in EFFORTS]}})
                send({{"jsonrpc": "2.0", "id": mid, "result": {{"sessionId": sid, "configOptions": cfg_opts}}}})
            elif method == "session/set_config_option":
                record({{"method": "session/set_config_option", "params": params}})
                cid = params.get("configId")
                val = params.get("value")
                model_val = "gemini-4-neon" if KIND == "agy" else "vibe-local"
                cfg_opts = [{{"id": "model", "currentValue": val if cid == "model" else model_val,
                             "options": [{{"value": model_val}}]}}]
                if KIND == "agy":
                    if EFFORTS:
                        cur = val if cid == "thought_level" else EFFORTS[-1]
                        cfg_opts.append({{"id": "thought_level", "currentValue": cur,
                                         "options": [{{"value": v}} for v in EFFORTS]}})
                else:
                    cfg_opts.append({{"id": "mode", "currentValue": "ask",
                                     "options": [{{"value": "ask"}}]}})
                    if EFFORTS:
                        cfg_opts.append({{"id": "thinking", "currentValue": val if cid == "thinking" else EFFORTS[-1],
                                         "options": [{{"value": v}} for v in EFFORTS]}})
                send({{"jsonrpc": "2.0", "id": mid, "result": {{"configOptions": cfg_opts}}}})
            elif method == "session/prompt":
                sid = params.get("sessionId")
                t = threading.Thread(target=handle_prompt, args=(mid, sid, params.get("prompt") or []), daemon=True)
                t.start()
            elif method == "session/cancel":
                sid = params.get("sessionId")
                record({{"method": "session/cancel", "sessionId": sid}})
                cancel_events.setdefault(sid, threading.Event()).set()
            elif method == "session/close":
                sid = params.get("sessionId")
                record({{"method": "session/close", "sessionId": sid}})
                if FAIL_CLOSE:
                    send({{"jsonrpc": "2.0", "id": mid, "error": {{"code": -32000, "message": "close failed"}}}})
                else:
                    send({{"jsonrpc": "2.0", "id": mid, "result": {{}}}})
            elif mid is not None:
                send({{"jsonrpc": "2.0", "id": mid, "error": {{"code": -32601, "message": "unknown"}}}})
    """)
    path.write_text(script, encoding="utf-8")
    path.chmod(0o700)
    return path


def _read_log(log_path: Path) -> list[dict]:
    if not log_path.exists():
        return []
    return [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _enable_full_context() -> None:
    session.save_setting("next_question", True)


def _setup_parent(tmp_path: Path, provider: str, *, model: str, effort: str = "high") -> Agent:
    parent = Agent(tmp_path / "parent")
    base = "https://antigravity.google" if provider == providers.ANTIGRAVITY else "https://vibe.mistral.ai"
    parent.cfg.update(provider=provider, model=model, api_base=base, auth="auto", api_key_env=None,
                      reasoning_effort=effort, next_question=True)
    parent.provider = providers.get(provider)
    parent.prompt = "Parent system prompt"
    parent.items = [parent.provider.user([{"type": "input_text", "text": "Build the ACP sidecar"}])]
    parent.transcript_sha = "sha-turn-1"
    return parent


def test_sidecar_policy_gates_drive_bridge_and_prepare(monkeypatch):
    loop = asyncio.new_event_loop()
    try:
        agy_client = acp_bridge.ACPClient("", "", {"bash"}, loop)
        vibe_client = vibe_bridge.Client("", "", {"bash"}, loop)

        p_stateful, p_ephemeral, p_notools = {}, {}, {}
        agy_client.prepare(p_stateful, "BASE", [{"name": "bash"}], ephemeral=False)
        agy_client.prepare(p_ephemeral, "BASE", [], ephemeral=True)
        agy_client.prepare(p_notools, "BASE", [], ephemeral=False)
        assert acp_bridge.FREEHAND_ROUTING_HEADER in p_stateful["_meta"]["antigravity"]["systemPrompt"]["append"]
        assert p_ephemeral["_meta"]["antigravity"]["systemPrompt"]["append"] == "BASE"
        assert p_notools["_meta"]["antigravity"]["systemPrompt"]["append"] == "BASE"

        vibe_client.prepare({}, "BASE", [{"name": "bash"}], ephemeral=False)
        assert "Use only Freehand MCP tools." in vibe_client.prefix
        vibe_client.prepare({}, "BASE", [], ephemeral=True)
        assert vibe_client.prefix == "BASE"

        # Breaking the generated Bend gate must change the caller (proves no duplicated policy).
        monkeypatch.setattr(acp_binding, "route_tools", lambda e, t: True)
        p_flipped = {}
        agy_client.prepare(p_flipped, "BASE", [], ephemeral=True)
        assert acp_bridge.FREEHAND_ROUTING_HEADER in p_flipped["_meta"]["antigravity"]["systemPrompt"]["append"]
        vibe_client.prepare({}, "BASE", [], ephemeral=True)
        assert "Use only Freehand MCP tools." in vibe_client.prefix

        # Ephemeral requests with tools are rejected by admit_ephemeral before starting a session.
        with pytest.raises(acp_bridge.Problem) as exc:
            loop.run_until_complete(acp_bridge.run(
                {"operation": "call", "ephemeral": True, "tools": [{"name": "bash"}], "items": []},
                dialect=(lambda: "/bin/true", "missing", acp_bridge.ACPClient, acp_bridge.FreehandMCPServer),
            ))
        assert exc.value.status == 400
    finally:
        loop.close()


@pytest.mark.parametrize("provider,kind,env_var,model,expected_effort", [
    (providers.ANTIGRAVITY, "agy", "FREEHAND_AGY_BIN", "gemini-4-neon", "medium"),
    (providers.MISTRAL_VIBE, "vibe", "FREEHAND_VIBE_BIN", "vibe-local", "off"),
])
def test_acp_suggestions_warm_sidecar_reuses_process_and_closes_sessions(
    tmp_path, monkeypatch, provider, kind, env_var, model, expected_effort
):
    log = tmp_path / "acp.jsonl"
    cli = _write_fake_cli(tmp_path / f"fake-{kind}", log, kind=kind,
                          replies=["Run the tests", "", "Commit the patch"])
    monkeypatch.setenv(env_var, str(cli))
    _enable_full_context()

    parent = _setup_parent(tmp_path, provider, model=model, effort="high")
    manager = suggestions.Suggestions(parent.state_dir / "suggestion.json", lambda _: None)
    try:
        for turn_name, expected_status, expected_text in [
            ("ctx-sha-turn-1", "ready", "Run the tests"),
            ("ctx-sha-turn-2", "empty", ""),
            ("ctx-sha-turn-3", "ready", "Commit the patch"),
        ]:
            parent.transcript_sha = turn_name.removeprefix("ctx-")
            manager.request(turn_name, parent)
            res = existing.finished(manager)
            assert res["status"] == expected_status
            assert res["text"] == expected_text

        assert parent.provider.bridge is None  # mainline bridge is untouched
        events = _read_log(log)
        inits = [e for e in events if e["method"] == "initialize"]
        news = [e for e in events if e["method"] == "session/new"]
        closes = [e for e in events if e["method"] == "session/close"]
        configs = [e for e in events if e["method"] == "session/set_config_option"]
        prompts = [e for e in events if e["method"] == "session/prompt"]

        # One warm CLI process handled all three stateless turns, closing every session cleanly.
        assert len({e["pid"] for e in events}) == 1
        assert len(inits) == 1
        assert len(news) == 3
        assert len(closes) == 3
        assert [n["sessionId"] for n in news] == [c["sessionId"] for c in closes]
        assert all(n["params"]["mcpServers"] == [] for n in news)
        if kind == "agy":
            for n in news:
                append = n["params"]["_meta"]["antigravity"]["systemPrompt"]["append"]
                assert acp_bridge.FREEHAND_ROUTING_HEADER not in append
        else:
            for p in prompts:
                assert "Use only Freehand MCP tools." not in json.dumps(p["prompt"])
        effort_sets = [c["params"]["value"] for c in configs
                       if c["params"]["configId"] in ("thought_level", "thinking")]
        assert effort_sets == [expected_effort] * 3
    finally:
        manager.close()


def test_mainline_transcript_edit_does_not_stale_warm_sidecar(tmp_path, monkeypatch):
    log = tmp_path / "acp.jsonl"
    cli = _write_fake_cli(tmp_path / "fake-agy", log, kind="agy", replies=["First guess", "Second guess"])
    monkeypatch.setenv("FREEHAND_AGY_BIN", str(cli))
    _enable_full_context()

    parent = _setup_parent(tmp_path, providers.ANTIGRAVITY, model="gemini-4-neon")
    parent.items = [parent.provider.user([{"type": "input_text", "text": "BEFORE_MAINLINE_EDIT"}])]
    manager = suggestions.Suggestions(parent.state_dir / "suggestion.json", lambda _: None)
    try:
        parent.transcript_sha = "sha-1"
        manager.request("ctx-sha-1", parent)
        assert existing.finished(manager)["text"] == "First guess"

        # Mainline edits its own transcript.json / items in place.
        parent.items = [parent.provider.user([{"type": "input_text", "text": "AFTER_MAINLINE_EDIT"}])]
        parent.meta["transcript_edits"] += 1
        parent.transcript_sha = "sha-2"

        manager.request("ctx-sha-2", parent)
        assert existing.finished(manager)["text"] == "Second guess"

        events = _read_log(log)
        prompts = [e for e in events if e["method"] == "session/prompt"]
        assert len({e["pid"] for e in events}) == 1  # warm process stayed alive
        assert len(prompts) == 2
        assert "BEFORE_MAINLINE_EDIT" in json.dumps(prompts[0]["prompt"])
        assert "AFTER_MAINLINE_EDIT" in json.dumps(prompts[1]["prompt"])
        assert "BEFORE_MAINLINE_EDIT" not in json.dumps(prompts[1]["prompt"])
    finally:
        manager.close()


def test_acp_suggestion_recycles_process_when_session_close_unsupported(tmp_path, monkeypatch):
    log = tmp_path / "acp.jsonl"
    cli = _write_fake_cli(tmp_path / "fake-agy", log, kind="agy",
                          replies=["One", "Two"], supports_close=False)
    monkeypatch.setenv("FREEHAND_AGY_BIN", str(cli))
    _enable_full_context()

    parent = _setup_parent(tmp_path, providers.ANTIGRAVITY, model="gemini-4-neon")
    manager = suggestions.Suggestions(parent.state_dir / "suggestion.json", lambda _: None)
    try:
        parent.transcript_sha = "s1"
        manager.request("ctx-s1", parent)
        assert existing.finished(manager)["text"] == "One"

        parent.transcript_sha = "s2"
        manager.request("ctx-s2", parent)
        assert existing.finished(manager)["text"] == "Two"

        events = _read_log(log)
        assert len({e["pid"] for e in events}) == 2
        assert not [e for e in events if e["method"] == "session/close"]
    finally:
        manager.close()


def test_acp_suggestion_cancel_keeps_warm_sidecar_when_clean(tmp_path, monkeypatch):
    log = tmp_path / "acp.jsonl"
    cli = _write_fake_cli(tmp_path / "fake-agy", log, kind="agy",
                          replies=["Never shown", "After cancel"], block_first_prompt=True)
    monkeypatch.setenv("FREEHAND_AGY_BIN", str(cli))
    _enable_full_context()

    parent = _setup_parent(tmp_path, providers.ANTIGRAVITY, model="gemini-4-neon")
    manager = suggestions.Suggestions(parent.state_dir / "suggestion.json", lambda _: None)
    try:
        parent.transcript_sha = "c1"
        manager.request("ctx-c1", parent)
        wait_until(lambda: any(e["method"] == "session/prompt" for e in _read_log(log)), timeout=6)
        manager.cancel()
        assert existing.finished(manager)["status"] == "cancelled"
        wait_until(lambda: manager.agent is None, timeout=6)

        parent.transcript_sha = "c2"
        manager.request("ctx-c2", parent)
        assert existing.finished(manager)["text"] == "After cancel"

        events = _read_log(log)
        news = [e for e in events if e["method"] == "session/new"]
        cancels = [e for e in events if e["method"] == "session/cancel"]
        assert len({e["pid"] for e in events}) == 1
        assert cancels and {e["sessionId"] for e in cancels} == {news[0]["sessionId"]}
        assert len([e for e in events if e["method"] == "session/close"]) == 2
    finally:
        manager.close()


def test_acp_suggestion_provider_switch_closes_old_sidecar(tmp_path, monkeypatch):
    log = tmp_path / "acp.jsonl"
    agy_cli = _write_fake_cli(tmp_path / "fake-agy", log, kind="agy", replies=["Agy next"])
    vibe_cli = _write_fake_cli(tmp_path / "fake-vibe", log, kind="vibe", replies=["Vibe next"])
    monkeypatch.setenv("FREEHAND_AGY_BIN", str(agy_cli))
    monkeypatch.setenv("FREEHAND_VIBE_BIN", str(vibe_cli))
    _enable_full_context()

    parent = _setup_parent(tmp_path, providers.ANTIGRAVITY, model="gemini-4-neon")
    manager = suggestions.Suggestions(parent.state_dir / "suggestion.json", lambda _: None)
    try:
        parent.transcript_sha = "p1"
        manager.request("ctx-p1", parent)
        assert existing.finished(manager)["text"] == "Agy next"
        old_bridge = manager._sidecar[1]
        assert old_bridge.process is not None and old_bridge.process.poll() is None

        parent.cfg.update(provider=providers.MISTRAL_VIBE, model="vibe-local",
                          api_base="https://vibe.mistral.ai")
        parent.provider = providers.get(providers.MISTRAL_VIBE)
        parent.transcript_sha = "p2"
        manager.request("ctx-p2", parent)
        assert existing.finished(manager)["text"] == "Vibe next"
        assert old_bridge.process is None
        new_bridge = manager._sidecar[1]
        assert new_bridge.process is not None
    finally:
        manager.close()
    assert new_bridge.process is None


@pytest.mark.parametrize("provider,kind,env_var,model", [
    (providers.ANTIGRAVITY, "agy", "FREEHAND_AGY_BIN", "gemini-4-neon"),
    (providers.MISTRAL_VIBE, "vibe", "FREEHAND_VIBE_BIN", "vibe-local"),
])
def test_acp_btw_streams_tool_free_and_closes_bridge(tmp_path, monkeypatch, provider, kind, env_var, model):
    log = tmp_path / "btw.jsonl"
    reply = "Sidecar answer.\nSecond line."
    cli = _write_fake_cli(tmp_path / f"fake-{kind}", log, kind=kind, replies=[reply])
    monkeypatch.setenv(env_var, str(cli))

    parent = _setup_parent(tmp_path, provider, model=model, effort="persistent")
    sentinel = object()
    parent.provider.bridge = sentinel  # must never be touched by /btw
    parent.items.append({
        "role": "assistant", "content": "",
        "tool_calls": [{"id": "call_1", "type": "function",
                        "function": {"name": "bash", "arguments": '{"command": "sleep 60"}'}}],
    })
    chunks: list[str] = []
    answer = btw.Question(parent, "What is it running?").answer(chunks.append)
    assert answer == reply
    assert "".join(chunks) == reply
    assert parent.provider.bridge is sentinel

    events = _read_log(log)
    news = [e for e in events if e["method"] == "session/new"]
    closes = [e for e in events if e["method"] == "session/close"]
    prompts = [e for e in events if e["method"] == "session/prompt"]
    assert len(news) == 1 and news[0]["params"]["mcpServers"] == []
    assert len(closes) == 1 and closes[0]["sessionId"] == news[0]["sessionId"]
    prompt_blob = json.dumps(prompts[0]["prompt"])
    assert "[still pending in the main conversation]" in prompt_blob
    assert "What is it running?" in prompt_blob
    if kind == "agy":
        append = news[0]["params"]["_meta"]["antigravity"]["systemPrompt"]["append"]
        assert acp_bridge.FREEHAND_ROUTING_HEADER not in append
    else:
        assert "Use only Freehand MCP tools." not in prompt_blob
    # The disposable /btw subprocess must exit cleanly once answer() returns.
    pid = news[0]["pid"]
    def gone():
        try:
            os.kill(pid, 0)
            return False
        except ProcessLookupError:
            return True
    wait_until(gone, timeout=5, what="disposable /btw ACP peer to exit")


def test_acp_terminal_ghost_suggestion_end_to_end(tmp_path, monkeypatch):
    log = tmp_path / "tui.jsonl"
    cli = _write_fake_cli(tmp_path / "fake-agy", log, kind="agy",
                          replies=["Would you like tests?", "Add ACP tests"])
    monkeypatch.setenv("FREEHAND_AGY_BIN", str(cli))
    session.save_setting("provider", providers.ANTIGRAVITY)
    session.save_setting("model", "gemini-4-neon")
    session.save_setting("api_base", "https://antigravity.google")
    session.save_setting("auth", "auto")
    session.save_setting("reasoning_effort", "high")
    _enable_full_context()

    drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
    try:
        drv.turn("Implement sidecar")
        area = drv.app.prompt
        wait_until(lambda: area._suggestion() == "Add ACP tests", timeout=10)
        assert not area.buffer.text
        drv.send("\t")
        wait_until(lambda: area.buffer.text == "Add ACP tests", timeout=4)
        assert drv.app.turns_started == 1
        sidecar = drv.app.suggestions._sidecar
        assert sidecar is not None and sidecar[1].process is not None
        drv.send("\x15")
        wait_until(lambda: not area.buffer.text, timeout=4)
    finally:
        drv.quit()
        drv.app.agent.provider.close()
    assert sidecar[1].process is None
    events = _read_log(log)
    news = [e for e in events if e["method"] == "session/new"]
    assert len(news) == 2
    # Mainline session registered MCP tools; sidecar session registered none and closed itself.
    assert any(n["params"]["mcpServers"] for n in news)
    assert any(n["params"]["mcpServers"] == [] for n in news)
    assert len([e for e in events if e["method"] == "session/close"]) == 1
    assert len({e["pid"] for e in events}) == 2


def test_acp_suggestion_recycles_process_when_session_close_fails(tmp_path, monkeypatch):
    log = tmp_path / "fail-close.jsonl"
    cli = _write_fake_cli(tmp_path / "fake-agy", log, kind="agy",
                          replies=["First", "Second"], fail_close=True)
    monkeypatch.setenv("FREEHAND_AGY_BIN", str(cli))
    _enable_full_context()

    parent = _setup_parent(tmp_path, providers.ANTIGRAVITY, model="gemini-4-neon")
    manager = suggestions.Suggestions(parent.state_dir / "suggestion.json", lambda _: None)
    try:
        parent.transcript_sha = "f1"
        manager.request("ctx-f1", parent)
        assert existing.finished(manager)["text"] == "First"

        parent.transcript_sha = "f2"
        manager.request("ctx-f2", parent)
        assert existing.finished(manager)["text"] == "Second"

        events = _read_log(log)
        assert len({e["pid"] for e in events}) == 2
        assert len([e for e in events if e["method"] == "session/close"]) == 2
    finally:
        manager.close()
