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
law default_is_bounded:
  {K.default_steps() == 32n : Nat}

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
