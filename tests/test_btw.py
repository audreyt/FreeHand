"""Side questions never enter the main agent loop."""
import json
import threading

import pytest

import browser_ui
import test_next_question as next_question
import test_web_timeline as timeline
from fake_providers import FakeAnthropic, FakeChat, text
from fakes import FakeResponses, call, say
from freehand import btw, session, ui
from freehand.runtime import providers
from freehand.runtime.agent import Agent
from repl_driver import Driver, wait_until

client = next_question.client
page = timeline.page


@pytest.mark.parametrize("provider", ["openai-responses", "openai-chat", "anthropic"])
def test_tool_free_side_answer(tmp_path, monkeypatch, provider):
    monkeypatch.setattr(Agent, "credentials", lambda self: ("test-key", "api_key"))
    reply = "A separate answer.\nWith a second line."
    factory, script = {"openai-responses": (FakeResponses, [[say(reply)]]),
                       "openai-chat": (FakeChat, [{"content": reply}]),
                       "anthropic": (FakeAnthropic, [[text(reply)]])}[provider]
    srv = factory(script)
    try:
        cfg = {"provider": provider, "api_base": srv.url, "request_extra": {"tools": [{"name": "unwanted"}]},
               "model": "claude-opus-5-5" if provider == "anthropic" else "fake"}
        parent = Agent(tmp_path / "parent")
        parent.cfg.update(cfg)
        parent.provider = providers.get(provider)
        parent.prompt = "The original system prompt"
        parent.items = [parent.provider.user([{"type": "input_text", "text": f"Message {i}"}]) for i in range(12)]
        parent.request_ends = [5]
        question = btw.Question(parent, "How?")
        parent.items[0].clear()  # a concurrent edit cannot change the snapshot
        chunks = []
        assert question.answer(chunks.append) == reply
        assert "".join(chunks) == reply and len(srv.requests) == 1
        wire = srv.requests[0]
        assert wire["tools"] and "unwanted" not in json.dumps(wire)
        assert wire["tool_choice"] == ({"type": "none"} if provider == "anthropic" else "none")
        assert all(t in json.dumps(wire) for t in (parent.prompt, "Message 0", "Message 11", "How?"))
        if provider == "anthropic":
            assert "cache_control" in json.dumps(wire["messages"][4])
            assert parent.request_ends == [5]
    finally:
        srv.close()


def test_no_side_tools_or_agent_backends(tmp_path):
    marker = tmp_path / "should-not-run"
    srv = FakeResponses([[call("bash", 1, command=f"touch {marker}")]])
    try:
        parent = Agent(tmp_path / "parent")
        parent.cfg.update(api_base=srv.url, auth="none")
        assert "Could not" in btw.Question(parent, "Run this").answer()
        parent.cfg["provider"] = "copilot"
        assert "does not support" in btw.Question(parent, "Run this").answer()
        assert not marker.exists() and len(srv.requests) == 1
    finally:
        srv.close()


def test_busy_web_session_stays_unchanged(client, tmp_path):
    srv = FakeResponses([[say("Main answer")], [say("Side answer")]])
    try:
        session.save_setting("api_base", srv.url)
        sid, c = next_question.create(client, tmp_path)
        c.send("Main question")
        wait_until(lambda: not c.busy)
        c.agent.journal("reasoning", text="hidden thought")
        files = [c.dir / name for name in ("transcript.json", ".state/meta.json", "log/journal.jsonl")]
        before = [p.read_bytes() for p in files]
        path = f"/api/sessions/{sid}/btw"
        c.busy = True
        try:
            assert client.request(path, {"id": "one", "text": "  "})[0] == 400
            assert client.request(path, {"id": "two", "text": "Why?"}) == (200, {"text": "Side answer"})
            assert c.busy and not c.side
            first, second = srv.requests
            for field in ("model", "tools", "instructions", "prompt_cache_key", "reasoning"):
                assert first[field] == second[field]
            assert second["input"][:len(first["input"])] == first["input"]
            headers = [{k.lower(): v for k, v in h.items()} for h in srv.headers]
            assert headers[0]["session_id"] == headers[1]["session_id"]
            wire = json.dumps(second)
            assert "Main question" in wire and "Main answer" in wire and "hidden thought" not in wire
            assert [p.read_bytes() for p in files] == before
        finally:
            c.busy = False
    finally:
        srv.close()


