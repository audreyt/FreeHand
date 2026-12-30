# Google Antigravity (experimental)

This experimental terminal provider uses the installed Google Antigravity CLI (`agy acp`) over the Agent Client
Protocol (ACP) with Freehand-owned MCP tools. It is separate from the Gemini API key and Vertex AI providers and
requires no extra Python packages. Results are not directly comparable with Freehand’s API benchmarks.

Install Google Antigravity CLI (`agy`) 1.6.4 or newer and sign in through `agy`:

```sh
agy login
freehand login antigravity
freehand models --provider antigravity
freehand check --provider antigravity --model gemini-4-neon
freehand --provider antigravity --model gemini-4-neon
```

`freehand login antigravity` verifies the existing `agy` login; add `--default` to select it for new sessions.
The terminal `/login` menu can also verify and select Google Antigravity. Freehand never asks for, reads, or stores
Google Antigravity credentials. Log out with `agy logout`.

`check` sends a short task and executes a shell tool in a temporary directory. It consumes Antigravity quota.
`/model` lists the models `agy acp` advertises and their reasoning effort levels. Available models and efforts
depend on your Antigravity account and CLI version.

Freehand runs the ACP adapter in a separate Python process. The adapter strips ambient `GEMINI_API_KEY`,
`GOOGLE_API_KEY`, and `GOOGLE_GENAI_USE_VERTEXAI` environment variables and rejects custom endpoints, API keys,
gateways, `request_extra` and user-specified `max_output_tokens`. The CLI does not enforce an output cap.
Freehand's internal compaction requests can still set a summary budget. Both `agy --version` and the ACP
`initialize` response must report a supported release before the bridge opens a session.

Freehand starts `agy acp --agent freehand` in a private temporary workspace. The local profile requests no
built-in tools (`tools: []`), disables customization inheritance and asks agy to exclude default components.
ACP does not disclose the assembled prompt or all internal tools. The profile is not the authorization boundary:
strict settings still deny native actions, with no blanket MCP approval. Freehand’s tools are exposed
over an authenticated loopback-only Streamable HTTP MCP server whose callbacks wait for results from Freehand; the
MCP server does not run shell commands. **Freehand still runs commands with your permissions**, as with other
providers.

Tool results, harness status notes, and follow-up messages reuse the warm ACP session while the transcript prefix,
tools, model, prompt, and effort match. The ten-minute idle timer pauses while Freehand owes a tool result.
A transcript edit, model change, or expired worker triggers replay as JSON lines in a user message, not native
message boundaries. The bridge appends a short routing note and the Freehand prompt. It defaults
`AGY_CLI_AUTO_COMPACT_OVERRIDE` to `99%` unless you set it. This delays but cannot disable agy's own compaction.
Inline PNG, JPEG, WebP, and GIF images are passed as ACP image blocks; remote image URLs are rejected. Freehand
still saves its own session history and traces.

## Tool delivery and turn boundaries

The bridge advertises `antigravity/alwaysLoad` for Freehand’s closed `bash` schema only. To test the lazy route
without changing your settings, start a new process:

```sh
FREEHAND_AGY_LAZY=1 freehand --provider antigravity --model gemini-4-neon
```

Both `call_mcp_tool` and direct `mcp_freehand_bash` requests need a fresh, session-bound `allow_once`.
When both ACP argument bags are present they must agree, including types and metadata. For eager Bash only,
agy can label the direct request `other` instead of `execute` and add a string `toolSummary` that it does not
send to MCP. The bridge removes only that extra field from the permission before binding. It never strips fields
from a delivery, or from permissions for tools that declare `toolSummary`. The command, `description`, `timeout_s`
and `background` must match exactly. A successful match consumes the grant and delivery ID before dispatch.

If an authorized call to a declared tool fails schema validation, Freehand records the call and its error,
counts the attempt and never runs it. A corrected call needs its own permission.

When a tool edits earlier history, the next model call starts a fresh ACP session with the edited transcript,
including the tool call and its result. Freehand does not re-execute that command. Unedited tool round trips
continue on the current session. There is no separate `context_apply` tool.

An explicit `max_tokens` stop with no unresolved permissions or deliveries reports `incomplete` with reason
`max_output_tokens`. Freehand’s own loop decides when to continue. Cancellation remains an interruption;
a settled single-prompt `refusal` reports `stopped_refusal` without retaining the partial answer. Mixed refusals,
missing or unknown stop reasons and `max_turn_requests` stop with an error rather than continuing.

## Regenerating the decision module

`src/freehand/agy_turn.py` is generated standalone Python 3.9 code. The [source and test vectors](../proofs/agy/)
extend the [companion turn kernel][turn].
Use a checkout of [b2r with Python support][b2r]
after `b2r setup` and `b2r setup:antt`. The stock 0.7.0 CLI does not have this backend. From the Freehand root:

```sh
b2r --structural --python --read-back --require-core --kernel proofs/agy/kernel.bend --out out/agy
cmp out/agy/python/kernel.py src/freehand/agy_turn.py
b2r verify proofs/agy/kernel.bend --proof antt --require-core --mutations proofs/agy/mutants \
  --compare native,wasm,rust,python --workers 3 --release --receipt out/agy-receipt.json
b2r --structural --python --read-back --require-core --kernel policy/agy/kernel.bend --out out/agy-policy
cmp out/agy-policy/python/kernel.py src/freehand/runtime/agy_policy.py
b2r verify policy/agy/kernel.bend --proof antt --require-core --mutations policy/agy/mutants \
  --compare native,wasm,rust,python --workers 3 --release --receipt out/agy-policy-receipt.json
```

Neither tool is used at runtime. The proofs concern the Bend functions, not the transport or generated Python.

[turn]: https://github.com/audreyt/senpi-antigravity-acp/tree/0b2ce088d1582e211bc87fe4dbf6d29d8d8456a2/turn
[b2r]: https://github.com/audreyt/bend2rattle/tree/0df6ebe779dad8a67a7754d0d6b596a41dd30b36
