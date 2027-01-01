"""One disposable continuation. Only the provider's prompt cache is shared with the main turn."""
from __future__ import annotations

import copy
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable

from freehand.runtime import imagefiles, providers
from freehand.runtime.agent import Agent
from freehand.runtime.compaction import SummaryRequest

TIMEOUT = 120
PROMPT = ("This is a separate, read-only side question. Answer briefly in the question's language, using the "
          "conversation above. Do not continue the task. Tools are unavailable.\n\n")


# Keep the tool schemas in the prefix, but disable selection on the wire. Even if a service ignores that
# instruction, the only operation below is _send_once: no agent loop, tool dispatcher, hooks or main-session writes.
class _Responses(providers.Responses):
    def body(self, agent: Any, plan: bool) -> dict[str, Any]:
        return {**super().body(agent, plan), "tool_choice": "none"}


class _Anthropic(providers.Anthropic):
    def params(self, agent: Any) -> dict[str, Any]:
        return {**super().params(agent), "tool_choice": {"type": "none"}}


PROVIDERS = {providers.RESPONSES: _Responses, providers.CHAT: providers.Chat, providers.ANTHROPIC: _Anthropic}


class Question:
    def __init__(self, parent: Agent, text: str):
        self.cfg = dict(parent.cfg)
        self.text, self.prompt, self.h = text, parent.prompt, parent.h
        self.session_id = parent.meta["session_id"]
        self.tools = parent.tools
        self.request_ends = list(parent.request_ends)
        # Keep the effective context, including compactions and edits, not a reconstruction from the journal.
        self.items = copy.deepcopy(parent.items[:])
        self.stopped = threading.Event()
        self.agent: Agent | None = None

    def cancel(self) -> None:
        self.stopped.set()
        agent = self.agent
        if agent:
            agent.cancel()

    def prepare(self, agent: Agent, instruction: str) -> None:
        """Copy the effective prefix onto a disposable transport, never onto the live agent."""
        provider = self.cfg.get("provider") or providers.RESPONSES
        agent.cfg.update(self.cfg)
        agent.cfg.update(workdir=str(agent.h.parent), stream=True, stream_idle_timeout_ms=TIMEOUT * 1000,
                         request_extra={"tool_choice": "none"})
        if agent.cfg.get("reasoning_effort") == "persistent":  # no autonomous clock on a side question
            agent.cfg["reasoning_effort"] = "low"
        agent.provider = PROVIDERS[provider]()
        agent.meta["session_id"] = self.session_id
        request = agent._summary_request = SummaryRequest(agent)
        request.prompt, request.tools, request.request_ends = self.prompt, self.tools, self.request_ends
        request.items = imagefiles.outgoing(self, provider)
        agent.provider.pair_calls(request.items, "[still pending in the main conversation]")
        request.items.append(agent.provider.user([{"type": "input_text", "text": instruction + self.text}]))

    def answer(self, delta: Callable[[str], None] | None = None) -> str:
        provider = self.cfg.get("provider") or providers.RESPONSES
        if provider not in PROVIDERS:
            return "This connection does not support tool-free side questions."

        def stream(kind: str, data: dict[str, Any]) -> None:
            if delta and kind == "response.output_text.delta" and not self.stopped.is_set():
                delta(data.get("delta") or "")

        timer = threading.Timer(TIMEOUT, self.cancel)
        timer.daemon = True
        timer.start()
        try:
            with tempfile.TemporaryDirectory(prefix="freehand-btw-") as td:
                agent = self.agent = Agent(Path(td) / "request")  # its sibling trace is temporary too
                agent.log_to_stderr = False
                self.prepare(agent, PROMPT)
                agent.stream_listener = stream
                if not self.stopped.is_set():
                    token, kind = agent.credentials()
                    agent._check_cancel()
                    response = agent._send_once(token, kind)
                    _, calls, reply = agent.provider.digest(response, False)
                    if not calls and response.get("status") == "completed" and reply.strip():
                        return reply.strip()
        except Exception:  # noqa: BLE001 -- never display provider response bodies or connection details
            pass
        finally:
            timer.cancel()
            self.agent = None
        return "Side question stopped or timed out." if self.stopped.is_set() else "Could not get a side answer."
