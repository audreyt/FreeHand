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
