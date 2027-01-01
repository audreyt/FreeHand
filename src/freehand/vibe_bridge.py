# not Bend: decode official Vibe ACP events and invoke the generated correlation and grant gates.
"""Mistral Vibe 3.2.9: permission references the preceding tool_call by ID, not by arguments."""
from __future__ import annotations

import asyncio

from freehand import acp_binding, acp_bridge as acp
from freehand.runtime import vibe


class Tools(acp.FreehandMCPServer):
    scoped = True

    def begin_turn(self, session_id):
        super().begin_turn(session_id)
        self.events = {}

    def finish_turn(self, ended):
        self.events = {}
        return super().finish_turn(ended)

    def observe(self, event):
        cid = event.get('toolCallId')
        kind = event.get('sessionUpdate')
        if not self._session or not isinstance(cid, str) or not cid or kind not in ('tool_call', 'tool_call_update'):
            return
        if kind == 'tool_call_update' and event.get('status') in ('completed', 'failed', 'cancelled'):
            self.terminal.add(cid)
        # A duplicate start, an update before dispatch or a terminal event invalidates the ID.
        if cid in self.events or kind != 'tool_call' or event.get('status') not in ('pending', 'in_progress'):
            self.events[cid] = None
            with self._lock:
                self._grants.pop(cid, None)
            return
        meta, args = event.get('_meta'), event.get('rawInput')
        name = meta.get('tool_name') if isinstance(meta, dict) and meta.get('effect_kind') == 'tool' else None
        self.events[cid] = (name, args) if isinstance(name, str) and isinstance(args, dict) else None

    def grant(self, params):
        call = params.get('toolCall')
        cid = call.get('toolCallId') if isinstance(call, dict) else None
        if not self._session or not isinstance(cid, str):
            return None
        event = self.events.get(cid)
        name, args = event or ('', {})
        tool = name.removeprefix('mcp_freehand.')
        bound = params.get('sessionId') == self._session
        host = name == 'mcp_freehand.' + tool and tool in self.tool_specs
        if not acp_binding.correlate(bound, bool(event), host, set(call) == {'toolCallId'}):
            return None
        self.events[cid] = None
        return super().grant({**params, 'tool': tool, 'arguments': args})


class Client(acp.ACPClient):
    label = 'Mistral Vibe'
    # Vibe 3.2.9 can ask the model to retry at 60 s while Freehand is still running the command.
    handoff_budget = 50.0

    def error(self, err):
        message = str(err.get('message') or '').lower()
        if err.get('code') == -32000 or 'authentication required' in message or 'unauthorized' in message:
            status = 401
            return status, 'Sign in to Mistral Vibe with `vibe-acp --setup`, then retry.'
        status = 429 if 'quota' in message or 'rate limit' in message else 400
        return status, 'Mistral Vibe ACP rejected the request. Check the Vibe CLI and selected model.'

    def prepare(self, params, prompt, tools):
        self.prefix = ('Use only Freehand MCP tools. In run_typescript use async function main() { return await tools.mcp_freehand.<name>(args); } '
                       'Never use native tools. Available Freehand names: ' + ', '.join(sorted(self.allowed_tools))
                       + '.\n' + prompt)

    def models(self, sess):
        rows = acp._controls(sess).get('model', {}).get('options', [])
        return [{'slug': row['value'], 'efforts': ['none' if v == 'off' else v for v in
                 (row.get('_meta') or {}).get('thinking_levels', [])]} for row in rows if row.get('value')]

    async def configure(self, sess, request):
        controls = acp._controls(sess)
        if controls.get('mode', {}).get('currentValue') != 'ask':
            raise acp.Problem('Mistral Vibe must use ask mode.', status=422)
        self.expected['mode'] = 'ask'
        model = request.get('model')
        if model in ('auto', None, ''):
            model = controls.get('model', {}).get('currentValue')
        effort = request.get('effort')
        for key, value in [('model', model), ('thinking', 'off' if effort == 'none' else effort)]:
            option = controls.get(key, {})
            if key == 'thinking' and (not value or not option.get('options')):
                continue
            choices = [row['value'] for row in option.get('options', [])]
            action = acp.turn.plan(True, bool(value) and value in choices, option.get('currentValue') == value)
            if action == 2:
                raise acp.Problem(f'Unsupported Vibe {key}; check `freehand models --provider mistral-vibe`.', status=422)
            if value != option.get('currentValue'):
                result = await self.request('session/set_config_option', {
                    'sessionId': self.session_id, 'configId': key, 'value': value,
                }, timeout=30)
                controls = acp._controls(result)
            self.expected[key] = value
            acp._readback(controls, self.expected)
        return model


if __name__ == '__main__':
    asyncio.run(acp.main((vibe.find_cli, vibe.INSTALL, Client, Tools)))
