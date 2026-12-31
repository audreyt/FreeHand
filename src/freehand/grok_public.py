# not Bend: isolated Linux process, CLI, JSON-RPC and stream I/O. Admission and completion use generated grok_gate.
"""One explicitly reviewed public batch. Never registered as an agent provider."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import stat
import sys
import tempfile

from . import acp_bridge as acp, grok_gate as gate

# A new CLI can change prompt assembly and its empty-tool semantics. Re-measure before changing this pin.
BINARY = Path('/usr/lib/grok-cli/grok')
BUILD = '235612a56544557bef8cac1b4384a1c17e817df857e640f3f945a2d848fdec13'
VERSION = '1.0.106'
MODEL = re.compile(r'grok-[0-9]+(?:[.][0-9]+)*(?:-[a-z0-9]+)*')
LIMIT = 1024 * 1024
ROOT = '/public'
ENV = {
    'HOME': '/home/public', 'GROK_DISABLE_AUTOUPDATER': '1', 'GROK_MEMORY': '0', 'GROK_SUBAGENTS': '0',
    'GROK_AGENT': 'public-text', 'GROK_MANAGED_MCPS_ENABLED': '0', 'GROK_MANAGED_MCP_GATEWAY_TOOLS_ENABLED': '0',
    'GROK_STORAGE_MODE': 'local', 'GROK_TURN_TRANSIENT_RETRY': '0', 'GROK_MAX_RETRIES': '0',
    'GROK_TELEMETRY_ENABLED': '0', 'GROK_FEEDBACK_ENABLED': '0', 'GROK_WORKFLOWS': '0', 'GROK_TURN_SUMMARY': '0',
    'GROK_TITLE_REFRESH': '0', 'GROK_WEB_FETCH': '0',
}
# [] means inherit, an unrecognised allowlist name restores defaults, and MCP search/use survive an allowlist.
# Declare one known tool, strip it and both MCP meta-tools, and disable default injection. No host MCP at all.
PROFILE = {
    'name': 'public-text', 'description': 'Answer the supplied text only.', 'injectDefaultTools': False,
    'toolConfig': {'tools': [{'id': 'GrokBuild:read_file'}]}, 'tools': ['read_file'],
    'disallowedTools': ['read_file', 'Agent', 'search_tool', 'use_tool', 'web_search', 'x_search'],
    'discoverSkills': False, 'agentsMd': False, 'maxTurns': 1,
    'userMessageTemplate': {'custom': 'Respond to the attached public text.'},
}


class Blocked(Exception):
    """Only local, fixed labels may cross the CLI boundary."""


def require(ok, label):
    if not ok:
        raise Blocked(label)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def pinned():
    if sys.platform != 'linux':
        return False
    info = BINARY.lstat()
    if info.st_uid or not stat.S_ISREG(info.st_mode) or info.st_mode & 0o022:
        return False
    h = hashlib.sha256()
    with BINARY.open('rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest() == BUILD


def sandbox():
    # The official CLI alone consumes its existing login, read-only. No PATH search, copy, host /proc or home.
    auth = Path.home() / '.grok' / 'auth.json'
    st = auth.lstat()
    require(stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & 0o077, 'local_login')
    args = ['/usr/bin/bwrap', '--die-with-parent', '--new-session', '--unshare-all', '--share-net',
            '--hostname', 'public', '--clearenv', '--ro-bind', str(BINARY), '/grok',
            '--ro-bind', str(auth), '/home/public/.grok/auth.json', '--dev', '/dev', '--tmpfs', '/tmp',
            '--dir', ROOT, '--chdir', ROOT]
    for file in ('/etc/resolv.conf', '/etc/ssl/certs/ca-certificates.crt'):
        args.extend(['--ro-bind', file, file])
    for key, value in ENV.items():
        args.extend(['--setenv', key, value])
    return args + ['/grok', '--disable-web-search', 'agent', '--no-leader', 'stdio']


def distinct(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), 'duplicate_field')
    return obj


def parse(data):
    require(0 < len(data) <= LIMIT, 'batch_size')
    obj = json.loads(data.decode('utf-8'), object_pairs_hook=distinct)
    require(isinstance(obj, dict) and set(obj) == {'model', 'texts'}, 'batch_shape')
    model, rows = obj['model'], obj['texts']
    require(isinstance(model, str) and len(model) <= 80 and MODEL.fullmatch(model), 'model_id')
    require(isinstance(rows, list), 'texts')
    for row in rows:
        require(isinstance(row, str) and row.strip() and len(row.encode('utf-8')) <= 32768 and '\0' not in row,
                'plain_text_required')
    return model, tuple(rows)


def catalogue(models):
    names = [row['modelId'] for row in models['availableModels']]
    require(names and len(set(names)) == len(names), 'ambiguous_catalogue')
    return [s for s in names if isinstance(s, str) and len(s) <= 80 and MODEL.fullmatch(s)]


class Client(acp.ACPClient):
    label = 'Grok Public'

    def __init__(self, cwd):
        super().__init__(str(BINARY), cwd, set(), asyncio.get_running_loop())
        self.clean = True
        self.mcp_ready = asyncio.Event()
        self.mcp_session = None
        self.model_session = None
        self.latest = None
        self.fragments = []
        self.size = 0
        self.sent = False

    def environment(self):
        return {}

    def command(self):
        return sandbox()

    def error(self, err):
        return 502, 'Grok ACP refused this operation.'

    def decode_frame(self, line):
        # Inspect even extension events and messages which the common agent bridge would normally ignore.
        try:
            msg = json.loads(line, object_pairs_hook=distinct)
            require(msg['jsonrpc'] == '2.0', 'protocol')
            if 'id' in msg:
                if 'method' in msg:
                    self.clean = False  # base transport cancels all grants without an MCP server
                else:
                    require(type(msg['id']) is int and msg['id'] in self._waiters, 'unexpected_response')
                    require(('result' in msg) != ('error' in msg), 'invalid_response')
                return msg
            self.notification(msg['method'], msg['params'])
            return None  # avoid a second unbounded queue for the same text
        except Exception:
            self.clean = False
            raise acp.Problem('Invalid public ACP event.') from None

    def notification(self, method, p):
        if method == '_x.ai/mcp/servers_updated':
            require(p['mcpServers'] == [], 'unexpected_mcp')
        elif method == '_x.ai/models/update':
            self.latest = catalogue(p)
            if self.expected:
                require(self.expected['model'] in self.latest, 'unlisted')
        elif method == '_x.ai/mcp_initialized':
            require(p['mcpToolCount'] == 0 and not self.mcp_ready.is_set(), 'unexpected_mcp')
            self.mcp_session = p['sessionId']
            self.mcp_ready.set()
        elif method in ('session/update', '_x.ai/session_notification'):
            u = p['update']
            kind = u['sessionUpdate']
            if kind == 'model_changed':
                require(u['model_id'] == self.expected['model'], 'model_changed')
                require(p['sessionId'] == (self.session_id or self.model_session or p['sessionId']), 'wrong_turn')
                self.model_session = p['sessionId']
                return
            if kind == 'available_commands_update':
                return  # built-in menu, not an executable tool
            require(self.sent and self.session_id == p['sessionId'], 'wrong_turn')
            require(not (p.get('_meta') or {}).get('requestTrimmedTokens'), 'truncated_input')
            if kind == 'agent_message_chunk':
                content = u['content']
                require(content['type'] == 'text' and isinstance(content['text'], str), 'non_text')
                self.size += len(content['text'].encode('utf-8'))
                require(self.size <= LIMIT and len(self.fragments) < 65536, 'answer_size')
                self.fragments.append(content['text'])
            elif kind == 'turn_completed':
                require(u['stop_reason'] == 'end_turn', 'incomplete')
            else:
                require(kind in ('agent_thought_chunk', 'response_completed', 'usage_update'), 'unexpected_update')
        elif method == '_x.ai/session/prompt_complete':
            require(self.sent and p['sessionId'] == self.session_id and p['stopReason'] == 'end_turn', 'incomplete')
        elif method == '_x.ai/sessions/changed':
            for row in p.get('upserted', []):
                require(not row.get('yolo') and row.get('cwd', ROOT) == ROOT, 'session_changed')
                if self.expected:
                    require(row.get('modelId') == self.expected['model'], 'model_changed')
        else:
            require(method in ('_x.ai/session/setup', '_x.ai/queue/changed', '_x.ai/settings/update',
                               '_x.ai/announcements/update'), 'unexpected_event')

    async def identify(self):
        result = await self.request('initialize', {'protocolVersion': 1, 'clientCapabilities': {}}, timeout=30)
        m = result['_meta']
        require(result['protocolVersion'] == 1 and m['agentVersion'] == VERSION and m['hostname'] == 'public'
                and m['currentWorkingDirectory'] == ROOT and m['mcpServers'] == []
                and result['agentCapabilities']['promptCapabilities']['embeddedContext'] is True, 'profile')
        require(m['defaultAuthMethodId'] == 'cached_token', 'existing_login_required')
        names = catalogue(m['modelState'])
        status = await self.request('_x.ai/auth/check_subscription', {}, timeout=30)
        auth = status.get('meta') or {}
        subscriber = gate.account(status.get('authenticated') is True, auth.get('auth_mode') == 'Oidc',
                                  auth.get('subscription_tier') in ('SuperGrok Heavy', 'SuperGrok'),
                                  auth.get('backend_billed') is False, 'gate' in auth and auth['gate'] is None)
        require(subscriber and self.clean, 'subscription')
        if self.latest is not None:
            names = [s for s in names if s in self.latest]
        return names, subscriber

    async def open_row(self, model, names, subscriber):
        require(model in names, 'unlisted')
        self.expected = {'model': model}
        result = await self.request('session/new', {
            'cwd': ROOT, 'mcpServers': [], '_meta': {
                'askUserQuestion': False, 'agentProfile': PROFILE, 'modelId': model,
                'systemPromptOverride': 'You read a text and answer in text.', 'verbatim': True,
            },
        }, timeout=35)
        self.session_id = result['sessionId']
        meta, models = result['_meta'], result['models']
        detail = meta['x.ai/sessionDetail']
        option = acp._controls(result)['model']
        selected = models['currentModelId'] == detail['currentModelId'] == option['currentValue'] == model
        unique = model in catalogue(models) and [v['value'] for v in option['options']].count(model) == 1
        fresh = (isinstance(self.session_id, str) and self.session_id != '' and detail['sessionId'] == self.session_id
                 and meta['currentWorkingDirectory'] == detail['cwd'] == ROOT and meta['isGitRepo'] is False
                 and meta['gitRoot'] is None and meta['codebaseIndexed'] == []
                 and meta['x.ai/memoryNotesWritable'] is False and not self.sent)
        await asyncio.wait_for(self.mcp_ready.wait(), timeout=8)
        selected = selected and self.model_session in (None, self.session_id)
        clean = self.clean and self.mcp_session == self.session_id and self.mcp is None and not self.allowed_tools
        require(gate.start(subscriber, unique, selected, fresh, clean), 'session_readback')

    async def answer(self, text):
        # A plain Text block would trigger Grok's separate title model. Only literal inline text, never a file link.
        block = {'type': 'resource', 'resource': {'uri': 'urn:public:text', 'mimeType': 'text/plain', 'text': text}}
        require(self.clean and self.session_id and not self.sent and self.expected, 'no_replay')
        self.sent = True
        result = await self.request('session/prompt', {'sessionId': self.session_id, 'prompt': [block],
                                                       '_meta': {'verbatim': True}}, timeout=180)
        meta = result.get('_meta') or {}
        text = ''.join(self.fragments)
        require(gate.finish(self.clean, result.get('stopReason') == 'end_turn',
                            meta.get('sessionId') == self.session_id, meta.get('modelId') == self.expected['model'],
                            bool(text.strip()) and not meta.get('requestTrimmedTokens')), 'unconfirmed')
        return text


def output(**row):
    # Never send model output to a terminal or parser as executable control text.
    print(json.dumps(row, ensure_ascii=True, separators=(',', ':')), flush=True)


async def listing():
    require(pinned(), 'unreviewed_build')
    with tempfile.TemporaryDirectory(dir='/tmp') as scratch:
        c = Client(scratch)
        try:
            await c.start()
            names, _ = await c.identify()
            output(models=names, cli=VERSION, scope='public-text-only')
        finally:
            await c.close()


async def row_call(data, model, rows, index, receipt):
    c = None
    try:
        with tempfile.TemporaryDirectory(dir='/tmp') as scratch:
            require(gate.batch(receipt == digest(data), pinned(), not os.listdir(scratch), len(rows)), 'admission')
            c = Client(scratch)
            try:
                await c.start()
                names, member = await c.identify()
                await c.open_row(model, names, member)
                answer = await c.answer(rows[index])
            finally:
                if c.sent and not c.clean:
                    c.cancel()
                await c.close()
            return {'status': 'completed', 'text': answer}
    except (Exception, asyncio.CancelledError) as exc:
        # A disconnect after writing is not proof of non-delivery. Never replay a row here.
        reason = str(exc) if isinstance(exc, Blocked) else 'interrupted' if isinstance(exc, asyncio.CancelledError) \
            else 'acp_failure'
        return {'status': 'unconfirmed' if c and c.sent else 'not_sent', 'reason': reason}


async def run_batch(data, model, rows, receipt, jobs):
    loop = asyncio.get_running_loop()
    stopped = False
    active = []

    def interrupt():
        nonlocal stopped
        if not stopped:
            stopped = True
            for task in active:
                task.cancel()

    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, interrupt)
    try:
        failed = False
        for start in range(0, len(rows), jobs):
            if stopped or failed:
                for i in range(start, len(rows)):
                    output(row=i + 1, model=model, batch=receipt, status='not_sent', reason='batch_stopped')
                break
            active = [asyncio.create_task(row_call(data, model, rows, i, receipt))
                      for i in range(start, min(start + jobs, len(rows)))]
            for i, result in enumerate(await asyncio.gather(*active, return_exceptions=True), start + 1):
                if isinstance(result, BaseException):
                    result = {'status': 'unconfirmed', 'reason': 'interrupted'}
                output(row=i, model=model, batch=receipt, **result)
                failed |= result['status'] != 'completed'
        return 130 if stopped else int(failed)
    finally:
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.remove_signal_handler(sig)


def main(argv):
    parser = argparse.ArgumentParser(prog='freehand grok-public', allow_abbrev=False,
                                     description='Public text only. No tools, files, memory or automatic retry.')
    subs = parser.add_subparsers(dest='mode', required=True)
    subs.add_parser('models', help='read the existing subscription catalogue without a prompt')
    subs.add_parser('review', help='offline only: validate the exact JSON stdin and display its digest')
    run = subs.add_parser('run', allow_abbrev=False, help='submit only previously reviewed JSON bytes on stdin')
    run.add_argument('--reviewed-sha256', required=True, help='confirms every text in this batch is public')
    run.add_argument('--jobs', type=int, choices=(1, 2, 3), default=1, help='parallel rows per wave (default: 1)')
    args = parser.parse_args(argv)
    try:
        if args.mode == 'models':
            asyncio.run(listing())
            return 0
        data = sys.stdin.buffer.read(LIMIT + 1)
        model, rows = parse(data)
        review = args.mode == 'review'
        require(gate.batch(review or args.reviewed_sha256 == digest(data), True, True, len(rows)), 'review_required')
        if review:
            output(model=model, count=len(rows), sha256=digest(data), sent=False)
            return 0
        return asyncio.run(run_batch(data, model, rows, args.reviewed_sha256, args.jobs))
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        reason = str(exc) if isinstance(exc, Blocked) else 'invalid_input_or_unavailable'
        print('Grok public: ' + reason, file=sys.stderr)
        return 2
