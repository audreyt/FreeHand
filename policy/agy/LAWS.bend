import Base
import ./kernel.bend as K

law minimum:
  {K.supported(1n, 6n, 4n) == True{} : Bool}
law old_patch:
  {K.supported(1n, 6n, 3n) == False{} : Bool}
law old_minor:
  {K.supported(1n, 5n, 99n) == False{} : Bool}
law old_major:
  {K.supported(0n, 9n, 99n) == False{} : Bool}
law new_minor:
  {K.supported(1n, 7n, 0n) == True{} : Bool}
law new_major:
  {K.supported(2n, 0n, 0n) == True{} : Bool}
law user_limit:
  {K.cap(True{}, False{}, False{}, True{}) == False{} : Bool}
law summary_limit:
  {K.cap(True{}, True{}, False{}, True{}) == True{} : Bool}
law default_limit:
  {K.cap(True{}, False{}, True{}, False{}) == True{} : Bool}
law bad_limit:
  for agy: Bool
  for internal: Bool
  {K.cap(agy, internal, False{}, False{}) == False{} : Bool}
law vibe_limit:
  {K.cap(False{}, False{}, False{}, True{}) == True{} : Bool}
law wait_tool:
  {K.idle(True{}, True{}) == False{} : Bool}
law no_tool:
  {K.idle(True{}, False{}) == True{} : Bool}
law other_idle:
  for waiting: Bool
  {K.idle(False{}, waiting) == True{} : Bool}
law good_call:
  for agy: Bool
  {K.delivery(agy, True{}) == 0n : Nat}
law record_invalid:
  {K.delivery(True{}, False{}) == 1n : Nat}
law other_invalid:
  {K.delivery(False{}, False{}) == 2n : Nat}
law refused:
  {K.refusal(True{}, True{}, True{}, True{}) == True{} : Bool}
law not_refused:
  for single: Bool
  for stable: Bool
  {K.refusal(True{}, False{}, single, stable) == False{} : Bool}
law no_unsettled:
  {K.refusal(True{}, True{}, True{}, False{}) == False{} : Bool}
law no_mixed:
  {K.refusal(True{}, True{}, False{}, True{}) == False{} : Bool}
law other_refusal:
  {K.refusal(False{}, True{}, True{}, True{}) == False{} : Bool}
