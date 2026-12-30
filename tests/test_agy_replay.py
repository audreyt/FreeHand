# not Bend: Freehand pytest fixtures drive the real ACP transport.
"""Focused tests for immediate edited transcript replay on the Antigravity ACP transport."""
from __future__ import annotations

import asyncio
import base64

import pytest

from freehand import acp_bridge
PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII="
)
PNG_DATA_URL = "data:image/png;base64," + base64.b64encode(PNG_1X1).decode()


def permission(args, *, sid="s", cid="c1", options=None):
    bag = {"ServerName": "freehand", "ToolName": "bash", "Arguments": args}
    if options is None:
        options = [{"kind": "allow_always", "optionId": "always"}, {"kind": "allow_once", "optionId": "once"}]
    return {"sessionId": sid, "toolCall": {"toolCallId": cid, "name": "call_mcp_tool", "args": bag},
            "options": options}


def _base_req(items: list[dict]) -> dict:
    return {"items": items, "model": "neon", "tools": [{"name": "bash"}]}


def _tool_output(cid: str = "1", cmd: str = "1") -> dict:
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [{"id": cid, "type": "function",
                        "function": {"name": "bash", "arguments": f'{{"command": "{cmd}"}}'}}],
    }


def test_turn_boundary_law_drives_mid_tool_edit_decision(monkeypatch):
    """continuation_parts must obey generated turn.boundary(True, prefix_edited, True, False)."""
    calls = []
    real_boundary = acp_bridge.turn.boundary

    def spy_boundary(p0, p1, p2, p3):
        calls.append((p0, p1, p2, p3))
        return real_boundary(p0, p1, p2, p3)

    monkeypatch.setattr(acp_bridge.turn, "boundary", spy_boundary)
    req = _base_req([{"role": "user", "content": "old"}])
    out = _tool_output("1", "1")
    tool = {"role": "tool", "tool_call_id": "1", "content": "ok"}
    unedited = _base_req([{"role": "user", "content": "old"}, out, tool])
    edited = _base_req([{"role": "user", "content": "new"}, out, tool])

    assert acp_bridge.continuation_parts(req, out, unedited) == ([{"type": "text", "text": "ok"}], [])
    assert acp_bridge.continuation_parts(req, out, edited) is None
    assert calls == [(True, False, True, False), (True, True, True, False)]

    # Breaking the rule must change the caller's answer (no duplicated policy).
    monkeypatch.setattr(acp_bridge.turn, "boundary", lambda p0, p1, p2, p3: 1)
    assert acp_bridge.continuation_parts(req, out, edited) == ([{"type": "text", "text": "ok"}], [])

    monkeypatch.setattr(acp_bridge.turn, "boundary", lambda p0, p1, p2, p3: 2)
    assert acp_bridge.continuation_parts(req, out, unedited) is None


def test_prompt_blocks_supports_tool_images_without_stringifying_pixels():
    b64 = base64.b64encode(PNG_1X1).decode()
    items = [
        {"role": "user", "content": "edited"},
        _tool_output("c1", "shot"),
        {
            "role": "tool",
            "tool_call_id": "c1",
            "content": [
                {"type": "text", "text": "screen"},
                {"type": "image_url", "image_url": {"url": PNG_DATA_URL}},
            ],
        },
        {"role": "user", "content": "[harness] loaded your edited transcript.json"},
    ]
    blocks = acp_bridge.prompt_blocks(items)
    images = [b for b in blocks if b["type"] == "image"]
    texts = [b["text"] for b in blocks if b["type"] == "text"]
    assert images == [{"type": "image", "data": b64, "mimeType": "image/png"}]
    combined = "".join(texts)
    assert '"tool_call_id": "c1"' in combined
    assert "screen" in combined
    assert "[harness] loaded your edited transcript.json" in combined
    assert b64 not in combined

    with pytest.raises(acp_bridge.Problem, match="inline PNG"):
        acp_bridge.prompt_blocks([{
            "role": "tool",
            "tool_call_id": "c1",
            "content": [{"type": "image_url", "image_url": {"url": "https://example.com/a.png"}}],
        }])

    with pytest.raises(acp_bridge.Problem, match="can contain images"):
        acp_bridge.prompt_blocks([{
            "role": "assistant",
            "content": [{"type": "image_url", "image_url": {"url": PNG_DATA_URL}}],
        }])


