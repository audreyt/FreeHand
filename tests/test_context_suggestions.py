"""The full-context option shares a prefix, never a draft or an agent loop."""
import json
import threading

import pytest

import browser_ui
import test_next_question as existing
import test_web_timeline as timeline
from fake_providers import FakeAnthropic, FakeChat, text
from fakes import FakeResponses, say
from freehand import session, suggestions
from freehand.runtime import providers
from freehand.runtime.agent import Agent
from repl_driver import Driver, wait_until

page = timeline.page


def enable():
    session.save_setting("next_question", True)
    session.save_setting("next_question_context", True)


def check_prefix(srv):
    main, prediction = srv.requests
    for key in ("instructions", "tools", "model", "prompt_cache_key", "reasoning"):
        assert prediction[key] == main[key]
    assert prediction["input"][:len(main["input"])] == main["input"]
    assert prediction["tool_choice"] == "none"
    assert "Predict the person's next message" in str(prediction["input"][-1])
    assert prediction["max_output_tokens"] <= 512


def test_terminal_opt_in_ghost_accept_and_dismiss(tmp_path):
    srv = FakeResponses([[say("Would you like tests?")], [say("Add tests")]])
    session.save_setting("api_base", srv.url)
    drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
    try:
        drv.send("/suggestions\r")
        wait_until(lambda: drv.app.asking == "Next question", timeout=4)
        drv.send("\x1b[B\x1b[B\r")
        wait_until(lambda: suggestions.full_context(session.read_settings()), timeout=4)
        drv.wait_idle()
        assert not srv.requests
        drv.turn("Build it")
        area = drv.app.prompt
        wait_until(lambda: area._suggestion() == "Add tests", timeout=4)
        def drawn():
            screen = area.app.renderer.last_rendered_screen
            return screen and any("Add tests  Tab" in "".join(row[x].char for x in sorted(row))
                                  for row in screen.data_buffer.values())

        wait_until(drawn, timeout=3, what="the rendered ghost and Tab hint")
        assert not area.buffer.text and "Add tests" not in drv.out
        check_prefix(srv)
        drv.send("\r")
        drv.send("\t")
        wait_until(lambda: area.buffer.text == "Add tests", timeout=4)
        assert drv.app.turns_started == 1
        drv.send("\x15")
        wait_until(lambda: area._suggestion() == "Add tests", timeout=4)
        drv.send("\x1b[C")
        wait_until(lambda: area.buffer.text == "Add tests", timeout=4)
        drv.send("\x15\x1b")
        wait_until(lambda: not area.buffer.text and not drv.app.suggestion, timeout=4)
        assert len(srv.requests) == 2 and drv.app.turns_started == 1
        assert "Add tests" not in str(drv.app.agent.items)
    finally:
        drv.quit()
        srv.close()


@pytest.mark.parametrize("enabled", [False, True])
def test_terminal_no_extra_request_for_legacy_choice_or_early_draft(tmp_path, enabled):
    srv = FakeResponses([[say("Done")]])
    session.save_setting("api_base", srv.url)
    session.save_setting("next_question", True)
    if enabled:
        enable()
    drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
    try:
        drv.turn("Build it")
        if enabled:
            drv.send("draft only")
            wait_until(lambda: drv.app.prompt.buffer.text == "draft only")
        threading.Event().wait(0.45)
        assert len(srv.requests) == 1 and not drv.app.suggestion
        if enabled:
            drv.send("\x15")
    finally:
        drv.quit()
        srv.close()


