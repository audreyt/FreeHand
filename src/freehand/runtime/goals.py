# not Bend: port of the upstream Python session runtime and its offline integration tests.
"""An opt-in, persistent objective. Only the person starts or resumes work; the worker audits its own result."""
from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from pathlib import Path
from typing import Any

try:
    from . import goal_policy, goal_tree, workers
except ImportError:  # standalone runtime
    import goal_policy, goal_tree, workers  # noqa: E402

HELP = ("/goal <objective> starts work. /goal shows tasks, time and tokens. /goal edit revises the objective. "
        "Use /goal --derive <request> or Create a goal: <request> for agent-defined checks. "
        "/goal pause or Esc stops; /goal resume continues; /goal clear forgets the goal. "
        "No default step limit. Use /goal --steps 300 --tokens 50000 <objective> or /goal resume --steps unlimited. "
        "Tokens are cumulative; steps are per run. Existing cost and usage limits apply.")
USAGE = ("Use /goal [--derive] [--tokens N] [--steps N] <objective> or /goal resume [--tokens N] [--steps N]. "
         "N: positive integer or unlimited.")
RESUMABLE = {"pending_review", "active", "checking", "paused", "blocked", "budget_limited", "usage_limited"}
CREATE = {
    "type": "function", "name": "create_goal",
    "description": ("Define the verifiable objective once, after investigating the user's explicit request. "
                    "Call alone. Keep all original constraints. This adds acceptance criteria; it cannot change "
                    "permissions, budgets or scope. Proceed to implement and verify the result."),
    "parameters": {"type": "object", "properties": {
        "objective": {"type": "string", "description": "Concrete objective and checks for every requested outcome."}},
        "required": ["objective"], "additionalProperties": False},
}
TOOLS = [
    {"type": "function", "name": "get_goal",
     "description": "Read goal, next leaf, checks, receipt IDs, lead budget and separate worker usage.",
     "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False}},
    {"type": "function", "name": "update_goal",
     "description": ("For multi-part work, call alone with status tasks and a batch of check definitions or "
                     "leaf updates. Put receipt IDs on done leaves, not at the top level. Omit unused fields. "
                     "This cannot change the objective or permissions. Use complete only with evidence "
                     "for all requirements. For a simple goal with multiple Bash results select the relevant "
                     "receipt IDs in receipts. Use blocked only after the same impasse on three goal turns, "
                     "or paused only at the user's request. Call alone after tools finish. Never change budgets."),
     "parameters": {"type": "object", "properties": {
         "status": {"type": "string", "enum": ["complete", "blocked", "paused", "tasks"]},
         "tasks": goal_tree.TASKS, "receipts": goal_tree.RECEIPTS,
         "reason": {"type": "string", "description": "Brief verification evidence or the specific blocker."}},
         "required": ["status"], "additionalProperties": False}},
]
TOOL_NAMES = tuple(tool["name"] for tool in (*TOOLS, CREATE))


class Reply(str):
    """A structured goal reply, distinct from plain-text rejections until the observer gets the result."""
    reviewed_plan: dict | None = None  # Local display only; the serialized tool result stays {status, reason}.


def _reply(data: dict) -> Reply:
    return Reply(json.dumps(data, ensure_ascii=False))


def result_ok(name: str, result: str) -> bool:
    return goal_policy.display_ok(name in TOOL_NAMES, isinstance(result, Reply))


def argument(text: str) -> str | None:
    """Only parse a directly typed command, before any user command or context expansion."""
    if text.lower().startswith("create a goal:") and text[len("create a goal:"):].strip():
        # Keep the prefix so text in a natural-language request cannot be parsed as budget options.
        return "--derive " + text
    if text.startswith("/goal") and (len(text) == 5 or text[5].isspace()):
        return text[5:].strip()
    return None


def prepare(arg: str, saved: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Validate before sending and again under the session lock. Never split or unquote the objective itself."""
    resume = arg == "resume" or bool(re.match(r"resume\s+--", arg))
    rest = arg[6:].lstrip() if resume else arg
    options: dict[str, int | None] = {}
    derive = False
    while rest.startswith("--"):
        if rest.split(None, 1)[0] == "--derive":
            if derive or resume:
                raise ValueError(USAGE)
            derive = True
            rest = rest[len("--derive"):].lstrip()
            continue
        match = re.match(r"--(tokens|steps)(?:=|\s+)(unlimited|[1-9][0-9]{0,14})(?:\s+|$)", rest)
        if not match:
            raise ValueError(USAGE)
        key = "token_budget" if match[1] == "tokens" else "step_budget"
        if key in options:
            raise ValueError(USAGE)
        options[key] = None if match[2] == "unlimited" else int(match[2])
        rest = rest[match.end():]
    if (resume and rest) or (derive and rest == "resume"):
        raise ValueError(USAGE)
    if resume or rest == "resume":
        if not goal_policy.resume_ok(resume or rest == "resume", saved.get("status") in RESUMABLE):
            raise ValueError("No unfinished goal to resume. Use /goal <objective>.")
        if "timeline" in saved:
            try:
                goal_tree.Tree(saved["timeline"])
            except (ValueError, TypeError, OverflowError) as exc:
                raise ValueError("Invalid goal task history. Inspect it before resuming.") from exc
        state = dict(saved)
        resume = True
    else:
        if not rest or rest in ("help", "pause", "clear", "edit", "status"):
            raise ValueError(USAGE)
        if saved.get("status") in RESUMABLE:
            raise ValueError("There is an unfinished goal. Use /goal resume, /goal edit, or /goal clear first.")
        state = {"objective": rest, "steps": 0, "step_budget": goal_policy.default_steps() or None}
        if derive:
            state["deriving"] = True
    state.update(options)
    budget = state.get("token_budget")
    if budget and budget <= state.get("tokens_used", 0):
        raise ValueError(f"Already used {state['tokens_used']:,} tokens. Set a higher total with "
                         "/goal resume --tokens N or use /goal resume --tokens unlimited.")
    return state, resume


def recovery_scope(state: dict[str, Any]) -> str | None:
    return state.get("worker_scope")


def read(path: Path, usage: dict[str, Any]) -> dict[str, Any]:
    """Read a valid saved goal, including newer journaled totals only for the same run scope."""
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}
    if (not isinstance(state, dict) or not isinstance(state.get("objective"), str)
            or not isinstance(state.get("criteria", ""), str) or type(state.get("deriving", False)) is not bool
            or (state.get("deriving") and "criteria" in state)
            or not isinstance(state.get("status"), str) or type(state.get("steps")) is not int
            or not isinstance(state.get("worker_scope"), str) or not re.fullmatch("[0-9a-f]{32}", state["worker_scope"])
            or any(type(state.get(k, 0)) is not int or state.get(k, 0) < 0
                   for k in ("tokens_used", "time_used_seconds", "run_steps"))
            or any(state.get(k) is not None and (type(state[k]) is not int or state[k] < 1)
                   for k in ("step_budget", "token_budget"))):
        return {}
    scope = recovery_scope(usage)
    if (scope and scope == recovery_scope(state)
            and usage["steps"] >= state["steps"] and usage["tokens_used"] >= state.get("tokens_used", 0)):
        state.update(usage)
    return state


def usage(state: dict[str, Any]) -> str:
    tokens, budget = state.get("tokens_used", 0), state.get("token_budget")
    spent = f"{tokens:,}/{budget:,}" if budget else f"{tokens:,}"
    minutes, seconds = divmod(state.get("time_used_seconds", 0), 60)
    return f"{spent} tokens · {minutes}m {seconds:02d}s"


def objective(state: dict[str, Any]) -> str:
    # A model refinement is additive, never a replacement for what the person authorized.
    if state.get("deriving"):
        return state["objective"] + "\nAwaiting agent-defined acceptance criteria."
    checks = state.get("criteria")
    return state["objective"] + (f"\nAdditional acceptance criteria: {checks}" if checks else "")


def describe(state: dict[str, Any]) -> str:
    if not state:
        return "No goal set. " + HELP
    steps = f"{state['steps']} step" + ("" if state["steps"] == 1 else "s")
    if state.get("step_budget"):
        steps += f" ({state.get('run_steps', 0)}/{state['step_budget']} this run)"
    status = state["status"].replace("_", " ")
    plan = ""
    if "timeline" in state:
        try:
            plan = "\n" + goal_tree.Tree(state["timeline"]).describe(state["status"] == "complete")
        except (ValueError, TypeError, OverflowError):
            plan = "\nInvalid goal task history."
    return (f"Goal {status} · {usage(state)} · {steps}\n{objective(state)}"
            + (f"\n{state['reason']}" if state.get("reason") else "") + plan)


class Run:
    """A single user-authorized run. Counters persist; idle time and unrelated turns never count."""

    def __init__(self, agent: Any, arg: str) -> None:
        self.agent = agent
        self.state, self.resumed = prepare(arg, agent.read_goal())
        if not self.resumed:
            self.state["worker_scope"] = uuid.uuid4().hex
        self.scope = self.state["worker_scope"]
        self.state.pop("review_turn", None)
        self.state.pop("review_hint", None)
        self.evidence_scope = self.state.setdefault("evidence_scope", self.scope)
        self.tree = goal_tree.Tree(self.state.get("timeline", []))
        self.reviewed = self.superseded = False
        self.state.update(status="active", reason="")
        self.start = agent.meta["turn"]
        self.started = time.monotonic()
        self.prior_steps = self.state["steps"]
        self.prior_time = self.state.get("time_used_seconds", 0)
        self.prior_tokens = self.state.get("tokens_used", 0)
        self.initial_tokens = workers.tokens(agent.meta)
        self.goal_turn = 1
        self.pending = False
        self.wait_required = False
        self.outcome: tuple[str, str] | None = None
        self.repeated = 0
        self.last = b""

    def tokens_used(self) -> int:
        return goal_policy.usage(self.prior_tokens, max(0, workers.tokens(self.agent.meta) - self.initial_tokens))

    def snapshot(self) -> dict[str, Any]:
        steps = self.agent.meta["turn"] - self.start
        elapsed = self.prior_time + int(time.monotonic() - self.started)
        return dict(self.state, steps=self.prior_steps + steps, run_steps=steps, tokens_used=self.tokens_used(),
                    time_used_seconds=elapsed)

    def meter(self) -> str:
        current = self.snapshot()
        steps, tokens = current.get("step_budget"), current.get("token_budget")
        calls = f"{current['run_steps']:,}" + (f"/{steps:,}" if steps else "")
        used = f"{current['tokens_used']:,}" + (f"/{tokens:,}" if tokens else "")
        plan = " " + self.tree.summary() if self.tree.events else ""
        return (f"[harness] Goal: {calls} steps this run; {used} lead tokens used. "
                f"get_goal refreshes the objective.{plan}")

    def token_limit(self) -> tuple[str, str] | None:
        token_limit = self.state.get("token_budget")
        if token_limit and self.tokens_used() >= token_limit:
            return "stopped_goal_budget", "Token budget reached"
        return None

    def limit(self) -> tuple[str, str] | None:
        if stop := self.token_limit():
            return stop
        steps = self.state.get("step_budget")
        if steps and self.agent.meta["turn"] - self.start >= steps:
            return "stopped_goal_limit", f"Step budget reached ({steps})"
        return None

    def record(self, status: str, reason: str, note: str, *, receipt: bool = False, task_update: bool = False) -> None:
        self.state.update(status=status, reason=reason)
        self.agent.save_goal(self.snapshot())
        self.agent.journal("goal", status=status, note=note)
        # Stopped turns already have a terminal/web receipt. The journal still needs the note for replay.
        if not receipt:
            self.agent.observe("goal", status=status, note=note, task_update=task_update)

    def begin(self, submission: dict[str, Any]) -> None:
        self.submission = submission  # Run-local boundary, not part of the saved goal or tool output.
        note = "Goal resumed" if self.resumed else "Goal started"
        if self.state.get("token_budget"):
            note += f" · {self.state['token_budget']:,} token budget"
        if self.state.get("step_budget"):
            note += f" · {self.state['step_budget']} steps this run"
        self.record("active", "", note)

    def finish(self, status: str, summary: str) -> tuple[str, str]:
        if self.outcome:
            result, reason = self.outcome
            if result == "pending_review":
                self.record(result, reason, "Goal pending review · " + reason, receipt=True)
                return "stopped_goal_review", "Goal pending review · " + reason
            if result == "complete":
                note = "Goal complete · " + usage(self.snapshot())
                if reason and (not summary or status != "replied"):
                    note += f" · {reason}"
                self.record(result, reason, note)
                return status, summary or reason
            status, summary = "stopped_goal_" + result, reason or summary
        result = {"stopped_goal_budget": "budget_limited", "stopped_usage_limit": "usage_limited",
                  "stopped_goal_blocked": "blocked", "stopped_refusal": "blocked"}.get(status, "paused")
        if result == "budget_limited":
            note = f"Goal token budget reached · {usage(self.snapshot())} · /goal resume --tokens <higher total>"
        else:
            note = "Goal " + result.replace("_", " ") + (f": {summary}" if summary else "")
            if status not in ("stopped_refusal", "error", "context_full"):
                note += " · /goal resume to continue"
        self.record(result, summary, note, receipt=True)
        return status, note

    def instruction(self) -> str:
        state = self.snapshot()
        budget = state.get("token_budget")
        left = f" {max(0, budget - state['tokens_used']):,} goal tokens remaining." if budget else ""
        if state.get("deriving"):
            left += (" The user authorizes create_goal. Investigate first, then call it alone with a concrete, "
                     "verifiable objective before implementation. Preserve all scope, constraints and budgets.")
        if self.tree.events:
            left += " " + self.tree.summary() + " Use get_goal for the full tree and available receipt IDs."
        return (f"Active goal (goal turn {self.goal_turn}).{left} While get_goal and update_goal are available, "
                "work toward the full user objective below. For distinct deliverables use update_goal(status=tasks) "
                "to define checkable leaves. Simple goals need no plan. Bash defaults to the next leaf; use task_id "
                "for parallel work and pass that ID to workers. Mark leaves done with Bash receipt IDs. "
                "The last done leaf triggers the final audit. A reply alone leaves the goal active. Inspect current "
                "evidence against every requirement; call update_goal with status complete only when all are verified. "
                "Otherwise do useful work. If only managed jobs remain, reply without tools to wait for results. "
                "Don't poll or restart a live job. A plan alone is not progress. Recheck blockers "
                "and try safe alternatives, respecting refusals and permissions. Mark blocked only for the same real "
                "impasse on three consecutive goal turns in this run. Use paused only if the user requests it. "
                "After a successful update give a concise final answer.\nUser objective: " + objective(state))

    def tool_block(self, name: str | None) -> str | None:
        # Check each call: a cache refresh during the preceding command can consume the remaining budget.
        if self.outcome:
            return "The goal has ended. No further commands were run."
        if name != "update_goal" and self.token_limit():
            return "Token budget reached. No further commands were run."
        return None

    def tool(self, name: str, args: dict[str, Any], *, alone: bool) -> str:
        state = self.snapshot()
        state.pop("persistent_deadline", None)
        if name == "get_goal":
            state.pop("timeline", None)
            state["plan"] = self.tree.view(self.agent.review_evidence(self.evidence_scope))
            state["worker_usage"] = workers.usage(self.agent.h, self.agent.meta, state)
            if state.get("token_budget"):
                state["remaining_tokens"] = max(0, state["token_budget"] - state["tokens_used"])
            state.pop("evidence_scope", None)
            state.pop("worker_scope", None)
            return _reply(state)
        if name == "create_goal":
            if not state.get("deriving"):
                return "No authorization to create or replace a goal. Continue with the existing objective."
            if not alone:
                return "Call create_goal alone after inspecting the other results."
            checks = args.get("objective")
            if (set(args) != {"objective"} or not isinstance(checks, str) or not checks.strip()
                    or len(checks) > 8000):
                return "Provide only a nonempty objective of at most 8000 characters. Budgets cannot be changed."
            self.state.pop("deriving")
            self.state["criteria"] = checks.strip()
            # Investigation before the criteria existed is not verification of them.
            self.evidence_scope = self.state["evidence_scope"] = uuid.uuid4().hex
            self.reset_audit()
            self.record("active", "", "Goal criteria added · /goal to inspect")
            current = self.snapshot()
            current.pop("evidence_scope", None)
            current.pop("worker_scope", None)
            current.pop("persistent_deadline", None)
            return _reply(current)
        if not alone:
            return "Call update_goal alone after inspecting the other results. The goal is still active."
        status = args.get("status")
        if status == "tasks":
            return self.update_tasks(args)
        if status not in ("complete", "blocked", "paused") or set(args) - {"status", "reason", "tasks", "receipts"}:
            return "Use tasks, complete, blocked or a user-requested pause. Do not change budgets or the goal."
        ids = args.get("receipts", [])
        if not goal_policy.end_fields(args.get("tasks", []) == [], status == "complete" and not self.tree.events,
                                      ids == []):
            return "Use status=tasks for task rows. Only an implicit root can take top-level completion receipts."
        if not goal_tree.valid_ids(ids):
            return "Use an array of distinct receipt IDs."
        reason = args.get("reason", "")
        if not isinstance(reason, str):
            return "Use a short text reason."
        if status == "complete" and state.get("deriving"):
            return "First call create_goal with the verifiable objective, then complete and verify the work."
        action = self.tree.route(bool(self.agent.background_jobs()))
        if status == "complete":
            if not goal_policy.may_review(bool(self.tree.events), action):
                return "Inspect outstanding results and finish all checks first. " + self.tree.summary()
            if not goal_policy.can_complete(bool(reason.strip()), action != goal_tree.WAIT, not state.get("deriving")):
                return "Provide verification evidence for the original request and the additional criteria."
        if self.token_limit() and status != "complete":
            return "Token budget reached. Do not start more work."
        if status == "blocked" and not goal_policy.stop_blocked(bool(self.tree.events), action, self.goal_turn):
            self.pending = True
            return "The goal is still active. Recheck the blocker next turn without repeating unsafe actions."
        if status == "complete":
            return self.review_completion(reason, ids or None)
        self.outcome = status, " ".join(reason.split())[:1000]
        # A lost connection during the optional final report must not undo an accepted update.
        self.state.update(status=status, reason=self.outcome[1])
        self.agent.save_goal(self.snapshot())
        state.pop("worker_scope", None)
        state.pop("evidence_scope", None)
        state.pop("timeline", None)
        return _reply({**state, "status": status, "reason": self.outcome[1],
                       "next": "Report the result to the user. No further work or tool calls."})

    def update_tasks(self, args: dict[str, Any]) -> str:
        known = "tasks" in args and set(args) <= {"status", "tasks", "reason", "receipts"}
        valid = goal_policy.batch_fields(known, isinstance(args.get("reason", ""), str), args.get("receipts", []) == [])
        spent = bool(self.token_limit())
        if not goal_policy.may_update(not self.state.get("deriving"), spent, valid):
            if self.state.get("deriving"):
                return "First call create_goal with the verifiable objective."
            if spent:
                return "Token budget reached. Do not start more work."
            if not known:
                return "Task batch rejected: supply tasks and no unknown fields. Budgets cannot be changed."
            return "Task batch rejected: reason must be text. Put receipts on done leaves only."
        try:
            observations = self.agent.review_evidence(self.evidence_scope)
            tree = self.tree.updated(args["tasks"], observations)
        except (TypeError, ValueError, OverflowError) as exc:
            return "Task batch rejected: " + str(exc)
        # Background jobs remain pending even between process exit and delivery to the model.
        action = tree.route(bool(self.agent._background))
        if action == goal_tree.WAIT and tree.next is None:
            self.wait_required = True
            return "Inspect outstanding background results before submitting the last check again."
        # Publish one complete projection; the transcript and generic journal are not restart authority.
        self.tree = tree
        self.state["timeline"] = tree.events
        self.record("active", "", tree.summary(), task_update=True)
        if goal_policy.may_review(True, action):
            return self.review_completion("All task checks submitted. Verify against the full original objective.")
        return _reply(tree.view(observations))

    def review_completion(self, claim: str, ids: list | None = None) -> str:
        a = self.agent
        packet = {"objective": self.state["objective"], "criteria": self.state.get("criteria", ""),
                  "claim": claim[:1000], "observations": {},
                  "want_suggestion": a.cfg.get("next_question") is True}
        original = (self.scope, self.evidence_scope, packet["objective"], packet["criteria"], self.tree.events)
        budget = not (self.limit() or a._budget_stop())
        result = {}
        if budget:
            try:
                from freehand.suggestions import review_goal, review_observations
                observations = review_observations(a, self.evidence_scope)
                if goal_policy.needs_ids(bool(self.tree.events), ids is not None, len(observations)):
                    return "Select receipt IDs in receipts for the objective. get_goal lists the available IDs."
                packet["observations"], checks = self.tree.audit(observations, ids)
                if checks:
                    packet["checks"] = checks
            except (ImportError, OSError, ValueError):
                packet["observations"] = {}
        self.reviewed = True
        self.record("checking", "Review requested.", "Checking goal evidence")
        if packet["observations"]:
            try:
                a._check_cancel()
                result = review_goal(a, packet)
            except Exception:  # A missing transport, timeout or malformed verdict never approves the lead's claim.
                result = {}
        with a._cancel_lock:
            a._check_cancel()
            saved = a.read_goal()
            current = (saved.get("worker_scope"), saved.get("evidence_scope"), saved.get("objective"),
                       saved.get("criteria", ""), saved.get("timeline", []))
            fresh = current == original and saved.get("status") == "checking"
            if not fresh:
                self.superseded = True
                raise ValueError("Goal changed during review.")
            cited = set(result.get("receipts", []))
            missing = self.tree.uncovered(packet["observations"], cited)
            reviewed = goal_policy.review_pass(fresh, result.get("verdict") == "pass",
                                               bool(cited) and cited <= set(packet["observations"]),
                                               budget and not bool(self.token_limit() or a._budget_stop()))
            passed = goal_policy.accept(not missing, reviewed)
            status = "complete" if passed else "pending_review"
            why = result.get("reason", "Review unavailable; completion was not verified.")
            if not budget or self.token_limit() or a._budget_stop():
                why = "Review budget exhausted."
            elif not passed and result.get("verdict") == "pass":
                why = "Review did not cite matching runtime receipts."
            if self.tree.events and missing and result:
                # An incomplete audit never authorizes a retry. Reopen only the uncited checks for a human resume.
                why += " Missing citations: " + ", ".join(missing)
                batch = [{"id": key, "status": goal_tree.ACTIVE, "note": "Review needs new evidence."}
                         for key in missing]
                self.tree = goal_tree.Tree([*self.tree.events, batch])
                self.state["timeline"] = self.tree.events
            hint = result.get("suggestion", "") if passed or result.get("verdict") == "pending" else ""
            self.outcome = status, why
            self.state.update(status=status, reason=why, review_hint=hint)
            a.save_goal(self.snapshot())
        reply = _reply({"status": status, "reason": why})
        if self.tree.events:
            reply.reviewed_plan = self.tree.view({})
        return reply

    def continue_work(self) -> None:
        self.goal_turn += 1
        self.pending = False
        self.record("active", "", f"Continuing goal · turn {self.goal_turn}")
        self.agent.items.append(self.agent.provider.user([{"type": "input_text", "text": self.instruction()}]))
        self.agent.save_transcript()

    def reset_audit(self) -> None:
        self.pending = False
        self.goal_turn = 1
        self.repeated = 0
        self.last = b""

    def stalled(self, reply: str, results: list[tuple[str, str]]) -> bool:
        """Catch unchanged failures and repeated non-actions. Successful polls of live work may look identical."""
        if results:
            if any(re.search(r"\[exit 0(?:, [\d.]+s|; recorded output unavailable)\]$", out) for _, out in results):
                self.repeated = goal_policy.strikes(True, False, self.repeated)
                return False
            # Keep the task (different assignments are not retries), not the unique transport ID.
            frame = r"^(\[goal task [^ ]+) · receipt t[0-9]+_c[0-9]+\]\n"
            evidence = [(cmd, re.sub(r", [\d.]+s\]$", "]", re.sub(frame, r"\1]\n", out)))
                        for cmd, out in results]
            key = json.dumps(evidence)
        else:
            key = " ".join(reply.casefold().split())
        digest = hashlib.sha256(key.encode()).digest()
        self.repeated = goal_policy.strikes(False, digest == self.last, self.repeated)
        self.last = digest
        return goal_policy.stall(self.repeated)