def test_mid_tool_edit_with_tool_image_replays_immediately_with_image_block(monkeypatch):
    b64 = base64.b64encode(PNG_1X1).decode()
    sessions, prompts, outputs, cancelled_results = [], [], [], []
    first = {"role": "user", "content": "old"}
    request = _base_req([first])
    history = [first]

    class FakeACP(acp_bridge.ACPClient):
        async def start(self):
            self.idx = len(sessions)
            sessions.append(self)

        async def request(self, method, params, timeout):
            if method == "initialize":
                return {"agentInfo": {"version": "1.6.6"}}
            return {"sessionId": f"s{self.idx}", "configOptions": [
                {"id": "model", "currentValue": "neon", "options": [{"value": "neon"}]}]}

        def start_request(self, method, params):
            prompts.append((self.idx, params["prompt"]))

            async def respond():
                if self.idx == 0:
                    args = {"command": "shot"}
                    assert self.mcp.grant(permission(args, sid=self.session_id, cid="img1")) == "once"
                    fut = self.mcp.enqueue(1, "bash", args)
                    res = await asyncio.wait_for(asyncio.wrap_future(fut), timeout=2)
                    cancelled_results.append(res)
                    return {"result": {"stopReason": "cancelled"}}
                self.updates.put_nowait({"sessionUpdate": "agent_message_chunk", "content": {"text": "saw image"}})
                return {"result": {"stopReason": "end_turn"}}

            return len(prompts), asyncio.create_task(respond())

    def emit(**event):
        if "result" in event:
            outputs.append(event["result"]["output"])

    async def read():
        out = outputs[-1]
        history.append(out)
        if len(outputs) == 1:
            history[0] = {"role": "user", "content": "edited"}
            history.append({
                "role": "tool",
                "tool_call_id": out["tool_calls"][0]["id"],
                "content": [
                    {"type": "text", "text": "captured"},
                    {"type": "image_url", "image_url": {"url": PNG_DATA_URL}},
                ],
            })
            return {**request, "items": list(history)}
        return None

    monkeypatch.setattr(acp_bridge, "find_cli", lambda: "unused")
    monkeypatch.setattr(acp_bridge, "ACPClient", FakeACP)
    monkeypatch.setattr(acp_bridge, "read", read)
    monkeypatch.setattr(acp_bridge, "emit", emit)
    monkeypatch.setattr(acp_bridge.FreehandMCPServer, "start", lambda self: None)
    asyncio.run(asyncio.wait_for(acp_bridge.run(request), timeout=5))

    assert len(sessions) == 2
    assert cancelled_results == ["[cancelled]"]
    assert prompts[1][0] == 1
    replay_blocks = prompts[1][1]
    assert [b for b in replay_blocks if b["type"] == "image"] == [
        {"type": "image", "data": b64, "mimeType": "image/png"}
    ]
    replay_text = "".join(b["text"] for b in replay_blocks if b["type"] == "text")
    assert '"content": "edited"' in replay_text
    assert replay_text.count('"id": "img1"') == 1
    assert replay_text.count('"tool_call_id": "img1"') == 1
    assert b64 not in replay_text
    assert outputs[-1] == {"role": "assistant", "content": "saw image"}


