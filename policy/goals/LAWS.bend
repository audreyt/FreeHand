import Base
import ./kernel.bend as K

law no_evidence_no_completion:
  for seen: Bool
  for defined: Bool
  {K.can_complete(False{}, seen, defined) == False{} : Bool}
law unseen_blocks_completion:
  for evidence: Bool
  for defined: Bool
  {K.can_complete(evidence, False{}, defined) == False{} : Bool}
law undefined_blocks_completion:
  for evidence: Bool
  for seen: Bool
  {K.can_complete(evidence, seen, False{}) == False{} : Bool}
law verified_can_complete:
  {K.can_complete(True{}, True{}, True{}) == True{} : Bool}
law no_implicit_step_limit:
  {K.default_steps() == 0n : Nat}

law review_accept:
  {K.review_pass(True{}, True{}, True{}, True{}) == True{} : Bool}
law review_reject_stale:
  for verdict: Bool
  for cited: Bool
  for budget: Bool
  {K.review_pass(False{}, verdict, cited, budget) == False{} : Bool}
law review_needs_verdict:
  for fresh: Bool
  for cited: Bool
  for budget: Bool
  {K.review_pass(fresh, False{}, cited, budget) == False{} : Bool}
law review_needs_receipt:
  for fresh: Bool
  for verdict: Bool
  for budget: Bool
  {K.review_pass(fresh, verdict, False{}, budget) == False{} : Bool}
law review_needs_budget:
  for fresh: Bool
  for verdict: Bool
  for cited: Bool
  {K.review_pass(fresh, verdict, cited, False{}) == False{} : Bool}

# A batch only grows the tree. Neither a second set of children nor a new
# branch below finished work can change the denominator after a split.
law split_open_leaf:
  {K.split(True{}, False{}, True{}) == True{} : Bool}
law no_group_resplit:
  for done: Bool
  for valid: Bool
  {K.split(False{}, done, valid) == False{} : Bool}
law no_done_resplit:
  for leaf: Bool
  for valid: Bool
  {K.split(leaf, True{}, valid) == False{} : Bool}
law zero_weight:
  {K.shape(0n, 1n) == False{} : Bool}
law positive_weight:
  {K.shape(3n, 0n) == True{} : Bool}
law no_group_update:
  for done: Bool
  for evidence: Bool
  for note: Bool
  {K.change(False{}, done, evidence, note) == False{} : Bool}
law done_requires_evidence:
  for note: Bool
  {K.change(True{}, True{}, False{}, note) == False{} : Bool}
law valid_change:
  {K.change(True{}, True{}, True{}, True{}) == True{} : Bool}
law cannot_smuggle_evidence:
  {K.change(True{}, False{}, True{}, True{}) == False{} : Bool}
law no_stale_binding:
  for task: Bool
  for epoch: Bool
  {K.binding(False{}, task, epoch) == False{} : Bool}
law no_cross_task:
  for scope: Bool
  for epoch: Bool
  {K.binding(scope, False{}, epoch) == False{} : Bool}
law no_reopened_evidence:
  for scope: Bool
  for task: Bool
  {K.binding(scope, task, False{}) == False{} : Bool}
law same_assignment:
  {K.binding(True{}, True{}, True{}) == True{} : Bool}
law no_partial_audit:
  for valid: Bool
  for current: Bool
  {K.covered(valid, current, False{}) == False{} : Bool}
law full_audit:
  {K.covered(True{}, True{}, True{}) == True{} : Bool}
law offered_priority:
  {K.prefer(False{}, 0n, False{}, False{}, 2n, True{}) == True{} : Bool}
law prefer_active:
  {K.prefer(False{}, 2n, True{}, False{}, 2n, False{}) == True{} : Bool}
law defer_blocked:
  for p: Nat
  for q: Nat
  {K.prefer(True{}, p, False{}, False{}, q, False{}) == False{} : Bool}
law work_before_review:
  {K.route(False{}, True{}, False{}) == 1n : Nat}
law recheck_last_blocker:
  {K.route(False{}, True{}, True{}) == 2n : Nat}
law wait_before_review:
  {K.route(True{}, False{}, False{}) == 3n : Nat}