def test_terminal_btw_during_turn(tmp_path, monkeypatch):
    release = threading.Event()
    drawn = threading.Event()
    original = ui.Md.__init__

    def render(self, answer, *args, **kwargs):
        original(self, answer, *args, **kwargs)
        if answer == "Side answer":
            drawn.set()

    monkeypatch.setattr(ui.Md, "__init__", render)

    def main(body):
        release.wait(15)
        return [say("Main answer")]

    srv = FakeResponses([main, [say("Side answer")], [say("Next answer")]])
    session.save_setting("api_base", srv.url)
    drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
    try:
        drv.send("Main task\r")
        wait_until(lambda: srv.requests)
        drv.send("/btw Why?\r")
        wait_until(lambda: drv.app.asking == "Side question", timeout=8)
        assert drawn.wait(5)
        assert drv.app.busy and drv.app.turns_started == 1
        assert "Why?" not in drv.out and "Why?" not in str(drv.app.prompt.buffer.history.get_strings())
        drv.send("\x1b")
        wait_until(lambda: drv.app.asking is None)
        release.set()
        drv.wait_idle()
        drv.turn("Next task")
        assert len(srv.requests) == 3 and "Why?" in json.dumps(srv.requests[1])
        assert "Side answer" not in json.dumps(srv.requests[2]) and "Why?" not in json.dumps(srv.requests[2])
    finally:
        release.set()
        drv.quit()
        srv.close()


def test_browser_side_dialog_during_turn(page):
    page.eval("view.session = 'example'; setState({id:'example', model:'fake', project:null, busy:true}); "
              "window.sideCalls = []; window.baseApi = api; api = async (path, body) => { "
              "if (!path.startsWith('/api/sessions/example/')) return baseApi(path, body); "
              "sideCalls.push({path,body}); "
              "return {text:'Side answer <b>literal</b>'}; }; $('input').focus()")
    page.call("Input.insertText", {"text": "/btw Why?"})
    browser_ui.key(page, "Enter")
    page.wait_for("$('dialog').open && $('dialog').textContent.includes('Side answer <b>literal</b>')")
    assert page.eval("sideCalls.length === 1 && sideCalls[0].path === '/api/sessions/example/btw' "
                     "&& sideCalls[0].body.text === 'Why?' && !$('input').value")
    browser_ui.key(page, "Escape")
    page.wait_for("!$('dialog').open")
    assert page.eval("view.state.busy && sideCalls.length === 1 && !$('log').textContent.includes('Side answer') "
                     "&& !sentElsewhere().includes('/btw Why?')")
    page.eval("api = (path, body) => { if (!path.startsWith('/api/sessions/example/')) return baseApi(path, body); "
              "sideCalls.push({path,body}); return new Promise(() => {}); }; "
              "setInput('/btw Waiting'); grow(); void send()")
    page.wait_for("$('dialog').open && sideCalls.length === 2")
    browser_ui.key(page, "Escape")
    page.wait_for("!$('dialog').open && sideCalls.length === 3")
    assert page.eval("view.state.busy && sideCalls[2].body.cancel && sideCalls[2].body.id === sideCalls[1].body.id")


def test_cancel_only_the_matching_side_request(client, tmp_path, monkeypatch):
    sid, c = next_question.create(client, tmp_path)
    path = f"/api/sessions/{sid}/btw"
    started = threading.Event()

    def respond(agent, token, kind):
        started.set()
        agent._cancel.wait(5)
        agent._check_cancel()
        raise AssertionError("missing cancellation")

    monkeypatch.setattr(Agent, "_send_once", respond)
    worker = threading.Thread(target=client.request, args=(path, {"id": "one", "text": "Why?"}))
    worker.start()
    try:
        assert started.wait(5)
        assert client.request(path, {"id": "two", "text": "Another?"})[0] == 409
        assert client.request(path, {"id": "two", "cancel": True})[0] == 200
        assert c.side and not c.side[1].stopped.is_set()
        assert client.request(path, {"id": "one", "cancel": True})[0] == 200
        worker.join(2)
        assert not worker.is_alive() and not c.side and not c.agent._cancel.is_set()
    finally:
        c.cancel_side()
        worker.join(5)