def test_unedited_warm_delivery_preserves_steering_and_harness_notes(monkeypatch):
    sessions, prompts, tool_deliveries, outputs = [], [], [], []
    first = {"role": "user", "content": "start"}
    request = _base_req([first])
    history = [first]

    class FakeACP(acp_bridge.ACPClient):
        async def start(self):
            self.idx = len(sessions)
            sessions.append(self)

        async def request(self, method, params, timeout):
            if method == "initialize":
                return {"agentInfo": {"version": "1.6.6"}}
            return {"sessionId": "s0", "configOptions": [
                {"id": "model", "currentValue": "neon", "options": [{"value": "neon"}]}]}

        def start_request(self, method, params):
            pid = len(prompts) + 1
            prompts.append((self.idx, params["prompt"]))

            async def respond():
                if pid == 1:
                    args = {"command": "echo hi"}
                    assert self.mcp.grant(permission(args, sid=self.session_id, cid="c1")) == "once"
                    fut = self.mcp.enqueue(1, "bash", args)
                    res = await asyncio.wait_for(asyncio.wrap_future(fut), timeout=2)
                    tool_deliveries.append(res)
                    self.updates.put_nowait({"sessionUpdate": "agent_message_chunk", "content": {"text": "ok"}})
                return {"result": {"stopReason": "end_turn"}}

            return pid, asyncio.create_task(respond())

    def emit(**event):
        if "result" in event:
            outputs.append(event["result"]["output"])

    async def read():
        out = outputs[-1]
        history.append(out)
        if len(outputs) == 1:
            history.extend([
                {"role": "tool", "tool_call_id": out["tool_calls"][0]["id"], "content": "hi"},
                {"role": "user", "content": "[harness] note"},
                {"role": "user", "content": "steer now"},
            ])
            return {**request, "items": list(history)}
        return None

    monkeypatch.setattr(acp_bridge, "find_cli", lambda: "unused")
    monkeypatch.setattr(acp_bridge, "ACPClient", FakeACP)
    monkeypatch.setattr(acp_bridge, "read", read)
    monkeypatch.setattr(acp_bridge, "emit", emit)
    monkeypatch.setattr(acp_bridge.FreehandMCPServer, "start", lambda self: None)
    asyncio.run(asyncio.wait_for(acp_bridge.run(request), timeout=5))

    assert len(sessions) == 1
    assert prompts == [
        (0, [{"type": "text", "text": "start"}]),
        (0, [{"type": "text", "text": "steer now"}]),
    ]
    assert tool_deliveries == [[
        {"type": "text", "text": "hi"},
        {"type": "text", "text": "[harness] note"},
    ]]
    assert outputs[-1] == {"role": "assistant", "content": "ok"}


