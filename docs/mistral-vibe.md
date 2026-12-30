# Mistral Vibe via ACP (experimental, terminal)

Use the official `vibe-acp` executable (tested with `mistral-vibe==3.2.9`, Python 3.12).
Freehand itself has no new runtime dependency. It looks for an absolute `FREEHAND_VIBE_BIN`
override, then `~/.local/bin/vibe-acp`, then `vibe-acp` on PATH.

```sh
vibe-acp --setup                     # interactive, once if Vibe needs it
freehand login mistral-vibe          # verify without changing defaults
freehand models --provider mistral-vibe
freehand --provider mistral-vibe     # auto: keep the live Vibe model
```

Use `--model ALIAS` with an alias from the live list. Use `--effort` for models exposing
thinking levels; `none` maps to `off`. The interactive `/login` option or
`freehand login mistral-vibe --default` switches new sessions to Vibe. An active desktop app does not imply
a signed-in Vibe CLI. Do not supply API keys, gateways or extra request fields to Freehand.
Vibe manages its own profile, including any configured backends and their billing.

Freehand launches Vibe in a temporary directory and requires ask mode. The Freehand prompt
is passed as initial text. Freehand exposes its tools through HTTP MCP. The Vibe dialect
correlates a tool event with the later permission request by session and tool call ID. It
accepts only a one-time request for a named `mcp_freehand` tool; MCP delivery must match
its arguments. The same RPC number can legitimately occur on two MCP sessions. No Vibe
permission request for a native tool is approved. This is **not a sandbox for Vibe**:
its built-ins may still be listed and its own profile and local execution policies apply.
Use a trusted CLI and profile. Usage and cost reporting depend on the provider.

The ACP transport, transcript handoff, background wakeups and cancellation are shared with
Antigravity. The CLI tests use local fixtures, not a paid subscription. Run
`pytest tests/test_mistral_vibe.py tests/test_antigravity.py` from the source tree.

## Decision core

`policy/acp/kernel.bend` owns event correlation, delivery freshness and cancellation
rebuild. Regenerate `src/freehand/acp_binding.py` using `audreyt/bend2rattle` at `0df6ebe`:

```sh
b2r verify policy/acp/kernel.bend --proof antt --require-core --mutations policy/acp/mutants --compare native,wasm,rust,python --release --receipt /tmp/vibe-proof.json
b2r --structural --python --read-back --require-core --kernel policy/acp/kernel.bend --out /tmp/vibe-generated
cmp /tmp/vibe-generated/python/kernel.py src/freehand/acp_binding.py
```

The AnTT laws apply to the Bend functions. Cross-target comparisons test execution, not
the soundness of the emitter or the Python I/O boundary.
