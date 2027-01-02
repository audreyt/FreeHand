import Base
import ./kernel.bend as K

law touched_in_sight:
  for a: Bool
  for b: Bool
  for c: Bool
  {K.attention(True{}, a, b, c) == True{} : Bool}
law next_in_sight:
  for a: Bool
  for b: Bool
  {K.attention(False{}, True{}, a, b) == True{} : Bool}
law working_in_sight:
  for a: Bool
  {K.attention(False{}, False{}, True{}, a) == True{} : Bool}
law blocked_in_sight:
  {K.attention(False{}, False{}, False{}, True{}) == True{} : Bool}
law unrelated_can_fold:
  {K.attention(False{}, False{}, False{}, False{}) == False{} : Bool}
law expansion_keeps_all:
  for one: Bool
  for focus: Bool
  {K.show_phase(True{}, one, focus) == True{} : Bool}
law single_open:
  for focus: Bool
  {K.show_phase(False{}, True{}, focus) == True{} : Bool}
law focus_open:
  {K.show_phase(False{}, False{}, True{}) == True{} : Bool}
law quiet_siblings_fold:
  {K.show_phase(False{}, False{}, False{}) == False{} : Bool}
law refusal_never_success:
  for waiting: Bool
  for accepted: Bool
  {K.badge(False{}, waiting, accepted) == 0n : Nat}
law no_implicit_approval:
  {K.badge(True{}, False{}, False{}) == 1n : Nat}
law pending_not_accepted:
  for accepted: Bool
  {K.badge(True{}, True{}, accepted) == 2n : Nat}
law explicit_approval:
  {K.badge(True{}, False{}, True{}) == 3n : Nat}
