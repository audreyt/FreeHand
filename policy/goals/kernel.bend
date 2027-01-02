import Base

def can_complete(evidence: Bool, reviewed: Bool, defined: Bool) -> Bool:
  evidence && (reviewed && defined)

# Zero represents a missing per-goal ceiling, encoded on the wire as null.
def default_steps() -> Nat:
  0n

def review_pass(fresh: Bool, verdict: Bool, cited: Bool, budget: Bool) -> Bool:
  fresh && (verdict && (cited && budget))

# Appending an immutable set of siblings is a single split. No removal operation.
def split(leaf: Bool, done: Bool, valid: Bool) -> Bool:
  leaf && (Bool.not(done) && valid)

def shape(weight: Nat, priority: Nat) -> Bool:
  Nat.is_gt(weight, 0n) && Nat.is_le(priority, 4n)

def change(leaf: Bool, done: Bool, +evidence: Bool, note: Bool) -> Bool:
  leaf && (note && Bool.pick(Bool, done, evidence, Bool.not(evidence)))

def binding(scope: Bool, task: Bool, epoch: Bool) -> Bool:
  scope && (task && epoch)

def covered(valid: Bool, current: Bool, cited: Bool) -> Bool:
  valid && (current && cited)

# Work beats blockers, then lower inherited priority, then already active.
def prefer(blocked: Bool, +p: Nat, active: Bool, +stuck: Bool, +q: Nat, running: Bool) -> Bool:
  tie = Nat.is_eq(p, q) && (active && Bool.not(running))
  +first = Nat.is_lt(p, q) || tie
  Bool.pick(Bool, blocked, stuck && first, stuck || first)

# 0 review, 1 work, 2 recheck, 3 wait for in-flight results.
def route(waiting: Bool, pending: Bool, blocked: Bool) -> Nat:
  ready = Bool.pick(Nat, blocked, 2n, 1n)
  Bool.pick(Nat, waiting, 3n, Bool.pick(Nat, pending, ready, 0n))

# Compute the weighted mean separately for each set of siblings.
def credit(weight: Nat, percent: Nat) -> Nat:
  Nat.mul(percent, weight)

def share(points: Nat, weight: Nat) -> Nat:
  Nat.div(points, Nat.max(1n, weight))

def resume_ok(explicit: Bool, unfinished: Bool) -> Bool:
  explicit && unfinished

def may_review(planned: Bool, +action: Nat) -> Bool:
  Nat.is_eq(action, 0n) || (Bool.not(planned) && Nat.is_eq(action, 1n))

def assign(leaf: Bool, done: Bool, blocked: Bool) -> Bool:
  leaf && Bool.not(done || blocked)

def patch(existing: Bool, +defining: Bool, valid: Bool) -> Bool:
  valid && Bool.pick(Bool, existing, Bool.not(defining), defining)

def priority(override: Bool, value: Nat, inherited: Nat) -> Nat:
  Bool.pick(Nat, override, value, inherited)

def accept(ready: Bool, reviewed: Bool) -> Bool:
  ready && reviewed

def usage(prior: Nat, spent: Nat) -> Nat:
  Nat.add(spent, prior)

def epoch(reopen: Bool, previous: Nat, batch: Nat) -> Nat:
  Bool.pick(Nat, reopen, batch, previous)

def group(done: Bool, active: Bool, blocked: Bool) -> Nat:
  rest = Bool.pick(Nat, active, 1n, Bool.pick(Nat, blocked, 2n, 0n))
  Bool.pick(Nat, done, 3n, rest)

def stop_blocked(planned: Bool, action: Nat, turn: Nat) -> Bool:
  Nat.is_ge(turn, 3n) && (Bool.not(planned) || Nat.is_eq(action, 2n))

# Closed wire vocabulary. The fourth code is an explicit rejection, not a fallback.
def label(+code: Nat) -> String:
  last = Bool.pick(String, Nat.is_eq(code, 3n), "done", "invalid")
  tail = Bool.pick(String, Nat.is_eq(code, 2n), "blocked", last)
  rest = Bool.pick(String, Nat.is_eq(code, 1n), "active", tail)
  Bool.pick(String, Nat.is_eq(code, 0n), "pending", rest)

def phase(+name: String) -> Nat:
  last = Bool.pick(Nat, String.eq(name, label(3n)), 3n, 4n)
  tail = Bool.pick(Nat, String.eq(name, label(2n)), 2n, last)
  rest = Bool.pick(Nat, String.eq(name, label(1n)), 1n, tail)
  Bool.pick(Nat, String.eq(name, label(0n)), 0n, rest)

# Forking a worker is not a delegation, even inside the parent's shell.
def inherit_worker(interactive: Bool, branch: Bool) -> Bool:
  Bool.not(interactive || branch)

def may_update(defined: Bool, spent: Bool, exact: Bool) -> Bool:
  defined && (Bool.not(spent) && exact)

# The implicit leaf can select its only receipt without help. Never silently trim history.
def needs_ids(planned: Bool, specified: Bool, count: Nat) -> Bool:
  Bool.not(planned || specified) && Nat.is_gt(count, 1n)

# Compare semantic results only. Receipt IDs and elapsed time are transport metadata.
def strikes(success: Bool, same: Bool, previous: Nat) -> Nat:
  failures = Bool.pick(Nat, same, Nat.add(1n, previous), 1n)
  Bool.pick(Nat, success, 0n, failures)

def stall(failures: Nat) -> Bool:
  Nat.is_ge(failures, 3n)

# Decode provider-filled optionals before recording canonical v2 events.
def use_next(omitted: Bool, empty: Bool) -> Bool:
  omitted || empty

def batch_fields(known: Bool, text: Bool, clean: Bool) -> Bool:
  known && (text && clean)

# A declaration can name pending or active work but can never carry a completion claim.
def initial(state: Nat, text: Bool, clean: Bool) -> Bool:
  Nat.is_le(state, 1n) && (text && clean)

def echo(check: Bool, parent: Bool, weight: Bool, rank: Bool) -> Bool:
  check && (parent && (weight && rank))

def display_ok(goal_tool: Bool, acknowledged: Bool) -> Bool:
  goal_tool && acknowledged

def end_fields(no_tasks: Bool, root_claim: Bool, empty_ids: Bool) -> Bool:
  no_tasks && (root_claim || empty_ids)

def default_parent(omitted: Bool, empty: Bool) -> Bool:
  use_next(omitted, empty)
