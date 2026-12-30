import Base
import ./kernel.bend as K

# 1. Borrowing clean project-HEAD blobs from alternates
law borrow_accept:
  {K.can_borrow_head(True{}, True{}, True{}, True{}, True{}) == True{} : Bool}
law borrow_no_alternates:
  for is_blob: Bool
  for mode_ok: Bool
  for clean: Bool
  for size_ok: Bool
  {K.can_borrow_head(False{}, is_blob, mode_ok, clean, size_ok) == False{} : Bool}
law borrow_not_blob:
  for mode_ok: Bool
  for clean: Bool
  for size_ok: Bool
  {K.can_borrow_head(True{}, False{}, mode_ok, clean, size_ok) == False{} : Bool}
law borrow_mode_mismatch:
  for clean: Bool
  for size_ok: Bool
  {K.can_borrow_head(True{}, True{}, False{}, clean, size_ok) == False{} : Bool}
law borrow_dirty:
  for size_ok: Bool
  {K.can_borrow_head(True{}, True{}, True{}, False{}, size_ok) == False{} : Bool}
law borrow_size_mismatch:
  {K.can_borrow_head(True{}, True{}, True{}, True{}, False{}) == False{} : Bool}

# 2. Fast diff-index borrow path vs exact raw-byte fallback
law fast_borrow_accept:
  {K.use_fast_borrow(True{}, True{}, True{}) == True{} : Bool}
law fast_borrow_autocrlf:
  for attr_plain: Bool
  for check_ok: Bool
  {K.use_fast_borrow(False{}, attr_plain, check_ok) == False{} : Bool}
law fast_borrow_attr:
  for check_ok: Bool
  {K.use_fast_borrow(True{}, False{}, check_ok) == False{} : Bool}
law fast_borrow_check_failed:
  {K.use_fast_borrow(True{}, True{}, False{}) == False{} : Bool}

# 3. Persisted budget-skipped files stay skipped only while unscoped and unchanged
law keep_skipped_unchanged:
  {K.keep_budget_skipped(False{}, True{}) == True{} : Bool}
law scoped_reconsiders_skipped:
  for stamp_ok: Bool
  {K.keep_budget_skipped(True{}, stamp_ok) == False{} : Bool}
law changed_reconsiders_skipped:
  for scoped: Bool
  {K.keep_budget_skipped(scoped, False{}) == False{} : Bool}

# 4. Stage mode: 0 = stage all, 1 = overflow omit at turn start, 2 = reject (SnapshotLimit)
law within_budget_stages_all:
  for +pending_bytes: Nat
  for extra: Nat
  for strict: Bool
  {K.stage_mode(pending_bytes, Nat.add(pending_bytes, extra), strict) == 0n : Nat}
law strict_over_budget_rejects:
  for +remaining: Nat
  for over: Nat
  {K.stage_mode(Nat.add(remaining, Nat.add(over, 1n)), remaining, True{}) == 2n : Nat}
law turn_start_over_budget_omits:
  for +remaining: Nat
  for over: Nat
  {K.stage_mode(Nat.add(remaining, Nat.add(over, 1n)), remaining, False{}) == 1n : Nat}

# 5. Overflow cap reserves headroom for turn-end capture and never exceeds remaining
law overflow_cap_le_remaining:
  for +remaining: Nat
  for max_turn: Nat
  for reserve: Nat
  {Nat.is_le(K.overflow_cap(remaining, max_turn, reserve), remaining) == True{} : Bool}
law overflow_cap_keeps_reserve:
  for remaining: Nat
  for +reserve: Nat
  for +avail: Nat
  {Nat.is_le(Nat.add(K.overflow_cap(remaining, Nat.add(avail, reserve), reserve), reserve), Nat.add(avail, reserve)) == True{} : Bool}
law overflow_cap_positive_room:
  {K.overflow_cap(100n, 100n, 50n) == 50n : Nat}

# 6. Overflow file admission
law admit_exact_fit:
  for +spent: Nat
  for +size: Nat
  {K.admit_in_overflow(spent, size, Nat.add(spent, size)) == True{} : Bool}
law reject_over_cap:
  for +cap: Nat
  for over: Nat
  {K.admit_in_overflow(cap, Nat.add(over, 1n), cap) == False{} : Bool}

# 7. Restore protection for uncaptured files
law restore_allows_covered:
  {K.restore_blocked(False{}, False{}, False{}) == False{} : Bool}
law restore_blocks_large:
  for partial: Bool
  for skipped: Bool
  {K.restore_blocked(True{}, partial, skipped) == True{} : Bool}
law restore_blocks_partial:
  for large: Bool
  for skipped: Bool
  {K.restore_blocked(large, True{}, skipped) == True{} : Bool}
law restore_blocks_budget_skipped:
  for large: Bool
  for partial: Bool
  {K.restore_blocked(large, partial, True{}) == True{} : Bool}

# 8. Stat-cache refresh scheduling after borrowing
law warm_refreshes_inline:
  for borrowed: Nat
  for max_turn: Nat
  {K.refresh_sync(True{}, borrowed, max_turn) == True{} : Bool}
law small_borrow_refreshes_inline:
  for +borrowed: Nat
  for extra: Nat
  {K.refresh_sync(False{}, borrowed, Nat.add(borrowed, extra)) == True{} : Bool}
law large_borrow_defers_refresh:
  for +max_turn: Nat
  for over: Nat
  {K.refresh_sync(False{}, Nat.add(max_turn, Nat.add(over, 1n)), max_turn) == False{} : Bool}
