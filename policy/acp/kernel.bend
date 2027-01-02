import Base

# Join two Vibe events before the shared route/claim gates. A missing,
# ambiguous or already consumed event never authorizes a delivery.
def correlate(bound: Bool, known: Bool, host: Bool, exact: Bool) -> Bool:
  bound && (known && (host && exact))

# JSON-RPC IDs are local to the issued MCP session, not the ACP process.
def fresh(scoped: Bool, issued: Bool, unused: Bool) -> Bool:
  match scoped:
    case True{}:
      issued && unused
    case False{}:
      unused

def rebuild(edited: Bool, timed_out: Bool) -> Bool:
  edited || timed_out

# A stateless sidecar request never registers MCP tools.
def admit_ephemeral(ephemeral: Bool, has_tools: Bool) -> Bool:
  Bool.not(ephemeral && has_tools)

# Reuse the warm ACP process only for another clean, tool-free sidecar session.
def keep_sidecar(ephemeral: Bool, next_ephemeral: Bool, clean: Bool, next_has_tools: Bool) -> Bool:
  ephemeral && (next_ephemeral && (clean && Bool.not(next_has_tools)))

# Only stateful sessions with declared Freehand tools get MCP routing instructions.
def route_tools(ephemeral: Bool, has_tools: Bool) -> Bool:
  Bool.not(ephemeral) && has_tools
