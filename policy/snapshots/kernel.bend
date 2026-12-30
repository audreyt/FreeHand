import Base

# Borrow an unchanged regular blob from the project's HEAD via alternates.
def can_borrow_head(
  has_alternates: Bool,
  is_blob: Bool,
  mode_ok: Bool,
  clean: Bool,
  size_ok: Bool,
) -> Bool:
  has_alternates && (is_blob && (mode_ok && (clean && size_ok)))

# Fast diff-index verification is valid only when Git performs no byte transforms.
def use_fast_borrow(autocrlf_off: Bool, attr_plain: Bool, check_ok: Bool) -> Bool:
  autocrlf_off && (attr_plain && check_ok)

# Skip a previously budget-omitted file only on full scans while its stat stamp holds.
def keep_budget_skipped(scoped: Bool, stamp_ok: Bool) -> Bool:
  Bool.not(scoped) && stamp_ok

# 0 = stage all, 1 = overflow omit largest at turn start, 2 = reject (SnapshotLimit).
def stage_mode(pending_bytes: Nat, remaining: Nat, strict: Bool) -> Nat:
  Bool.pick(Nat, Nat.is_le(pending_bytes, remaining), 0n, Bool.pick(Nat, strict, 2n, 1n))

# Cap pre-turn overflow staging so turn-end capture retains reserve bytes of headroom.
def overflow_cap(remaining: Nat, max_turn: Nat, reserve: Nat) -> Nat:
  Nat.min(remaining, Nat.sub(max_turn, reserve))

# Admit the next smallest file only if cumulative bytes stay within cap.
def admit_in_overflow(spent: Nat, size: Nat, cap: Nat) -> Bool:
  Nat.is_le(Nat.add(spent, size), cap)

# Block restore whenever a path is oversized, a partial download, or budget-skipped.
def restore_blocked(too_large: Bool, partial: Bool, budget_skipped: Bool) -> Bool:
  too_large || (partial || budget_skipped)

# Defer stat-cache refresh after large non-warm borrows so turn 1 stays responsive.
def refresh_sync(warm: Bool, borrowed_bytes: Nat, max_turn: Nat) -> Bool:
  warm || Nat.is_le(borrowed_bytes, max_turn)