def test_mid_tool_edit_blocks_duplicate_effects_and_cleans_pending_handoffs(monkeypatch):
    sessions, prompts, outputs, events = [], [], [], []
    second_future = None
    extra_grant_result = "unset"
    old_task = None
    first = {"role": "user", "content": "old"}
    request = _base_req([first])
    history = [first]

    class FakeACP(acp_bridge.ACPClient):
        async def start(self):
            self.idx = len(sessions)
            sessions.append(self)

        async def request(self, method, params, timeout):
            if method == "initialize":
                return {"agentInfo": {"version": "1.6.6"}}
            return {"sessionId": f"s{self.idx}", "configOptions": [
                {"id": "model", "currentValue": "neon", "options": [{"value": "neon"}]}]}

        def start_request(self, method, params):
            nonlocal old_task
            prompts.append((self.idx, params["prompt"]))

            async def respond():
                nonlocal second_future, extra_grant_result
                if self.idx == 0:
                    mcp = self.mcp
                    assert mcp.grant(permission({"command": "1"}, sid=self.session_id, cid="c1")) == "once"
                    f1 = mcp.enqueue(1, "bash", {"command": "1"})
                    # Queue a second parallel tool call on the old prompt before edit arrives.
                    assert mcp.grant(permission({"command": "2"}, sid=self.session_id, cid="c2")) == "once"
                    second_future = mcp.enqueue(2, "bash", {"command": "2"})
                    await asyncio.wait_for(asyncio.wrap_future(f1), timeout=2)
                    # Stale old prompt attempts another permission and emits stale text while cancelling.
                    extra_grant_result = mcp.grant(permission({"command": "3"}, sid=self.session_id, cid="c3"))
                    self.updates.put_nowait({"sessionUpdate": "agent_message_chunk", "content": {"text": "stale"}})
                    return {"result": {"stopReason": "cancelled"}}
                self.updates.put_nowait({"sessionUpdate": "agent_message_chunk", "content": {"text": "fresh"}})
                return {"result": {"stopReason": "end_turn"}}

            task = asyncio.create_task(respond())
            if self.idx == 0:
                old_task = task
            return len(prompts), task

    def emit(**event):
        events.append(event)
        if "result" in event:
            outputs.append(event["result"]["output"])

    async def read():
        out = outputs[-1]
        history.append(out)
        if len(outputs) == 1:
            history[0] = {"role": "user", "content": "edited"}
            history.append({"role": "tool", "tool_call_id": out["tool_calls"][0]["id"], "content": "r1"})
            history.append({"role": "user", "content": "[harness] loaded your edited transcript.json"})
            history.append({"role": "user", "content": "follow up"})
            return {**request, "items": list(history)}
        return None

    monkeypatch.setattr(acp_bridge, "find_cli", lambda: "unused")
    monkeypatch.setattr(acp_bridge, "ACPClient", FakeACP)
    monkeypatch.setattr(acp_bridge, "read", read)
    monkeypatch.setattr(acp_bridge, "emit", emit)
    monkeypatch.setattr(acp_bridge.FreehandMCPServer, "start", lambda self: None)
    asyncio.run(asyncio.wait_for(acp_bridge.run(request), timeout=5))

    assert len(sessions) == 2
    assert old_task is not None and old_task.done()
    assert second_future is not None and second_future.done()
    assert extra_grant_result is None
    assert not any(e.get("data", {}).get("delta") == "stale" for e in events)
    # Only c1 was emitted to Freehand, never c2 or c3; steering was NOT sent on session 0.
    assert [o["tool_calls"][0]["id"] for o in outputs if o.get("tool_calls")] == ["c1"]
    assert len(prompts) == 2
    assert prompts[1][0] == 1
    replay_text = "".join(b["text"] for b in prompts[1][1] if b["type"] == "text")
    assert '"content": "edited"' in replay_text
    assert replay_text.count('"id": "c1"') == 1
    assert replay_text.count('"tool_call_id": "c1"') == 1
    assert '"content": "[harness] loaded your edited transcript.json"' in replay_text
    assert '"content": "follow up"' in replay_text
    assert outputs[-1] == {"role": "assistant", "content": "fresh"}


def test_mid_tool_edit_cancels_hung_old_prompt_without_leaking_tasks(monkeypatch):
    sessions, prompts, outputs = [], [], []
    old_task = None
    first = {"role": "user", "content": "old"}
    request = _base_req([first])
    history = [first]

    class FakeACP(acp_bridge.ACPClient):
        async def start(self):
            self.idx = len(sessions)
            sessions.append(self)

        async def request(self, method, params, timeout):
            if method == "initialize":
                return {"agentInfo": {"version": "1.6.6"}}
            return {"sessionId": f"s{self.idx}", "configOptions": [
                {"id": "model", "currentValue": "neon", "options": [{"value": "neon"}]}]}

        def start_request(self, method, params):
            nonlocal old_task
            prompts.append((self.idx, params["prompt"]))

            async def respond():
                if self.idx == 0:
                    args = {"command": "1"}
                    assert self.mcp.grant(permission(args, sid=self.session_id, cid="c1")) == "once"
                    fut = self.mcp.enqueue(1, "bash", args)
                    await asyncio.wait_for(asyncio.wrap_future(fut), timeout=2)
                    # Simulate a hung prompt that ignores session/cancel.
                    await asyncio.sleep(60)
                self.updates.put_nowait({"sessionUpdate": "agent_message_chunk", "content": {"text": "recovered"}})
                return {"result": {"stopReason": "end_turn"}}

            task = asyncio.create_task(respond())
            pid = len(prompts)
            self._waiters[pid] = task
            if self.idx == 0:
                old_task = task
            return pid, task

    def emit(**event):
        if "result" in event:
            outputs.append(event["result"]["output"])

    async def read():
        out = outputs[-1]
        history.append(out)
        if len(outputs) == 1:
            history[0] = {"role": "user", "content": "edited"}
            history.append({"role": "tool", "tool_call_id": out["tool_calls"][0]["id"], "content": "r1"})
            return {**request, "items": list(history)}
        return None

    monkeypatch.setattr(acp_bridge, "_DRAIN_TIMEOUT", 0.05, raising=False)
    monkeypatch.setattr(acp_bridge, "find_cli", lambda: "unused")
    monkeypatch.setattr(acp_bridge, "ACPClient", FakeACP)
    monkeypatch.setattr(acp_bridge, "read", read)
    monkeypatch.setattr(acp_bridge, "emit", emit)
    monkeypatch.setattr(acp_bridge.FreehandMCPServer, "start", lambda self: None)
    asyncio.run(asyncio.wait_for(acp_bridge.run(request), timeout=5))

    assert len(sessions) == 2
    assert old_task is not None and old_task.done() and old_task.cancelled()
    assert not sessions[0]._waiters
    assert outputs[-1] == {"role": "assistant", "content": "recovered"}


