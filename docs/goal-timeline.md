# Goal timelines (fleet only)

`/goal <objective>` starts an explicit run. The usual `/goal pause`, `/goal resume`, `/goal edit`, `/goal clear`,
`--derive`, `--tokens` and `--steps` controls still apply. A reply by itself does not end a goal. No goal tools
are installed for ordinary messages. Single checks use an implicit `root` leaf and take no planning turn.
A new goal has no step limit unless you set `--steps N`. Resuming keeps any saved ceiling, including the
former default of 32. `/goal resume --steps unlimited` removes just that limit; any configured session limits still apply.

For a multi-part objective the lead can define checkable tasks, then send updates at milestones. `/goal` shows the
current tree, checks, progress and next task without a model request. A budget stop, restart or edit never starts
another run. `/goal resume` is explicit; lead usage survives resumption. Editing the objective drops its plan and
invalidates previous evidence, not the usage. Neither a branch nor a worker inherits permission to run the goal.

## Example

For `/goal Verify the build and run the smoke test`, the lead calls the existing `update_goal` tool alone:

```json
{"status":"tasks","tasks":[
  {"id":"build","check":"Build exits successfully","priority":0,"weight":3},
  {"id":"smoke","check":"Smoke test exits successfully"}
]}
```

Use `bash` normally. A goal command defaults to the next open leaf; use `task_id` to direct parallel work to a
specific open leaf. A command for `build` might return `[goal task build · receipt t002_c1]`. After checking it:

```json
{"status":"tasks","tasks":[
  {"id":"build","status":"done","note":"Build passed","receipts":["t002_c1"]}
]}
```

In the terminal the live `update_goal` result is a checklist, not the tool JSON:

```text
 ├─ todo · 1/2 done · 75%
 │   [✓] Build exits successfully
 │   [ ] Smoke test exits successfully
```

`[•]` is active and `[!]` includes the blocker. The count is by leaf and the percentage is weighted.
A review is a separate verdict, even at 100%. Roman numerals identify parent tasks. An untouched phase
can fold to its tally; Ctrl+O in the full screen expands it. The terminal and web `/goal` status still include:

```text
Tasks 75% · Next: work smoke
✓ build · 100% · Build exits successfully — Build passed
○ smoke · 0% · Smoke test exits successfully
```

- `task_id: ""` means the same as an omitted ID. An empty parent on a new row means the root.
  An unknown nonempty ID never falls back to another task.
  While defining tasks, a provider may supply all optional fields, including a text `reason`, empty `receipts`,
  and `pending` or `active` rows with notes. These add no completion credit. Subsequent updates may echo the
  unchanged definition. Receipts belong on `done` leaves; top-level IDs are only for an implicit root claim.
  A tool's success marker means the request was accepted, not that a review passed.
- Define all siblings in one batch, parents before children. To split an unfinished leaf, give the children
  its `parent` ID. A check, its parent, priority and weight are immutable. Adding a check cannot remove or replace
  the person's requirements. An invalid batch changes nothing. A parent derives its state from its children.
- Weights are positive integers relative to siblings. Each group takes the weighted mean of its children's integer
  percentages, rounded down. Splitting an unfinished leaf gives no credit and preserves its share. The percentage
  describes submitted work, not elapsed time, cost or a verdict.
- Choose open leaves before blocked ones, then by priority (0 first, inherited, default 4), active before pending,
  then definition order. `get_goal` returns the live projection in `plan` including `next`, `action` and available
  receipt IDs. A blocked leaf needs a reason. Recheck it by setting `active` with a note. No automatic polling.
- Workers receive `FREEHAND_GOAL_TASK` as a reference. The lead owns the tree. A delayed command result keeps its
  **launch** task and revision. Neither a worker report nor a task update counts as an execution receipt.
- Submitting the last `done` triggers **one** tool-free review. Outstanding background results must be delivered
  first. The packet contains the original objective, additional criteria, check hierarchy and selected execution
  observations, not raw shell output or the transcript. There is no last-32 cutoff. For a simple goal the normal
  `update_goal` with `status: complete` and a reason uses a sole receipt automatically. With several candidates,
  supply the relevant IDs in `receipts`; an ambiguous request returns to the lead without dispatching a review.
- A pass requires a valid citation for **each** leaf and a current verdict within budget. A valid review missing
  citations reopens those leaves and stops in `pending_review`. Reopening invalidates old receipts. If the review
  is unavailable, preserve the submitted checks; after explicit resume the lead can retry review or reopen a check.
  A valid ID establishes provenance, not the truth of a claim. The reviewer can decline insufficient evidence.

## Persistence and verification

Atomic `.state/goal.json` snapshots include the ordered batch log (`timeline`); this is the only plan authority.
Projection never runs tools or reads plans from the editable transcript. Previous goal files with no timeline still
work. The separate `log/journal.jsonl` carries scoped execution receipts and progress notices. After an unexpected
exit inspect unreported jobs before repeating work. As elsewhere in Freehand, the session directory is trusted:
this is not a sandbox against a process that can write its files.

The task-tree and next-work ideas come from [DeepSeek Harness Timeline at 361c7c0][timeline]. This is a separate
implementation, not a plugin dependency. It does not send timed conversation summaries to another model, implement
cross-session plan import, or install a new global Todo tool.

[timeline]: https://github.com/deepseek-ai/deepseek-harness/tree/361c7c02f1cdfd9afb63042cbbdf7f909d127754/packages/experimental/timeline

Use b2r `b297a2a16281fc13b3b7f0f3f7b95808adf75886` for this policy. The earlier Python emitter predates the binder
fix in `9fd0ebf` and cannot emit the pair used by `Nat.div`. Regenerate; do not edit `runtime/goal_policy.py`.

```sh
b2r --structural --python --read-back --require-core --kernel policy/goals/kernel.bend --out out/goal
cmp out/goal/python/kernel.py src/freehand/runtime/goal_policy.py
b2r verify policy/goals/kernel.bend --proof antt --require-core --workers 4 \
  --mutations policy/goals/mutants --compare native,wasm,rust,python --release --receipt out/goal-check.json
uv run --no-sync pytest -q tests/test_goal_timeline.py tests/test_goals.py tests/test_goal_review.py
```

AnTT proves the named laws over translated Bend definitions, not arbitrary Python, storage, shell commands,
provider behavior, semantic sufficiency of evidence, or equivalence of binaries. Comparison exercises the supplied
cases. Offline integration tests use real Bash, saved sessions and scripted model responses, including a partial
verdict, late background delivery, interruption during review and a receipt outside the former 32-record window.
