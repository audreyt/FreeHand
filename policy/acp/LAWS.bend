import Base
import ./kernel.bend as K

law accept:
  {K.correlate(True{}, True{}, True{}, True{}) == True{} : Bool}
law wrong_session:
  for known: Bool
  for host: Bool
  for exact: Bool
  {K.correlate(False{}, known, host, exact) == False{} : Bool}
law unknown_or_consumed:
  for host: Bool
  for exact: Bool
  {K.correlate(True{}, False{}, host, exact) == False{} : Bool}
law not_host:
  for exact: Bool
  {K.correlate(True{}, True{}, False{}, exact) == False{} : Bool}
law conflict:
  {K.correlate(True{}, True{}, True{}, False{}) == False{} : Bool}

law new_scope:
  {K.fresh(True{}, True{}, True{}) == True{} : Bool}
law missing_scope:
  for unused: Bool
  {K.fresh(True{}, False{}, unused) == False{} : Bool}
law same_scope_replay:
  for issued: Bool
  {K.fresh(True{}, issued, False{}) == False{} : Bool}
law legacy_scope:
  for issued: Bool
  for unused: Bool
  {K.fresh(False{}, issued, unused) == unused : Bool}
law cancel_timeout:
  for edited: Bool
  {K.rebuild(edited, True{}) == True{} : Bool}
law ordinary_boundary:
  for edited: Bool
  {K.rebuild(edited, False{}) == edited : Bool}

law ephemeral_no_tools:
  {K.admit_ephemeral(True{}, False{}) == True{} : Bool}
law ephemeral_forbids_tools:
  {K.admit_ephemeral(True{}, True{}) == False{} : Bool}
law ordinary_any_tools:
  for has_tools: Bool
  {K.admit_ephemeral(False{}, has_tools) == True{} : Bool}

law sidecar_reuse:
  {K.keep_sidecar(True{}, True{}, True{}, False{}) == True{} : Bool}
law ordinary_never_reuses_sidecar:
  for next_ephemeral: Bool
  for clean: Bool
  for next_has_tools: Bool
  {K.keep_sidecar(False{}, next_ephemeral, clean, next_has_tools) == False{} : Bool}
law next_must_be_ephemeral:
  for clean: Bool
  for next_has_tools: Bool
  {K.keep_sidecar(True{}, False{}, clean, next_has_tools) == False{} : Bool}
law dirty_sidecar_closes:
  for next_has_tools: Bool
  {K.keep_sidecar(True{}, True{}, False{}, next_has_tools) == False{} : Bool}
law sidecar_refuses_tools:
  {K.keep_sidecar(True{}, True{}, True{}, True{}) == False{} : Bool}

law stateful_with_tools:
  {K.route_tools(False{}, True{}) == True{} : Bool}
law stateful_no_tools:
  {K.route_tools(False{}, False{}) == False{} : Bool}
law ephemeral_no_routing:
  for has_tools: Bool
  {K.route_tools(True{}, has_tools) == False{} : Bool}