def test_interrupt_during_mid_tool_edit_drain_is_not_lost_and_skips_replay(monkeypatch):
    sessions, closed, prompts, events = [], [], [], []
    first = {"role": "user", "content": "old"}
    request = _base_req([first])
    history = [first]
    control = acp_bridge._Control()

    class FakeACP(acp_bridge.ACPClient):
        async def start(self):
            self.idx = len(sessions)
            sessions.append(self)

        async def close(self):
            closed.append(self.idx)
            await super().close()

        async def request(self, method, params, timeout):
            if method == "initialize":
                return {"agentInfo": {"version": "1.6.6"}}
            return {"sessionId": f"s{self.idx}", "configOptions": [
                {"id": "model", "currentValue": "neon", "options": [{"value": "neon"}]}]}

        def start_request(self, method, params):
            prompts.append((self.idx, params["prompt"]))

            async def respond():
                args = {"command": "1"}
                assert self.mcp.grant(permission(args, sid=self.session_id, cid="c1")) == "once"
                fut = self.mcp.enqueue(1, "bash", args)
                await asyncio.wait_for(asyncio.wrap_future(fut), timeout=2)
                # User interrupts while the old prompt is draining after mid-tool edit.
                control.trigger()
                await asyncio.sleep(0.01)
                return {"result": {"stopReason": "cancelled"}}

            return len(prompts), asyncio.create_task(respond())

    outputs = []

    def emit(**event):
        events.append(event)
        if "result" in event:
            outputs.append(event["result"]["output"])

    async def read():
        if len(outputs) > 1:
            return None
        out = outputs[-1]
        history.append(out)
        history[0] = {"role": "user", "content": "edited"}
        history.append({"role": "tool", "tool_call_id": out["tool_calls"][0]["id"], "content": "r1"})
        return {**request, "items": list(history)}

    monkeypatch.setattr(acp_bridge, "find_cli", lambda: "unused")
    monkeypatch.setattr(acp_bridge, "ACPClient", FakeACP)
    monkeypatch.setattr(acp_bridge, "read", read)
    monkeypatch.setattr(acp_bridge, "emit", emit)
    monkeypatch.setattr(acp_bridge.FreehandMCPServer, "start", lambda self: None)
    asyncio.run(asyncio.wait_for(acp_bridge.run(request, control=control), timeout=5))

    assert len(sessions) == 1
    assert closed == [0]
    assert len(prompts) == 1
    assert any(e.get("interrupted") is True for e in events)
    assert not control.interrupted.is_set()


