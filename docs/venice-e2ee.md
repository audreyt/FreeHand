# Venice E2EE (fleet only)

```
freehand models --provider venice-e2ee
freehand --provider venice-e2ee --model e2ee-qwen3-6-35b-a3b
```

No change to the default service. The public list does not require credentials. To run, use the local
`VENICE_API_KEY` environment variable or the saved key under that name. The connection preset is a
separate provider, not an OpenAI-compatible base URL. The `.invalid` address is intentional. No custom
route, transcript conversion, cross-provider fallback, suggestions or `/btw`. Start a new session.

The helper in `venice/` talks only to the fixed Venice API and SDK evidence services. Every turn checks
for near-v4 and function calling, verifies a fresh nonce with gateway and worker evidence, requires
UpToDate TCB and verified GPU evidence, then seals the entire chat body with the NEAR SDK. HTTP 421
`e2ee_attestation_stale` gets one fresh attestation and reseal. A worker key echo is optional but must
match if present. SSE is buffered: no text or tool call before authenticated decryption, end of stream,
a single completion ID, and a `provider_tee` Ed25519 receipt for the actual request and response bytes.
A gateway-only receipt is insufficient. The SDK checks the signature against the attested signer.

This is not a pinned measurement allowlist or proof of what model weights ran. Routing, timing, billed
usage and padded sizes remain observable. Freehand transcripts, local files, tool traffic and the endpoint
host are outside E2EE. The Bash invocation removes `VENICE_API_KEY` from its initial environment; this
is not a sandbox. A shell startup file could set it again. Never put credentials in prompts.

## Rebuild and test

The Python wheel needs its matching sibling `venice/` directory beside the venv. Copy the bridge sources
and lockfile from this tree. From the repository root with b2r 0.7.0 and the fleet Bend toolchain:

```
b2r verify policy/venice/kernel.bend --proof antt --require-core --mutations policy/venice/mutants \
  --compare native,wasm,rust --workers 3 --release --receipt /tmp/venice-release.json
b2r --structural --wasm --read-back --require-core --kernel policy/venice/kernel.bend --out out/venice
mkdir -p venice/gate
cp out/venice/wasm/{index.js,index.wasm,host.js,batch.js} venice/gate/
cd venice
vp install --frozen-lockfile --ignore-scripts
vp run check
vp run probe
```

Resolve `vp run runtime` with the pinned Bun bin directory on PATH. Symlink that absolute native
executable as `venice/bun`. The deployment wrapper verifies the assembled artifacts, retains the prior
Vibe install and records `previous`. Keep that previous release. Roll back the CLI link with
`bash ~/.local/share/freehand-fleet/venice-5123eed0/release.sh rollback` on the target host.

`check` uses synthetic HTTP/attestation and decryption fixtures, with real SDK sealing and receipt
verification. `probe` verifies public evidence and seals a test message locally; neither bills a completion.
See [Venice migration](https://docs.venice.ai/guides/features/e2ee-migration).
