# not Bend: drive the Python bridge, its stdio process, and generated gate with recorded ACP event shapes.
import asyncio
import json
from pathlib import Path
import sys
import os

import pytest

from acp_cases import STOPS, check_turn
from freehand import acp_binding, acp_bridge, cli, connections, session, ui, vibe_bridge
from freehand.runtime import providers, vibe


ARGS = {'command': 'printf TEST', 'background': True}
EVENT = {'sessionUpdate': 'tool_call', 'status': 'in_progress', 'toolCallId': 'c',
         '_meta': {'effect_kind': 'tool', 'tool_name': 'mcp_freehand.bash'}, 'rawInput': ARGS}
PERM = {'sessionId': 's', 'toolCall': {'toolCallId': 'c'},
        'options': [{'kind': 'allow_once', 'optionId': 'once'}, {'kind': 'allow_always', 'optionId': 'always'}]}


@pytest.fixture
def tools():
    loop = asyncio.new_event_loop()
    t = vibe_bridge.Tools(loop, [{'name': 'bash', 'parameters': {'properties': {
        'command': {'type': 'string'}, 'background': {'type': 'boolean'}}}}])
    t.begin_turn('s')
    t.scope = t.new_scope()
    yield t
    t.close()
    loop.close()


def test_generated_binding():
    rows = json.loads((Path(__file__).parents[1] / 'policy/acp/cases.json').read_text())
    assert len({(r['fn'], tuple(r['args'])) for r in rows}) == 28
    turn = json.loads((Path(__file__).parents[1] / 'policy/acp/turn/cases.json').read_text())
    assert len(turn) == 23
    for case in turn:
        assert acp_bridge.turn.FUNCTIONS[case['fn']](*case['args']) == case['expected']
    for row in rows:
        assert acp_binding.FUNCTIONS[row['fn']](*row['args']) is row['expected']


def test_vibe_permission_uses_the_preceding_event(tools):
    client = vibe_bridge.Client("", "", {"bash"}, tools.loop)
    client.mcp = tools
    client.observe(EVENT)
    assert client.decide_permission(PERM) == {"outcome": {"outcome": "selected", "optionId": "once"}}
    assert client.decide_permission(PERM) == {"outcome": {"outcome": "cancelled"}}


def test_exact_once(tools):
    assert not tools.grant(PERM)
    tools.observe(EVENT)
    assert not tools.grant({**PERM, 'sessionId': 'wrong'})
    assert tools.grant(PERM) == 'once'
    assert not tools.grant(PERM)
    assert not tools.enqueue(1, 'bash', {**ARGS, 'background': False}, tools.scope)
    f = tools.enqueue(1, 'bash', ARGS, tools.scope)
    assert f and not tools.enqueue(2, 'bash', ARGS, tools.scope)
    f.set_result('ok')
    assert tools.finish_turn(True)
    tools.begin_turn('s')
    tools.observe(EVENT)
    assert not tools.grant(PERM)


@pytest.mark.parametrize('change', [
    {'_meta': {'effect_kind': 'tool', 'tool_name': 'bash'}},
    {'_meta': {'effect_kind': 'tool', 'tool_name': 'mcp_other.bash'}},
    {'_meta': {'effect_kind': 'tool', 'tool_name': 'mcp_freehand.not_exposed'}},
    {'_meta': {'effect_kind': 'file_system.bash', 'tool_name': 'mcp_freehand.bash'}},
    {'status': 'failed'}, {'rawInput': None}, {'sessionUpdate': 'tool_call_update'}])
def test_never_grant_other_effects(tools, change):
    tools.observe({**EVENT, **change})
    assert not tools.grant(PERM)
    assert not tools.enqueue(1, 'bash', ARGS, tools.scope)


def test_duplicate_and_abort(tools):
    tools.observe(EVENT)
    tools.observe(EVENT)
    assert not tools.grant(PERM)
    tools.abort()
    tools.begin_turn('s')
    tools.observe(EVENT)
    assert not tools.grant({**PERM, 'toolCall': {'toolCallId': 'c', 'rawInput': ARGS}})
    tools.abort()
    assert not tools.grant(PERM)
    tools.begin_turn('s')
    assert not tools.grant(PERM)


def test_terminal_before_delivery(tools):
    tools.observe(EVENT)
    assert tools.grant(PERM)
    tools.observe({**EVENT, 'sessionUpdate': 'tool_call_update', 'status': 'failed'})
    assert not tools.enqueue(1, 'bash', ARGS, tools.scope)


