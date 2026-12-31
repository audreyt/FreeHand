import Base

# Admission is separate from any provider session. No input from an agent transcript.
def batch(reviewed: Bool, pinned: Bool, standalone: Bool, +rows: Nat) -> Bool:
  reviewed && (pinned && (standalone && (Nat.is_gt(rows, 0n) && Nat.is_le(rows, 32n))))

# Existing subscription only. Availability is not payload consent.
def account(signed: Bool, oidc: Bool, plan: Bool, included: Bool, available: Bool) -> Bool:
  signed && (oidc && (plan && (included && available)))

# From the fresh session, not a cached model catalogue or the CLI's default.
def start(subscriber: Bool, unique: Bool, selected: Bool, fresh: Bool, clean: Bool) -> Bool:
  subscriber && (unique && (selected && (fresh && clean)))

# Discard a partial answer, even if the provider later reports end_turn.
def finish(plain: Bool, ended: Bool, bound: Bool, exact: Bool, text: Bool) -> Bool:
  plain && (ended && (bound && (exact && text)))