law ready_to_check:
  {K.route(False{}, False{}, False{}) == 0n : Nat}
law split_no_credit:
  for weight: Nat
  {K.credit(weight, 0n) == 0n : Nat}
law share_quarter:
  {K.share(100n, 4n) == 25n : Nat}
law split_stable:
  {K.share(K.credit(3n, K.share(0n, 2n)), 3n) == 0n : Nat}
law pending_no_automatic_restart:
  for interrupted: Bool
  {K.resume_ok(False{}, interrupted) == False{} : Bool}
law explicit_restart:
  {K.resume_ok(True{}, True{}) == True{} : Bool}
law cannot_skip_work:
  {K.may_review(True{}, 1n) == False{} : Bool}
law all_claimed:
  {K.may_review(True{}, 0n) == True{} : Bool}
law simple_goal:
  {K.may_review(False{}, 1n) == True{} : Bool}
law review_never_dispatches:
  {K.assign(True{}, True{}, False{}) == False{} : Bool}
law permit_leaf:
  {K.assign(True{}, False{}, False{}) == True{} : Bool}
law reject_repricing:
  for defined: Bool
  {K.patch(True{}, True{}, defined) == False{} : Bool}
law new_check:
  {K.patch(False{}, True{}, True{}) == True{} : Bool}
law inherited_priority:
  for parent: Nat
  {K.priority(False{}, 0n, parent) == parent : Nat}
law child_override:
  {K.priority(True{}, 1n, 3n) == 1n : Nat}
law all_done_still_needs_audit:
  for ready: Bool
  {K.accept(ready, False{}) == False{} : Bool}
law audit_not_enough:
  for reviewed: Bool
  {K.accept(False{}, reviewed) == False{} : Bool}
law accepted:
  {K.accept(True{}, True{}) == True{} : Bool}
law carry_usage:
  for prior: Nat
  {K.usage(prior, 0n) == prior : Nat}
law count_run:
  {K.usage(31n, 2n) == 33n : Nat}
law reopen_invalidates:
  for was: Nat
  for batch: Nat
  {K.epoch(True{}, was, batch) == batch : Nat}
law stable_epoch:
  for was: Nat
  for batch: Nat
  {K.epoch(False{}, was, batch) == was : Nat}
law done_group:
  {K.group(True{}, False{}, False{}) == 3n : Nat}
law blocked_group:
  {K.group(False{}, False{}, True{}) == 2n : Nat}
law active_group:
  {K.group(False{}, True{}, True{}) == 1n : Nat}
law missing_group:
  {K.group(False{}, False{}, False{}) == 0n : Nat}
law no_early_block:
  {K.stop_blocked(True{}, 1n, 3n) == False{} : Bool}
law allow_block:
  {K.stop_blocked(True{}, 2n, 3n) == True{} : Bool}
law no_premature_block:
  {K.stop_blocked(False{}, 1n, 2n) == False{} : Bool}
law no_unknown_phase:
  {K.phase("retired") == 4n : Nat}
law phase_roundtrip:
  {K.phase(K.label(3n)) == 3n : Nat}
law forks_do_not_inherit:
  for interactive: Bool
  {K.inherit_worker(interactive, True{}) == False{} : Bool}
law interactive_is_not_worker:
  for branch: Bool
  {K.inherit_worker(True{}, branch) == False{} : Bool}
law headless_inherits:
  {K.inherit_worker(False{}, False{}) == True{} : Bool}
law pending_roundtrip:
  {K.phase(K.label(0n)) == 0n : Nat}
law active_roundtrip:
  {K.phase(K.label(1n)) == 1n : Nat}
law blocked_roundtrip:
  {K.phase(K.label(2n)) == 2n : Nat}
law equal_weights_preserve_share:
  {K.share(K.credit(1n, 100n), 2n) == 50n : Nat}
law no_progress_from_splitting_sibling:
  {K.share(Nat.add(K.credit(3n, 100n), K.credit(1n, K.share(0n, 7n))), 4n) == 75n : Nat}
law budget_before_planning:
  for defined: Bool
  {K.may_update(defined, True{}, True{}) == False{} : Bool}
law no_plan_before_criteria:
  for spent: Bool
  {K.may_update(False{}, spent, True{}) == False{} : Bool}
