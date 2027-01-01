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
is passed as initial text, not as a replacement for Vibe's system instructions. The model reaches
Freehand's `bash` through `run_typescript` and HTTP MCP, not through Vibe's native `bash`. The Vibe dialect
correlates a tool event with the later permission request by session and tool call ID. It
accepts only a one-time request for a named `mcp_freehand` tool; MCP delivery must match
its arguments. The same RPC number can legitimately occur on two MCP sessions. No Vibe
permission request for a native tool is approved. This is **not a sandbox for Vibe**:
its built-ins may still be listed and its own profile and local execution policies apply.
Use a trusted CLI and profile. Usage and cost reporting depend on the provider.

## Tool handoffs and transcript edits

An ordinary tool result goes back to the same prompt. When the transcript changes, Freehand instead
retires the prompt and sends the edited snapshot, including the completed call and its result, to a new
session. This sends history as ACP prompt content; it does not dispatch the historical calls. The adapter
also disables Vibe's background title generation, which can otherwise send old text after cancellation.

Vibe 3.2.9 limits each `run_typescript` program to 60 seconds. That is not the timeout on Freehand's
command. To keep Vibe from reporting a timeout while Freehand is still running the command, the adapter
retires a prompt if a tool handoff is outstanding at or after 50 seconds from prompt start. It waits for
Freehand's result and resumes from the transcript as above. A terminal tool update before the handoff
finishes also prevents reuse. ACP does not expose the start of the enclosing program, so even a short
command late in a prompt can cause a restart. The rest of that Vibe program, including any queued but
undispatched effects, does not resume. This does not lift Vibe's limit or prevent a model from explicitly
requesting the same command again.

Run `pytest tests/test_mistral_vibe.py` for offline transport, permission, replay and control checks.

## Decision core

`policy/acp/kernel.bend` owns event correlation, delivery freshness, prompt reuse and cancellation
rebuild. Regenerate `src/freehand/acp_binding.py` using `audreyt/bend2rattle` at `0df6ebe`:

```sh
b2r verify policy/acp/kernel.bend --proof antt --require-core --mutations policy/acp/mutants --compare native,wasm,rust,python --release --receipt /tmp/vibe-proof.json
b2r --structural --python --read-back --require-core --kernel policy/acp/kernel.bend --out /tmp/vibe-generated
cmp /tmp/vibe-generated/python/kernel.py src/freehand/acp_binding.py
```

Repeat for `policy/acp/turn/kernel.bend`, `policy/acp/turn/mutants` and `src/freehand/acp_turn.py`
for the common turn gates. The AnTT laws apply to the Bend functions. Cross-target comparisons test execution, not
the soundness of the emitter or the Python I/O boundary.