def test_vibe_controls():
    async def run():
        client = vibe_bridge.Client('', '', set(), asyncio.get_running_loop())
        model = {'id': 'model', 'currentValue': 'a', 'options': [{'value': 'a', '_meta': {'thinking_levels': ['off', 'low']}}]}
        mode = {'id': 'mode', 'currentValue': 'ask'}
        thinking = {'id': 'thinking', 'currentValue': 'off', 'options': [{'value': 'off'}, {'value': 'low'}]}
        controls = {'configOptions': [mode, model, thinking]}
        assert client.models(controls) == [{'slug': 'a', 'efforts': ['none', 'low']}]
        assert await client.configure(controls, {'model': 'auto', 'effort': 'none'}) == 'a'
        async def ignored(*args, **kwargs):
            return controls
        client.request = ignored
        with pytest.raises(acp_bridge.Problem, match='retain'):
            await client.configure(controls, {'model': 'a', 'effort': 'low'})
        mode['currentValue'] = 'auto-approve'
        with pytest.raises(acp_bridge.Problem, match='ask mode'):
            await client.configure(controls, {'model': 'auto'})
    asyncio.run(run())


@pytest.mark.skipif(os.name == "nt", reason="fixture executable uses a POSIX shebang")
def test_real_bridge_entry(tmp_path, monkeypatch, capsys):
    # Exercise the bridge executable, with no real credentials or network.
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('FREEHAND_HOME', str(tmp_path / 'fh'))
    monkeypatch.setenv('FREEHAND_VIBE_BIN', str(tmp_path / 'vibe-acp'))
    peer = tmp_path / 'vibe-acp'
    peer.write_text(f'#!{sys.executable}\n' + '''# not Bend: test-only stdio responder
import json,sys
for line in sys.stdin:
    msg=json.loads(line)
    assert len(sys.argv) == 1
    value='vibe-local'
    option={'id':'model','options':[{'value':value}]}
    print(json.dumps({'id':msg['id'],'result':{'sessionId':'s','configOptions':[option]}}),flush=True)
''')
    peer.chmod(0o700)
    assert vibe.models() == ['vibe-local']
    assert cli.login_vibe(False) == 0
    assert 'Mistral Vibe verified' in capsys.readouterr().out


def test_vibe_connection(monkeypatch):
    cfg = {'provider': 'mistral-vibe', 'model': 'auto'}
    assert session.DEFAULT_MODELS[cfg['provider']] == 'auto'
    assert providers.get(cfg['provider']).name == 'mistral-vibe'
    assert connections.label(cfg) == 'Mistral Vibe'
    assert vibe.valid(cfg)
    monkeypatch.setattr(vibe, 'models', lambda: ['local'])
    assert ui._fetch_models(cfg) == ['local']
    for key in ('api_key_env', 'gateway', 'api_base', 'request_extra'):
        assert not vibe.valid({**cfg, key: 'external'})
    monkeypatch.setenv('MISTRAL_API_KEY', 'not-a-key')
    monkeypatch.setenv('FREEHAND_VIBE_BIN', sys.executable)
    assert 'MISTRAL_API_KEY' not in vibe.Bridge().launch()[1]
    items = [{'role': 'user', 'content': 'hello'}]
    for name in ('openai-chat', 'anthropic', 'openai-responses'):
        assert providers.convert(providers.convert(items, cfg['provider'], name), name, cfg['provider']) == items


def test_cancel_timeout_forces_fresh_session(monkeypatch):
    async def run():
        loop = asyncio.get_running_loop()
        c = vibe_bridge.Client('', '', set(), loop)
        c.session_id = 's'
        ctrl = acp_bridge._Control()
        srv = vibe_bridge.Tools(loop, [], ctrl)
        active = loop.create_future()
        monkeypatch.setattr(c, 'start_request', lambda *args: (1, active))
        monkeypatch.setattr(c, 'cancel', lambda: None)
        async def timeout(pending, timeout):
            active.cancel()
            await pending
            raise asyncio.TimeoutError
        monkeypatch.setattr(asyncio, 'wait_for', timeout)
        loop.call_soon(ctrl.interrupted.set)
        try:
            _, result = await acp_bridge.query(c, {'items': [{'role': 'user', 'content': 'a'}]}, srv, 'a', control=ctrl)
            assert result is acp_bridge.INTERRUPTED
            assert acp_bridge.turn.boundary(True, c.edited, False, False) == 1
        finally:
            srv.close()
    asyncio.run(run())


def test_rpc_ids_are_local_to_each_issued_mcp_session(tools):
    tools.observe(EVENT)
    assert tools.grant(PERM)
    assert not tools.enqueue(3, 'bash', ARGS)
    assert not tools.enqueue(3, 'bash', ARGS, 'unknown')
    first = tools.enqueue(3, 'bash', ARGS, tools.scope)
    first.set_result('one')
    tools.observe({**EVENT, 'toolCallId': 'next'})
    assert tools.grant({**PERM, 'toolCall': {'toolCallId': 'next'}})
    assert not tools.enqueue(3, 'bash', ARGS, tools.scope)
    second = tools.enqueue(3, 'bash', ARGS, tools.new_scope())
    second.set_result('two')
    assert tools.finish_turn(True)


@pytest.mark.parametrize("reason", STOPS)
def test_vibe_turn(tmp_path, monkeypatch, reason):
    async def run():
        loop = asyncio.get_running_loop()
        client = vibe_bridge.Client("", str(tmp_path), set(), loop)
        await check_turn(acp_bridge, client, vibe_bridge.Tools(loop, []), reason, monkeypatch)

    asyncio.run(run())