def test_shared_claim_and_edited_context_never_sent_twice(tmp_path):
    enable()
    srv = FakeResponses([[say("Run the regression tests")]])
    parent = Agent(tmp_path / "session")
    parent.cfg.update(api_base=srv.url, auth="none")
    parent.prompt = "original instructions"
    parent.items = [parent.provider.user([{"type": "input_text", "text": "effective context"}])]
    parent.save_transcript()
    before = (parent.h / "transcript.json").read_bytes()
    path = parent.state_dir / "suggestion.json"
    first, second = [suggestions.Suggestions(path, lambda _: None) for _ in range(2)]
    turn = suggestions.turn_id(parent)
    try:
        first.request(turn, parent.cfg, [], parent=parent)
        second.request(turn, parent.cfg, [], parent=parent)
        assert existing.finished(first)["text"] == "Run the regression tests"
        assert second.request(turn, parent.cfg, [], parent=parent)["status"] == "ready"
        assert len(srv.requests) == 1 and "effective context" in str(srv.requests[0])
        assert (parent.h / "transcript.json").read_bytes() == before
    finally:
        first.cancel()
        second.cancel()
        srv.close()


@pytest.mark.parametrize("reply", ["!touch marker", "/quit", "\x1b[2J", "line\rbreak"])
def test_no_command_or_control_as_a_suggestion(reply):
    assert not suggestions.clean(reply)


def test_web_context_consent_is_separate_and_revocable(page):
    page.eval("freehandLanguage('en'); void openSettings('defaults')")
    simple, full = (f"#dialog .{cls}-setting .switch" for cls in ("suggestion", "prediction"))
    confirm = "dialog.stacked .btn.ink"
    page.wait_for(f"!!document.querySelector('{simple}')")
    browser_ui.click(page, simple)
    browser_ui.click(page, confirm)
    page.wait_for(f"!!document.querySelector('{full}')", timeout=4)
    assert not suggestions.full_context(session.read_settings())
    browser_ui.click(page, full)
    page.wait_for("!!document.querySelector('dialog.stacked[open]')")
    assert "tool results" in page.eval("document.querySelector('dialog.stacked').textContent")
    browser_ui.key(page, "Escape")
    assert not suggestions.full_context(session.read_settings())
    browser_ui.click(page, full)
    browser_ui.click(page, confirm)
    page.wait_for(f"document.querySelector('{full}')?.getAttribute('aria-checked') === 'true'")
    assert suggestions.full_context(session.read_settings())
    browser_ui.review_screenshots(page, "suggestion-context")
    browser_ui.click(page, simple)
    page.wait_for(f"document.querySelector('{simple}')?.getAttribute('aria-checked') === 'false'")
    assert not session.read_settings().get("next_question_context")


def test_web_real_turn_inherits_prefix_and_never_sends_the_hint(page, tmp_path):
    enable()
    session.set_trust(tmp_path, True)
    srv = FakeResponses([[say("Do you want tests?")], [say("Add regression tests")]])
    session.save_setting("api_base", srv.url)
    try:
        sid = page.eval("api('/api/sessions', {}).then(made => made.id)")
        page.eval(f"openSession({json.dumps(sid)}).then(() => true)")
        page.eval("api(at('message'), {text:'Fix this'}).then(() => true)")
        page.wait_for("!$('next-question').hidden", timeout=6)
        check_prefix(srv)
        assert page.eval("$('input').value") == ""
        page.eval("$('input').focus()")
        browser_ui.key(page, "Tab")
        assert page.eval("$('input').value") == "Add regression tests" and len(srv.requests) == 2
        assert not page.eval("$('log').textContent.includes('Add regression tests')")
    finally:
        srv.close()


def test_revoking_full_context_during_setup_prevents_the_call(tmp_path, monkeypatch):
    enable()
    started, release = threading.Event(), threading.Event()
    srv = FakeResponses([[say("A stale suggestion")]])
    parent = Agent(tmp_path / "session")
    parent.cfg.update(api_base=srv.url, auth="none")
    manager = suggestions.Suggestions(parent.state_dir / "suggestion.json", lambda _: None)

    def credentials(_):
        started.set()
        release.wait(5)
        return None, "none"

    monkeypatch.setattr(Agent, "credentials", credentials)
    try:
        manager.request("first", parent.cfg, [], parent=parent)
        assert started.wait(3)
        session.save_setting("next_question_context", False)
        release.set()
        assert existing.finished(manager)["status"] == "cancelled"
        assert not srv.requests
    finally:
        release.set()
        manager.cancel()
        srv.close()


