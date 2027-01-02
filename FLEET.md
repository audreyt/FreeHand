# Freehand CLI: fleet branch

`main` is reserved for upstream. `fleet` carries reviewed ports of open pull requests and local fleet integrations,
replayed cleanly on top of the latest upstream release. The package reports 0.2.3, so use the Git commit and wheel
SHA-256, not `freehand --version`, to identify an installation.

| Source | Pinned upstream commit | Local port |
| --- | --- | --- |
| [Freehand 0.2.3](https://github.com/microsoft/FreeHand/commit/01321329faf55932bd7d8516ee318726c5841cdd) | `01321329faf55932bd7d8516ee318726c5841cdd` | base (includes merged [#1401](https://github.com/microsoft/FreeHand/pull/1401), [#1499](https://github.com/microsoft/FreeHand/pull/1499), [#1500](https://github.com/microsoft/FreeHand/pull/1500), [#373](https://github.com/microsoft/FreeHand/pull/373), [#1565](https://github.com/microsoft/FreeHand/pull/1565), [#1537](https://github.com/microsoft/FreeHand/pull/1537)) |
| [Async Bash #607](https://github.com/microsoft/FreeHand/pull/607) | `b9285a81163f0e3abbf17dfe76d9caf093de8068` | `205ae27` |
| [Background model picker follow-up](https://github.com/vbp1/FreeHand/pull/1) | `5de01f846937` | `3f1c5b8` (runtime), `b0588a8` (terminal tests) |
| [Antigravity #1277](https://github.com/microsoft/FreeHand/pull/1277) & follow-up | `df499f51b88c82d3e89d33b15d390f109b610789` | `51ffc5c`, `4fe3c79`, `caffbbe`, `ce2d308`, `2a281d8`, `91e00bc` |
| [Claude Agent #935](https://github.com/microsoft/FreeHand/pull/935) & Mythos discovery | `aaab36440100c4ec1e67737b37054c1870bf9b2c` | `16143b3`, `cf2ff6d`, `a52570d`, `db20fbc` (`#1401` price rows dropped — now upstream) |
| [Mistral Vibe ACP](docs/mistral-vibe.md) | local integration, official `vibe-acp 3.2.9` | `40efe40`, `eab5570` |
| [Snapshot budget policy](policy/snapshots/kernel.bend) | local fix, proved Bend kernel and lock release | `645f675`, `18fcda8`, `a4530a0`, `3446086` |
| [OSC 7577 program resume #1050](https://github.com/microsoft/FreeHand/pull/1050) | `824b474` | `2f7a790`, `4be663b`, `02030e3`, `7e477d6` ([Rex configuration](docs/config.md)) |
| [Public Grok batches](docs/grok-public.md) | isolated Grok ACP dialect | `9968865` |
| Shared ACP sidecars for `/btw` & suggestions | warm stateless sidecar layered on upstream `#1499` & `#1500` | `2286625` |
| [Claude side questions](docs/claude-agent.md) | [Policy](policy/claude_side/kernel.bend) for `#935` | `4612ca7` |
| [Venice E2EE near-v4](docs/venice-e2ee.md) | isolated provider with attested sealing & receipt gating | `cc66d26` |
| Session goals & sidecar completion audit | `policy/goals/kernel.bend`, ConnorBaker `48b6bf55b8`, single-call review & suggestion reuse | `0bd4edf`, `cef3232`, `3f03f4f` |
| [Goal timelines](docs/goal-timeline.md) | weighted task trees, per-check receipts & a single final audit | `9da0ce9` |

## Release replay onto 0.2.3 (2027-01-02, before timeline rollout)

- Base moved from `aa9bb69` to the v0.2.3 tag. All 34 fleet commits replayed in order without conflicts; no port
  had merged upstream, and every ported pull request head still matches its pin above.
- Code `f43e7241c13f3ff330c560e3034c0a4a210aac3a`, tree `e0e98198bf07a2e293779303af7af0f878aa9031`.
- Checks (Linux sandbox): `pyflakes` clean; core suite 3,918 passed, 20 skipped, 1 failed
  (`test_install_runs_the_fixed_npm_command_only_when_confirmed`, which also fails there on clean v0.2.2).
  Wheel build passed. Live provider, browser and host checks were skipped.
- This replay alone was not deployed. Earlier builds refer to the previous history, preserved at
  `archive/fleet-0.2.2-9788645`. The rollout below includes the six client-only Vibe/ACP files.

## Upstream reconciliation notes (2027-01-02)

- Dropped superseded local ports now merged upstream: `#1401` (Mythos 5.2 pricing/window rows), `#1499` (streaming
  `/btw` with side panel, Claude prompt-cache protection, `request_extra`), and `#1500` (prompt-cache-verified
  next-message suggestions via `promptcache.py` and unified `next_question` setting).
- HTTP providers (`openai-responses`, `openai-chat`, `anthropic`) now use upstream `#1500`'s `promptcache.Warm` /
  `CachedOnly` guard and automatic stop on cache miss or two wasted requests. Shared ACP providers (`antigravity`,
  `mistral-vibe`) retain the warm stateless sidecar (`ephemeral=True`, empty `mcpServers`, Bend-proved `policy/acp/`).
- `ui.py` and `control.py` pass `keep_background=True` and `goal=` only when active so upstream `#373` / `#1565`
  send-now flows and hooks remain fully compatible.

## Session goals

Start explicitly with `/goal <objective>`; inspect the [task timeline](docs/goal-timeline.md) with `/goal`,
stop with `/goal pause`, and resume with
`/goal resume`. New goals have no implicit step limit; resumes preserve saved limits.
The runtime uses `runtime/goal_policy.py` generated from
`policy/goals/kernel.bend` (b2r Python emitter `b297a2a`). Goal completion requires one tool-free sidecar verdict with
cited receipts; the optional next-message suggestion reuses that reply when `next_question` is enabled. Worker token
totals remain distinct from lead limits. A wheel built for the installed client-only Vibe profile must preserve those
six client-only files; a source-only wheel is not its replacement.

## Run without changing the default connection

[Public Grok batches](docs/grok-public.md) use `freehand grok-public` on supported Linux hosts only.
This is a standalone shared-ACP text pipe, deliberately unavailable to general agents and fallback routes.

```sh
freehand models --provider antigravity
freehand --provider antigravity --model gemini-4-neon --effort low
freehand models --provider claude-agent
freehand --provider claude-agent --model opus
freehand models --provider mistral-vibe
```

[Antigravity](docs/antigravity.md) uses `agy acp` and a standalone generated Python module. [Claude Agent](docs/claude-agent.md)
uses the `claude-agent` extra, preferring the installed Claude Code CLI. If none is on PATH, only its worker sees
the SDK-bundled CLI. The user signs in separately on each host. Do not copy a login, provider configuration or
project data between installations. `anthropic` remains the separate API-key provider.

[Mistral Vibe](docs/mistral-vibe.md) uses a separate `mistral-vibe==3.2.9` environment. Install `vibe-acp` on
PATH and use `vibe-acp --setup` on each host that needs sign-in.

## Current build — goal field compatibility on 0.2.3 (2027-01-02)

- Source `7428cd6a789c9ee2892b8e99a22465cf551cb4c5`, tree `e3e1779b5b94594235a6bf13a122afabb0a434dd`.
  Wheel SHA-256 `a638db9c1b8ccfd2ecf9a2a87323fcbf48d41365ae092c07bd45bf637e8204ea`.
  Same six client-only files as the timeline build. No provider settings or credentials changed.
- [Goal tool compatibility](docs/goal-timeline.md): accept provider-populated optional fields without weakening
  receipt or definition checks. Terminal and web distinguish accepted goal calls from rejections. A synthetic
  session stalled under the previous wheel and completed under this one; the old reader could read the new plan.
- b2r `b297a2a` AnTT release: 107 core laws, 29 mutants rejected and 124 native/Wasm/Rust/Python cases matched.
  Pro: Python 3.9 isolated import and pyflakes passed, 38 selected browser tests passed. One idle eviction
  assertion failed on the first core run. All 46 Git tests passed separately and the unchanged full rerun had
  3,974 passes and 20 platform or optional dependency skips. No test or timeout was changed to obtain the rerun.
- Max, Min, Pro, Air, MSI, DGX and Jun verified `fields-e3e1779-a638db9c` and Claude Agent SDK `0.2.201`,
  including invalid update rejection, dense fields, stalled-goal recovery, providers and 13 transport checks.
  Relaunch existing processes to use the fix. Rollback (exercised on Min):
  `bash ~/.local/share/freehand-fleet/fields-e3e1779-a638db9c/activate.sh rollback`.
  Retain prior environments for rollback and linked Vibe and Venice runtimes.

## Earlier build — goal timelines on 0.2.3 (2027-01-02)

- Source `9da0ce913b426242ccb20cb167d556f0bad1ce62`, tree `b8c7004e0ad1dd18e905eb47d3508877f594711d`.
  Wheel SHA-256 `e0934fa98f362e327d94cb4a6511182f14063fa168ea61c74807cc673fe8aa6b`.
  All 138 package files verified: 132 from source plus the same six client-only Vibe/ACP files from `3574f7a5`.
- Pro: `pyflakes` clean, isolated Python 3.9 runtime import passed, 3,947 core passes, 20 platform or optional
  dependency skips, 37 selected sandboxed browser passes. The npm confirmation test noted above passed here.
  The unchanged goal policy and generated module match the AnTT release check (81 laws, 20 rejected mutants,
  96 native/Wasm/Rust/Python comparison cases). These laws cover the Bend policy, not the Python host.
- Max, Min, Pro, Air, MSI, DGX and Jun launched `timeline-9da0ce9-e0934fa9` with Claude Agent SDK `0.2.201`.
  Each passed dependency, installed-byte, provider, offline `/btw` and suggestion, 13 transport and timeline checks.
  A partial verdict stopped at 75%, restart rejected stale evidence and a fully cited review finished at 100%.
  No provider settings changed. Relaunch to pick up the new code; do not edit timeline goals from an old process.
- Per-host rollback: `bash ~/.local/share/freehand-fleet/timeline-9da0ce9-e0934fa9/activate.sh rollback`.
  Each `previous` points to `claude-4b31004-3574f7a5`. Min verified wrong-state refusal, rollback and reactivation.
  Keep the earlier environments: the Vibe and Venice runtimes are linked, not copied.

## Previous build — Claude Code side questions (2027-01-02)

- Source `4b3100462162ea32b8eece46d882a50b331e25dd`, tree `9ae626ff2f8682c82fa7da2a9190787c6091302b`.
  Wheel SHA-256 `3574f7a5253512e264ea376e6e0c729d32b159918753dd3ebecb15825cf7ece9`.
  All 128 package files verified: 122 from source plus the same six client-only Vibe/ACP files from `a4bc2a86`.
- Max, Min, Pro, Air, MSI, DGX and Jun launched `claude-4b31004-3574f7a5` with Claude Agent SDK `0.2.201`.
  All seven passed dependency, installed-byte, provider, offline goal and 13 transport checks. An offline SDK peer
  exercised native `/btw`, a cached suggestion, an unchanged transcript and a separate replay after editing on
  each installed build. A single live subscription was used for development checks, not for the seven-host rollout.
  No provider settings changed. Existing processes keep their code until relaunched.
- Roll back on the affected host with `bash ~/.local/share/freehand-fleet/claude-4b31004-3574f7a5/activate.sh rollback`.
  Each `previous` points to `rex-684e02b-a4bc2a86`. Min verified a wrong-state refusal, rollback and reactivation.

## Previous build — Rex program resume (2027-01-02)

- Source `684e02b91452ccf9c5dd2108703e3c949220504c`, tree `531c59018993390856fff81c761ff82b26c77a81`.
  Wheel SHA-256 `a4bc2a86e5fb107e107024fd34aa1d401a2176d56998f3785acadb1bcb697738`.
  Verified all 127 package files: 121 source files plus the six client-only Vibe/ACP files from `9b72bdf1`.
- Max, Min, Pro, Air, MSI, DGX and Jun passed the installation, provider, offline goal and 13 transport checks.
  Each live Rex server reloaded its existing configuration with the `freehand --resume <name>` rule added.
  On each host, an offline session reported the exact ID and directory as chosen and trusted. `/quit` cleared it.
  Only the isolated test server was restarted. Existing Freehand processes keep their old code until relaunched.
  The rule does not trust extra flags, and restoring a session does not submit a turn.
- Rollback: `bash ~/.local/share/freehand-fleet/rex-684e02b-a4bc2a86/activate.sh rollback` on the affected host
  restores `reconciled-3ba0b28-9b72bdf1`. The same directory contains `init.previous` and `init.next`.
  To undo the rule, remove only the added entry from `~/.config/rex/init.lua`, then `rex config check && rex config reload`.

## Previous build — upstream reconciliation (2027-01-02)

- Upstream base: `aa9bb6950bb522799d1bdce11ca6509df4785860` (`microsoft/FreeHand` `main`, through `#1571`).
- Runtime commit `3ba0b28ed0570f2bac6f0833f5d5da548f59e09f`, source tree `534f68aa1d1a1ac50fd6c76efc3fc08431b2c56b`,
  installed on Max, Min, Pro, Air, MSI, DGX and Jun.
- Wheel SHA-256: `9b72bdf1f189f58cca71ba1a689ce03b1deda82fcce15edc73513922f835a86d`. All seven launchers were
  checked after switching; each retains `review-9d6fc84-90dad0f2` as its `previous` rollback target.
- This wheel preserves the six client-only Vibe/ACP files from the verified fleet profile (`5123eed0` /
  `review-9d6fc84-90dad0f2`): `acp_binding.py`, `acp_bridge.py`, `acp_vibe.py`, `vibe_bridge.py`, `runtime/vibe.py`
  and `runtime/vibe_profile.py` under `freehand/`. All 126 installed package files were compared against the two
  identified inputs (6 overlay + 120 reconciled source files). Do not replace this archive with a source-only wheel.
- Verification: `pyflakes` clean; Python 3.9 stdlib-only runtime import check passed; core suite on Pro (6 shards):
  **3,827 passed, 20 skipped, 0 failed**; targeted real-browser tests on Pro with sandboxed Chromium (`test_web_suggestions.py`
  and goal/`/btw`/send-now flows in `test_web_e2e.py`): **20 passed, 0 failed**; all 7 hosts passed `check-wheel.py`
  (wheel byte match, client-only Vibe profile, all 4 fleet providers, `promptcache.Warm`/`btw.Question`, offline goal
  start/budget stop/ordinary message/resume/sidecar review + suggestion reuse) and `venice/bun --no-env-file check.mjs`
  (`PASS 13 SDK/transport paths`). No live paid inference was run.
- Roll back **on the affected host**:
  `bash ~/.local/share/freehand-fleet/reconciled-3ba0b28-9b72bdf1/activate.sh rollback`.
  This does not rewrite a session or stop an already running process.

## Previous build — goal sidecar review (2027-01-02)

- Deployed directory `review-9d6fc84-90dad0f2` (retained as `previous` on all 7 hosts).
- Preceded by `goals-422ed6f7-78622134` (wheel `7862213483c374f1b3834584f265b714ab60ad07b821772ad0514449ea38ef24`)
  and `e4df841-68339cea` (wheel `68339cea803d58660efd5e13891706f0028a42ecbe10db832ee266242e674445`).

## Update and verify

1. Fetch upstream `main` and `refs/pull/<number>/head` into local review refs. Compare each head to the pin
   above. Start a candidate from upstream `main` (or the next upstream release). Drop ports already merged there.
   Replay the remaining ports in commit order, not as a blind merge of the PR heads. Check both CLI and TUI login
   routes, provider conversion, error redaction, SDK environment isolation and callback delivery.
2. In a clean checkout, run the commands below. Keep the lockfile and record any skipped tests. Run a live
   background command that writes a marker, then check the completion notification and exactly one execution.
   Also check a malformed headless tool call followed by a corrected call, and a transcript edit during a tool call.
3. Install the same wheel (with the six client-only Vibe/ACP files preserved) into new, per-version virtual
   environments alongside the old ones. Preserve the old launcher target as `previous` in each deployment directory.
   Verify the archive hashes and `pip check` before switching the launcher. To roll back, atomically point the
   launcher back at the target of `previous`. Do not remove an environment in use by a running session. Update
   these pins when promoting a new build.

```sh
uv sync --locked --extra dev --extra claude-agent
uv run --no-sync pyflakes src tests .github/scripts
uv run --no-sync python .github/scripts/ci.py parallel --shards 3 -- uv run --no-sync pytest -q --suite=core
uv build --wheel
uv export --locked --no-dev --extra claude-agent --no-emit-project -o dist/requirements.txt
```
