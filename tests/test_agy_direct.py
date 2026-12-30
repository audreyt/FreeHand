# not Bend: pytest drives Freehand's ACP launcher and MCP wire contract offline.
import asyncio
import json
from pathlib import Path
import urllib.request

import pytest

from freehand import acp_bridge as bridge, vibe_bridge
from freehand.runtime.agent import tool_specs


def direct(args, kind="other", name="bash"):
    return {"sessionId": "s", "options": [{"optionId": "one", "kind": "allow_once"}],
            "toolCall": {"toolCallId": "c", "name": "mcp_freehand_" + name, "kind": kind,
                         "args": args, "rawInput": dict(args)}}


def make_server(specs=None):
    server = bridge.FreehandMCPServer(asyncio.get_running_loop(), specs or tool_specs(interactive=False))
    server.begin_turn("s")
    return server


@pytest.mark.parametrize("kind", ["other", "execute"])
@pytest.mark.parametrize("interactive", [False, True])
def test_direct_bash_binds_the_actual_delivery(monkeypatch, kind, interactive):
    monkeypatch.delenv("FREEHAND_AGY_LAZY", raising=False)

    async def run():
        server = make_server(tool_specs(interactive=interactive))
        args = {"command": "pwd", "background": True, "timeout_s": 10}
        if interactive:
            args["description"] = "Show working directory"
        params = direct(dict(args, toolSummary="List workspace"), kind)
        assert server.grant(params) == "one"
        assert server.grant(params) is None
        for bad in [dict(args, command="ls"), dict(args, background=1), dict(args, timeout_s=12),
                    dict(args, toolSummary="List workspace"), dict(args, description="changed")]:
            assert server.enqueue(1, "bash", bad) is None
        result = server.enqueue(1, "bash", dict(reversed(args.items())))
        assert result is not None
        cid, name, actual, future = await asyncio.wait_for(server.pending.get(), 1)
        assert (cid, name, actual) == ("c", "bash", args)
        assert result is future
        future.set_result("result")
        assert server.enqueue(2, "bash", args) is None
        assert server.finish_turn(True)
    asyncio.run(run())


def test_unsupported_or_inconsistent_direct_metadata(monkeypatch):
    monkeypatch.delenv("FREEHAND_AGY_LAZY", raising=False)

    async def run():
        server = make_server()
        for summary in [True, None, 3, ["ok"], {"command": "pwd"}]:
            assert server.grant(direct({"command": "pwd", "toolSummary": summary})) is None
        for field in ["command", "toolSummary"]:
            params = direct({"command": "pwd", "toolSummary": "summary"})
            params["toolCall"]["rawInput"][field] = "changed"
            assert server.grant(params) is None
        assert server.grant(direct({"command": "pwd"}, kind="unknown")) is None
        assert server.grant(direct({"command": "pwd"}, name="native")) is None
        assert server.grant(direct({"command": "pwd"})) == "one"
        assert server.enqueue(1, "bash", {"command": "pwd"}) is not None
        server.close()
    asyncio.run(run())


@pytest.mark.parametrize("mode", ["default", "lazy", "declared", "other", "open", "vibe"])
def test_only_closed_bash_reserves_summary(monkeypatch, mode):
    monkeypatch.setenv("FREEHAND_AGY_LAZY", "1" if mode == "lazy" else "0")

    async def run():
        spec, = tool_specs(interactive=False)
        if mode == "declared":
            spec["parameters"]["properties"]["toolSummary"] = {"type": "string"}
        if mode == "open":
            del spec["parameters"]["additionalProperties"]
        if mode == "other":
            spec["name"] = "other"
        if mode == "vibe":
            server = vibe_bridge.Tools(asyncio.get_running_loop(), [spec])
            server.begin_turn("s")
        else:
            server = make_server([spec])
        server.start()
        try:
            req = urllib.request.Request(server.url, b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}',
                                         {"Authorization": "Bearer " + server.token})
            with urllib.request.urlopen(req, timeout=3) as res:
                tool, = json.load(res)["result"]["tools"]
            eager = mode == "default"
            assert tool.get("_meta") == ({"antigravity/alwaysLoad": True} if eager else None)
            assert tool["inputSchema"] == spec["parameters"]
            args = {"command": "pwd", "toolSummary": "actual"}
            assert server.grant(direct(args, name=spec["name"])) == ("one" if eager else None)
            if mode == "vibe":
                # Even a valid-looking agy request must not stand in for a Vibe tool event.
                assert server.grant(direct(args, kind="execute")) is None
            elif not eager:
                assert server.grant(direct(args, kind="execute", name=spec["name"])) == "one"
                assert server.enqueue(1, spec["name"], {"command": "pwd"}) is None
                if mode in ("declared", "open"):
                    assert server.enqueue(1, spec["name"], args) is not None
        finally:
            server.close()
    asyncio.run(run())


def test_profile_is_local_selected_and_not_a_permission_grant(monkeypatch, tmp_path):
    async def spawn(*argv, cwd, **kwargs):
        assert argv[argv.index("--agent") + 1] == "freehand"
        assert "--include-default-customizations=false" in argv
        assert "--dangerously-skip-permissions" not in argv
        profile = Path(cwd) / ".agents/agents/freehand/agent.md"
        lines = set(profile.read_text().splitlines())
        assert {"name: freehand", "mainAgent: true", "subagent: false", "tools: []", "inheritCustomizations: false",
                "excludeDefaultComponents: true", 'commandExecutionPolicy: "off"'} <= lines
        settings = Path.home() / ".gemini/antigravity-cli" / bridge.CLI_DIR_NAME / "settings.json"
        config = json.loads(settings.read_text())
        assert config["permissions"]["allow"] == [] and config["toolPermission"] == "strict"
        assert "run_command(*)" in config["permissions"]["deny"]
        raise OSError("stubbed ACP launch")

    async def run():
        acp = bridge.ACPClient("unused", str(tmp_path), {"bash"}, asyncio.get_running_loop())
        with pytest.raises(OSError, match="stubbed ACP launch"):
            await acp.start()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    asyncio.run(run())


def test_published_vectors_match_imported_kernel():
    path = Path(__file__).resolve().parents[1] / "proofs" / "agy" / "cases.json"
    for row in json.loads(path.read_text(encoding="utf-8")):
        actual = bridge.turn.FUNCTIONS[row["fn"]](*row["args"])
        assert type(actual) is type(row["expected"]) and actual == row["expected"], row


def test_permission_adapter_obeys_direct_decision(monkeypatch):
    async def run():
        server = make_server()
        request = direct({"command": "true", "toolSummary": "noop"})
        real = bridge.turn.direct
        monkeypatch.setattr(bridge.turn, "direct", lambda *args: 0)
        assert server.grant(request) is None
        monkeypatch.setattr(bridge.turn, "direct", real)
        assert server.grant(request) == "one"
        server.close()
    monkeypatch.delenv("FREEHAND_AGY_LAZY", raising=False)
    asyncio.run(run())