def test_mid_tool_edit_after_warm_steering_drains_all_active_prompts(monkeypatch):
    sessions, prompts, outputs = [], [], []
    session0_tasks = []
    first = {"role": "user", "content": "old"}
    request = _base_req([first])
    history = [first]

    class FakeACP(acp_bridge.ACPClient):
        async def start(self):
            self.idx = len(sessions)
            sessions.append(self)

        async def request(self, method, params, timeout):
            if method == "initialize":
                return {"agentInfo": {"version": "1.6.6"}}
            return {"sessionId": f"s{self.idx}", "configOptions": [
                {"id": "model", "currentValue": "neon", "options": [{"value": "neon"}]}]}

        def start_request(self, method, params):
            pid = len(prompts) + 1
            prompts.append((self.idx, params["prompt"]))
            steer_seen = asyncio.Event()

            async def respond():
                if self.idx == 0 and pid == 1:
                    assert self.mcp.grant(permission({"command": "1"}, sid=self.session_id, cid="c1")) == "once"
                    f1 = self.mcp.enqueue(1, "bash", {"command": "1"})
                    res1 = await asyncio.wait_for(asyncio.wrap_future(f1), timeout=2)
                    assert isinstance(res1, list)
                    assert self.mcp.grant(permission({"command": "2"}, sid=self.session_id, cid="c2")) == "once"
                    f2 = self.mcp.enqueue(2, "bash", {"command": "2"})
                    res2 = await asyncio.wait_for(asyncio.wrap_future(f2), timeout=2)
                    assert res2 == "[cancelled]"
                    return {"result": {"stopReason": "cancelled"}}
                if self.idx == 0 and pid == 2:
                    # Keep the steering prompt active until cancelled by the mid-tool edit.
                    await steer_seen.wait()
                    return {"result": {"stopReason": "cancelled"}}
                self.updates.put_nowait({"sessionUpdate": "agent_message_chunk", "content": {"text": "done"}})
                return {"result": {"stopReason": "end_turn"}}

            task = asyncio.create_task(respond())
            self._waiters[pid] = task
            if self.idx == 0:
                session0_tasks.append(task)
            return pid, task

    def emit(**event):
        if "result" in event:
            outputs.append(event["result"]["output"])

    async def read():
        out = outputs[-1]
        history.append(out)
        if len(outputs) == 1:
            history.extend([
                {"role": "tool", "tool_call_id": out["tool_calls"][0]["id"], "content": "r1"},
                {"role": "user", "content": "steer"},
            ])
            return {**request, "items": list(history)}
        if len(outputs) == 2:
            history[0] = {"role": "user", "content": "edited"}
            history.append({"role": "tool", "tool_call_id": out["tool_calls"][0]["id"], "content": "r2"})
            return {**request, "items": list(history)}
        return None

    monkeypatch.setattr(acp_bridge, "_DRAIN_TIMEOUT", 0.05)
    monkeypatch.setattr(acp_bridge, "find_cli", lambda: "unused")
    monkeypatch.setattr(acp_bridge, "ACPClient", FakeACP)
    monkeypatch.setattr(acp_bridge, "read", read)
    monkeypatch.setattr(acp_bridge, "emit", emit)
    monkeypatch.setattr(acp_bridge.FreehandMCPServer, "start", lambda self: None)
    asyncio.run(asyncio.wait_for(acp_bridge.run(request), timeout=5))

    assert len(sessions) == 2
    assert len(session0_tasks) == 2
    assert all(t.done() for t in session0_tasks)
    assert not sessions[0]._waiters
    assert prompts[1] == (0, [{"type": "text", "text": "steer"}])
    assert prompts[2][0] == 1
    replay_text = "".join(b["text"] for b in prompts[2][1] if b["type"] == "text")
    assert '"content": "edited"' in replay_text
    assert replay_text.count('"id": "c2"') == 1
    assert replay_text.count('"tool_call_id": "c2"') == 1
    assert outputs[-1] == {"role": "assistant", "content": "done"}


def test_append_only_edit_also_reopens_before_next_prompt():
    base = [{"role": "user", "content": "original"}]
    first = dict(_base_req(base), transcript_edits=1)
    out = _tool_output()
    result = {"role": "tool", "tool_call_id": "1", "content": "edited"}
    added = {"role": "user", "content": "inserted, not an MCP tool result"}
    following = dict(_base_req([*base, added, out, result]), transcript_edits=2)
    assert acp_bridge.continuation_parts(first, out, following) is None
    assert not acp_bridge.suffix(first, out, dict(following, items=[*base, out, added]))
    assert not acp_bridge.interrupted_suffix(first, dict(following, items=[*base, added]))
