# Grok: one reviewed public batch, no agent session

`freehand grok-public` is a Linux-only text pipe. **Assume the service can retain everything you submit.**
Only use published text or briefs consisting entirely of public facts. Review every item yourself, including the
instructions. No drafts, private code, mail, recordings, project context, credentials or embargoed material.
The digest binds a review to bytes; it does **not** check that the bytes are public.

```sh
freehand grok-public models
# Prepare and inspect this JSON separately. The only two fields are model and texts.
printf '%s\n' '{"model":"grok-4.7","texts":["What is one plus two?","What is three plus four?"]}' > public.json
freehand grok-public review < public.json
# After checking the actual file and model, replace HEX with the digest displayed by review.
freehand grok-public run --reviewed-sha256 HEX --jobs 2 < public.json > results.jsonl
```

- `review` is offline. `models` checks the existing subscription and reads the live ACP catalogue without a prompt.
  Use the exact ID. A newly announced model is unavailable until listed. No auto, alias or model substitution.
- UTF-8 input: at most 1 MiB total, 1–32 nonempty strings, each at most 32 KiB. The digest includes whitespace,
  newlines, order, model and instructions. Each row gets one fresh process, no conversation, memory or resume.
  The CLI renders the text as a numbered inline `text/plain` attachment. It is not a file path or URL to fetch.
- The default is one row at a time; `--jobs 2` or `3` runs fixed waves. A failed row stops subsequent waves.
  Active peers can finish. JSON lines preserve input order and start at row 1. Only `completed` has answer text.
  `not_sent` means no prompt was dispatched; `unconfirmed` means it may have run. Do not automatically repeat it.
  Missing rows after a kill or broken output pipe are unknown too. Exit 0 means all rows completed; 130 indicates
  interruption. Check the exit status and the number and identity of rows. Treat all answers as untrusted data.
- No generic `--provider`, worker, MCP, tool grants, fallback, automatic resend or publication. The normal agent
  entry point is deliberately **not** used. Never synthesize the digest from an unreviewed queue or a transcript.

## Isolation and verification

Requires `/usr/bin/bwrap`, unprivileged namespaces, the reviewed static `/usr/lib/grok-cli/grok` 1.0.106
(build SHA-256 pinned in `src/freehand/grok_public.py`), and an existing private, regular `~/.grok/auth.json`
for the CLI's SuperGrok subscription. The official binary consumes the read-only mount directly; Freehand does not
read the file contents. No login, token refresh writeback, API key, account transfer or billable backend is set up.
A failed check stops. The CLI can use the network, DNS and CA bundle. Its only writable state is temporary.
It receives a blank workspace, synthetic hostname and fixed environment. This does not attest to server retention,
server-side routing or quota. A public answer is not an authorization or an acceptance receipt.

`ACPClient` supplies framing, cancellation and process shutdown. The public dialect uses a separate startup path,
validates the model twice before the prompt, rejects tools and checks the final model and session. `tools: []` alone
inherits built-ins. The explicit single known tool is also denied, MCP discovery and invocation are denied separately,
and default injection is off. A plain ACP Text prompt would additionally generate a session title, so only embedded
literal text is used. Do not change the build pin without inspecting actual assembly again. On a supported Linux host:

```sh
uv run --no-sync pytest -q tests/test_grok_public.py
MEASURE_GROK_OFFLINE=1 uv run --no-sync pytest -q tests/test_grok_public.py -k network_namespace
```

The second test sends synthetic frames through the installed Grok binary to a loopback fixture in an isolated
network namespace, with no user home or credentials. It checks the entire request, including absence of extra tools
and title requests. It is not a trace of the hosted service. To regenerate the policy use the Python-enabled b2r
checkout documented in [Antigravity](antigravity.md#regenerating-the-decision-module):

```sh
b2r verify policy/grok/kernel.bend --proof antt --require-core --mutations policy/grok/mutants \
  --compare native,wasm,rust,python --workers 3 --release --receipt /tmp/grok-release.json
b2r --structural --python --read-back --require-core --kernel policy/grok/kernel.bend --out out/grok
cmp out/grok/python/kernel.py src/freehand/grok_gate.py
```