def test_an_older_manager_cannot_replace_a_newer_turn(tmp_path, monkeypatch):
    path = tmp_path / "suggestion.json"
    published = []
    first = suggestions.Suggestions(path, published.append)
    second = suggestions.Suggestions(path, published.append)
    started, release = threading.Event(), threading.Event()

    def respond(agent, token, kind):
        if agent.cfg["model"] == "old":
            started.set()
            release.wait(5)
        return {"status": "completed", "output": [say(agent.cfg["model"])]}

    monkeypatch.setattr(Agent, "_send_once", respond)
    try:
        first.request("one", {"auth": "none", "model": "old"}, [])
        assert started.wait(3)
        second.request("two", {"auth": "none", "model": "new"}, [])
        assert existing.finished(second)["text"] == "new"
        release.set()
        wait_until(lambda: first.agent is None, timeout=3)
        first.cancel("one")
        assert first.read() == {"turn": "two", "status": "ready", "text": "new"}
        assert [r["turn"] for r in published] == ["two"]
    finally:
        release.set()
        first.cancel()
        second.cancel()


@pytest.mark.parametrize("provider", ["anthropic", "openai-chat"])
def test_prediction_inherits_model_context_without_tool_execution(tmp_path, monkeypatch, provider):
    enable()
    reply = "Add more tests"
    anthropic = provider == "anthropic"
    srv = FakeAnthropic([[text(reply)]]) if anthropic else FakeChat([{"content": reply}])
    monkeypatch.setattr(Agent, "credentials", lambda self: ("test-key", "api_key"))
    parent = Agent(tmp_path / "session")
    parent.cfg.update(provider=provider, model="claude-opus-5-5" if anthropic else "fake", api_base=srv.url)
    parent.provider = providers.get(provider)
    parent.prompt = "same prefix"
    parent.items = [parent.provider.user([{"type": "input_text", "text": f"prior {n}"}]) for n in range(10)]
    parent.request_ends = [5]
    manager = suggestions.Suggestions(parent.state_dir / "suggestion.json", lambda _: None)
    try:
        manager.request("one", parent.cfg, [], parent=parent)
        assert existing.finished(manager)["text"] == reply
        request, = srv.requests
        assert request["tools"] and request["tool_choice"] == ({"type": "none"} if anthropic else "none")
        assert "same prefix" in str(request) and "prior 0" in str(request)
        if anthropic:
            assert "cache_control" in str(request["messages"][4]) and parent.request_ends == [5]
    finally:
        manager.cancel()
        srv.close()


def test_terminal_typing_cancels_only_the_pending_prediction(tmp_path, monkeypatch):
    enable()
    srv = FakeResponses([[say("What else?")]])
    session.save_setting("api_base", srv.url)
    started, release = threading.Event(), threading.Event()
    original = Agent._send_once

    def delayed(agent, token, kind):
        if agent._summary_request is None:
            return original(agent, token, kind)
        started.set()
        release.wait(5)
        return {"status": "completed", "output": [say("Late answer")]}

    monkeypatch.setattr(Agent, "_send_once", delayed)
    drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
    try:
        drv.turn("Go")
        assert started.wait(4)
        drv.send("keep this draft")
        wait_until(lambda: drv.app.prompt.buffer.text == "keep this draft", timeout=3)
        release.set()
        wait_until(lambda: drv.app.suggestions.agent is None, timeout=3)
        assert drv.app.suggestions.saved["status"] == "cancelled" and not drv.app.agent._cancel.is_set()
        assert drv.app.prompt.buffer.text == "keep this draft" and not drv.app.suggestion
        drv.send("\x15")
    finally:
        release.set()
        drv.quit()
        srv.close()
