import Base

# The CLI and the ACP worker must each supply a parsed release version.
def supported(+major: Nat, +minor: Nat, patch: Nat) -> Bool:
  Nat.is_gt(major, 1n) || (Nat.is_eq(major, 1n) && (Nat.is_gt(minor, 6n) || (Nat.is_eq(minor, 6n) && Nat.is_ge(patch, 4n))))

def cap(agy: Bool, internal: Bool, unset: Bool, positive: Bool) -> Bool:
  unset || (positive && (Bool.not(agy) || internal))

def idle(agy: Bool, pending: Bool) -> Bool:
  Bool.not(agy && pending)

# After a single-use claim: 0 dispatch, 1 record an error, 2 reply locally.
def delivery(agy: Bool, valid: Bool) -> Nat:
  Bool.pick(Nat, valid, 0n, Bool.pick(Nat, agy, 1n, 2n))

# Cancellation has already won. Never reinterpret mixed or unfinished prompts.
def refusal(agy: Bool, refused: Bool, single: Bool, stable: Bool) -> Bool:
  agy && (refused && (single && stable))
