import Base
import ./kernel.bend as K

law public_batch:
  {K.batch(True{}, True{}, True{}, 1n) == True{} : Bool}
law full_batch:
  {K.batch(True{}, True{}, True{}, 32n) == True{} : Bool}
law changed_bytes:
  for rows: Nat
  {K.batch(False{}, True{}, True{}, rows) == False{} : Bool}
law changed_build:
  for rows: Nat
  {K.batch(True{}, False{}, True{}, rows) == False{} : Bool}
law inherited_context:
  {K.batch(True{}, True{}, False{}, 1n) == False{} : Bool}
law empty_batch:
  {K.batch(True{}, True{}, True{}, 0n) == False{} : Bool}
law too_many:
  {K.batch(True{}, True{}, True{}, 33n) == False{} : Bool}

law subscriber:
  {K.account(True{}, True{}, True{}, True{}, True{}) == True{} : Bool}
law not_signed_in:
  for oidc: Bool
  for plan: Bool
  for included: Bool
  for available: Bool
  {K.account(False{}, oidc, plan, included, available) == False{} : Bool}
law api_key:
  {K.account(True{}, False{}, True{}, True{}, True{}) == False{} : Bool}
law missing_plan:
  {K.account(True{}, True{}, False{}, True{}, True{}) == False{} : Bool}
law extra_billing:
  {K.account(True{}, True{}, True{}, False{}, True{}) == False{} : Bool}
law gated:
  {K.account(True{}, True{}, True{}, True{}, False{}) == False{} : Bool}

law exact_selection:
  {K.start(True{}, True{}, True{}, True{}, True{}) == True{} : Bool}
law no_account:
  for unique: Bool
  for selected: Bool
  for fresh: Bool
  for clean: Bool
  {K.start(False{}, unique, selected, fresh, clean) == False{} : Bool}
law unlisted_or_duplicate:
  {K.start(True{}, False{}, True{}, True{}, True{}) == False{} : Bool}
law model_changed:
  {K.start(True{}, True{}, False{}, True{}, True{}) == False{} : Bool}
law resumed:
  {K.start(True{}, True{}, True{}, False{}, True{}) == False{} : Bool}
law foreign_tool:
  {K.start(True{}, True{}, True{}, True{}, False{}) == False{} : Bool}

law plain_answer:
  {K.finish(True{}, True{}, True{}, True{}, True{}) == True{} : Bool}
law tool_or_permission:
  for ended: Bool
  for bound: Bool
  for exact: Bool
  for text: Bool
  {K.finish(False{}, ended, bound, exact, text) == False{} : Bool}
law interrupted_or_limited:
  {K.finish(True{}, False{}, True{}, True{}, True{}) == False{} : Bool}
law other_session:
  {K.finish(True{}, True{}, False{}, True{}, True{}) == False{} : Bool}
law other_model:
  {K.finish(True{}, True{}, True{}, False{}, True{}) == False{} : Bool}
law empty_result:
  {K.finish(True{}, True{}, True{}, True{}, False{}) == False{} : Bool}