def test_browser_btw_real_session_preserves_original_text(page, tmp_path):
    session.set_trust(tmp_path, True)
    srv = FakeResponses([[say("A lock protects the queue.")], [say("Continue")]])
    session.save_setting("api_base", srv.url)
    try:
        sid = page.eval("api('/api/sessions', {}).then(made => made.id)")
        page.eval(f"openSession({json.dumps(sid)}).then(() => true)")
        page.eval("api(at('message'), {text:'Explain the lock'}).then(() => true)")
        page.wait_for("!view.state.busy && $('log').textContent.includes('protects the queue')")
        page.eval("freehandLanguage('en'); $('input').focus()")
        page.call("Input.insertText", {"text": "/btw"})
        page.wait_for("!$('popup').hidden")
        browser_ui.key(page, "Tab")
        page.wait_for("$('input').value === '/btw '")
        page.call("Input.insertText", {"text": "Next"})
        browser_ui.key(page, "Enter")
        page.wait_for("$('dialog').open && $('dialog').textContent.includes('Continue')")
        page.eval("freehandLanguage('zh-TW')")
        page.wait_for("document.documentElement.lang === 'zh-TW' && $('dialog').querySelector('button').textContent "
                      "!== 'Close'")
        assert page.eval("$('dialog').querySelector('p').textContent") == "Next"
        assert page.eval("$('dialog').querySelector('.side-answer').textContent") == "Continue"
        browser_ui.review_screenshots(page, "btw")
        assert len(srv.requests) == 2 and "A lock protects the queue." in json.dumps(srv.requests[1])
        browser_ui.key(page, "Escape")
        page.wait_for("!$('dialog').open")
    finally:
        srv.close()


def test_pending_tool_is_paired_only_in_snapshot(tmp_path):
    srv = FakeResponses([[say("It's still running.")]])
    try:
        agent = Agent(tmp_path / "parent")
        agent.cfg.update(api_base=srv.url, auth="none", prompt_cache_key=False)
        agent.items = [call("bash", 1, command="echo hello"), agent.provider.tool_result("call_bash_1", "prior result"),
                       call("bash", 2, command="unfinished")]
        before = json.dumps(agent.items)
        assert btw.Question(agent, "Done?").answer() == "It's still running."
        wire = srv.requests[0]
        assert "prompt_cache_key" not in wire and "session_id" not in {k.lower() for k in srv.headers[0]}
        assert "prior result" in json.dumps(wire["input"])
        assert len(wire["input"]) == 5
        assert "still pending" in wire["input"][-2]["output"]
        assert json.dumps(agent.items) == before
    finally:
        srv.close()


def test_browser_renders_stream_before_completion(page, tmp_path, monkeypatch):
    release = threading.Event()

    def respond(agent, token, kind):
        agent._on_stream("response.reasoning_summary_text.delta", {"delta": "hidden"})
        agent._on_stream("response.output_text.delta", {"delta": "**片段**"})
        release.wait(8)
        return {"status": "completed", "output": [say("**片段** and `done`")]}

    monkeypatch.setattr(Agent, "_send_once", respond)
    session.set_trust(tmp_path, True)
    try:
        sid = page.eval("api('/api/sessions', {}).then(made => made.id)")
        page.eval(f"openSession({json.dumps(sid)}).then(() => true)")
        page.eval("setInput('/btw Preview'); grow(); void send()")
        page.wait_for("document.querySelector('.side-answer strong')?.textContent === '片段'", timeout=5)
        assert not page.eval("$('dialog').textContent.includes('hidden') || $('log').textContent.includes('片段')")
        release.set()
        page.wait_for("document.querySelector('.side-answer code')?.textContent === 'done'")
        browser_ui.key(page, "Escape")
    finally:
        release.set()