law allow_plan:
  {K.may_update(True{}, False{}, True{}) == True{} : Bool}

law no_ambiguous_root_dispatch:
  {K.needs_ids(False{}, False{}, 2n) == True{} : Bool}
law keep_single_root_fast:
  {K.needs_ids(False{}, False{}, 1n) == False{} : Bool}
law explicit_receipts_suffice:
  for count: Nat
  {K.needs_ids(False{}, True{}, count) == False{} : Bool}
law leaves_are_indexed:
  for count: Nat
  {K.needs_ids(True{}, False{}, count) == False{} : Bool}
law changed_work_restarts_count:
  for previous: Nat
  {K.strikes(False{}, False{}, previous) == 1n : Nat}
law success_clears_count:
  for same: Bool
  for previous: Nat
  {K.strikes(True{}, same, previous) == 0n : Nat}
law third_failure_stalls:
  {K.stall(K.strikes(False{}, True{}, 2n)) == True{} : Bool}
law second_failure_does_not_stall:
  {K.stall(K.strikes(False{}, True{}, 1n)) == False{} : Bool}

# Responses clients can fill every optional field. Empty is not an unknown leaf.
law empty_uses_next:
  {K.use_next(False{}, True{}) == True{} : Bool}
law omitted_uses_next:
  {K.use_next(True{}, False{}) == True{} : Bool}
law named_never_falls_back:
  {K.use_next(False{}, False{}) == False{} : Bool}
law dense_batch:
  {K.batch_fields(True{}, True{}, True{}) == True{} : Bool}
law unknown_fields_rejected:
  for explanation: Bool
  for clean: Bool
  {K.batch_fields(False{}, explanation, clean) == False{} : Bool}
law no_global_evidence_on_tasks:
  for known: Bool
  for explanation: Bool
  {K.batch_fields(known, explanation, False{}) == False{} : Bool}
law active_definition:
  {K.initial(1n, True{}, True{}) == True{} : Bool}
law pending_definition:
  {K.initial(0n, True{}, True{}) == True{} : Bool}
law no_start_done:
  for note: Bool
  for clean: Bool
  {K.initial(3n, note, clean) == False{} : Bool}
law no_attach_on_declare:
  for state: Nat
  for note: Bool
  {K.initial(state, note, False{}) == False{} : Bool}
law no_invalid_note:
  {K.initial(0n, False{}, True{}) == False{} : Bool}
law same_definition_echo:
  {K.echo(True{}, True{}, True{}, True{}) == True{} : Bool}
law check_stays_fixed:
  for parent: Bool
  for weight: Bool
  for priority: Bool
  {K.echo(False{}, parent, weight, priority) == False{} : Bool}
law weight_stays_fixed:
  {K.echo(True{}, True{}, False{}, True{}) == False{} : Bool}
law priority_stays_fixed:
  {K.echo(True{}, True{}, True{}, False{}) == False{} : Bool}
law parent_stays_fixed:
  {K.echo(True{}, False{}, True{}, True{}) == False{} : Bool}
law show_successful_goal:
  {K.display_ok(True{}, True{}) == True{} : Bool}
law real_errors_still_visible:
  for known: Bool
  {K.display_ok(known, False{}) == False{} : Bool}
law unknown_tool_not_accepted:
  for acknowledged: Bool
  {K.display_ok(False{}, acknowledged) == False{} : Bool}
law root_allows_selection:
  {K.end_fields(True{}, True{}, False{}) == True{} : Bool}
law empty_end_fields_ok:
  {K.end_fields(True{}, False{}, True{}) == True{} : Bool}
law no_tasks_during_close:
  for root: Bool
  for clean: Bool
  {K.end_fields(False{}, root, clean) == False{} : Bool}
law no_new_ids_during_pause:
  {K.end_fields(True{}, False{}, False{}) == False{} : Bool}

law empty_parent_is_root:
  {K.default_parent(False{}, True{}) == True{} : Bool}
law omitted_parent_is_root:
  {K.default_parent(True{}, False{}) == True{} : Bool}
law unknown_parent_must_resolve:
  {K.default_parent(False{}, False{}) == False{} : Bool}
