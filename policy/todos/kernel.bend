import Base

# The terminal may abbreviate only unrelated phases. Propagate attention to ancestors.
def attention(touched: Bool, selected: Bool, active: Bool, blocked: Bool) -> Bool:
  (touched || selected) || (active || blocked)

def show_phase(expanded: Bool, single: Bool, focus: Bool) -> Bool:
  expanded || (single || focus)

# 0 failed request, 1 ordinary update, 2 review still open, 3 accepted goal.
# A tally of checked leaves or a weighted percentage is not a review decision.
def badge(ok: Bool, waiting: Bool, accepted: Bool) -> Nat:
  result = Bool.pick(Nat, waiting, 2n, Bool.pick(Nat, accepted, 3n, 1n))
  Bool.pick(Nat, ok, result, 0n)
