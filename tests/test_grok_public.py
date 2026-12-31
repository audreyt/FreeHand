# not Bend: offline subprocess tests of the CLI, generated gates, and the shared ACP transport.
import io
import json
import os
from pathlib import Path
import sys

import pytest

from freehand import grok_public as g
from freehand.runtime import providers


# Synthetic wire peer only. Never start an authenticated CLI or contact a model in this suite.
PEER = r'''
import json, os, sys, time
from pathlib import Path
scenario, journal = sys.argv[1:]
assert not any(k in os.environ for k in ('INHERITED', 'FREEHAND_SESSION', 'HOME', 'PATH'))
assert not os.listdir('.')

def emit(**kw):
    print(json.dumps(dict(jsonrpc='2.0', **kw)), flush=True)

def note(method, **p):
    emit(method=method, params=p)

model = 'grok-4.7'
models = {'currentModelId': model, 'availableModels': [{'modelId': model}]}
if scenario == 'duplicate':
    models['availableModels'] *= 2
sid = 's'
for raw in sys.stdin:
    packet = json.loads(raw)
    method, p, mid = packet['method'], packet['params'], packet['id']
    with open(journal, 'a', encoding='utf-8') as f:
        print(json.dumps([os.getcwd(), method, p]), file=f)
    if method == 'initialize':
        assert p == {'protocolVersion':1, 'clientCapabilities':{}}
        data = dict(protocolVersion=1, agentCapabilities={'promptCapabilities':{'embeddedContext':True}},
                    _meta=dict(defaultAuthMethodId='cached_token', currentWorkingDirectory='/public',
                               hostname='public', agentVersion='1.0.106', modelState=models, mcpServers=[]))
    elif method == '_x.ai/auth/check_subscription':
        data = dict(authenticated=True, meta=dict(auth_mode='Oidc' if scenario != 'api' else 'other',
                    subscription_tier='SuperGrok Heavy', backend_billed=scenario == 'billed', gate=None))
    elif method == 'session/new':
        assert p['cwd'] == '/public' and p['mcpServers'] == []
        profile = p['_meta']['agentProfile']
        assert not profile['injectDefaultTools'] and not profile['agentsMd'] and not profile['discoverSkills']
        assert set(profile['tools']) <= set(profile['disallowedTools'])
        assert {'search_tool', 'use_tool', 'Agent'} <= set(profile['disallowedTools'])
        assert p['_meta']['modelId'] == model and 'sessionId' not in p
        note('_x.ai/mcp_initialized', sessionId=sid, mcpToolCount=int(scenario=='mcp'))
        note('_x.ai/session_notification',sessionId=sid,update=dict(sessionUpdate='model_changed', model_id=model))
        detail = {'sessionId': sid, 'currentModelId': model, 'cwd':'/public'}
        option = dict(id='model', currentValue='other' if scenario=='switched' else model, options=[{'value':model}])
        data = dict(sessionId=sid, models=models, configOptions=[option],
                    _meta={'x.ai/sessionDetail':detail,'x.ai/memoryNotesWritable':scenario=='memory',
                           'currentWorkingDirectory':'/public','isGitRepo':False,'gitRoot':None,'codebaseIndexed':[]})
    else:
        assert method == 'session/prompt' and p['sessionId']==sid and len(p['prompt'])==1
        block = p['prompt'][0]
        value = block['resource']['text']
        assert block == dict(type='resource',resource=dict(mimeType='text/plain',uri='urn:public:text',text=value))
        if value == 'slow':
            time.sleep(.1)
        note('session/update',sessionId='wrong' if scenario=='foreign' else sid,
             update=dict(sessionUpdate='agent_message_chunk',content=dict(type='text',text=value)))
        if scenario == 'grant':
            emit(id=75, method='session/request_permission',params=dict(sessionId=sid,options=[]))
            response=json.loads(sys.stdin.readline())
            assert response['result']['outcome']=={'outcome':'cancelled'}
        if scenario == 'tool' or value == 'bad':
            note('session/update', sessionId=sid, update=dict(sessionUpdate='tool_call'))
        if scenario == 'interrupt' and value == 'interrupt':
            import signal
            os.kill(os.getppid(), signal.SIGINT)
            time.sleep(10)
        if scenario == 'malformed':
            print('not-json',flush=True)
        if scenario == 'disconnected':
            sys.exit(1)
        if scenario == 'error':
            emit(id=mid,error={'code':500,'message':'redacted provider diagnostic'})
            continue
        stop = scenario if scenario in ('max_tokens','cancelled') else 'end_turn'
        data = dict(stopReason=stop,_meta=dict(sessionId=sid,modelId='other' if scenario=='fallback' else model,
                                               requestTrimmedTokens=int(scenario=='trimmed')))
    emit(id=mid,result=data)
'''


@pytest.fixture
def run(monkeypatch, tmp_path, capsys):
    if sys.platform != "linux":
        pytest.skip("Linux-only public ACP process and signal handling")
    journal = tmp_path / 'observed'
    monkeypatch.setenv('INHERITED', 'unrelated')
    monkeypatch.setenv('FREEHAND_SESSION', 'workspace')
    if os.environ.get("MEASURE_GROK_OFFLINE") != "1":
        monkeypatch.setattr(g, "pinned", lambda: True)

    def invoke(scenario, rows=('alpha',), model='grok-4.7', args=None, jobs=1):
        data = json.dumps(dict(model=model, texts=rows)).encode()
        monkeypatch.setattr(g.sys, 'stdin', io.TextIOWrapper(io.BytesIO(data)))
        monkeypatch.setattr(g, 'sandbox', lambda: [sys.executable, '-I', '-u', '-c', PEER, scenario, str(journal)])
        code = g.main(args or ['run', '--jobs', str(jobs), '--reviewed-sha256', g.digest(data)])
        out, err = capsys.readouterr()
        assert 'redacted provider diagnostic' not in out + err
        log = [json.loads(line) for line in journal.read_text().splitlines()] if journal.exists() else []
        return code, [json.loads(line) for line in out.splitlines()], log
    return invoke


def test_policy():
    cases = json.loads((Path(__file__).parents[1] / 'policy/grok/cases.json').read_text())
    assert len(cases) == 128
    for row in cases:
        assert g.gate.FUNCTIONS[row['fn']](*row['args']) is row['expected']
    assert not any('grok' in p for p in providers.PROVIDERS)


def test_real_caller_gate(run, monkeypatch):
    monkeypatch.setattr(g.gate, 'start', lambda *_: False)
    code, result, log = run('ok')
    assert code and log[-1][1] == 'session/new' and result[0]['status'] == 'not_sent'


def test_review_never_starts_acp(run):
    code, result, log = run('ok', args=['review'])
    assert not code and not log and result[0]['sent'] is False


def test_batch_integrity(run):
    code, result, log = run('ok', args=['run', '--reviewed-sha256', '0' * 64])
    assert code and not log and not result


def test_listing(run):
    code, result, log = run('ok', args=['models'])
    assert not code and result[0]['models'] == ['grok-4.7'] and len(log) == 2


@pytest.mark.parametrize('rows', [[], [''], ['ok', {'file':'private'}], ['a' * 32769], ['ok'] * 33])
def test_invalid_batch_precedes_any_io(run, rows):
    assert run('ok', rows) == (2, [], [])


@pytest.mark.parametrize('name', ['auto', 'grok-5 ', 'GROK-4.7', 'grok-4.7/auto', ''])
def test_selector(run, name):
    assert run('ok', model=name) == (2, [], [])


@pytest.mark.parametrize('args', [['run'], ['run', '--resume', 'x'], ['run', '--brief', 'x'], ['--retry'],
                                  ['models', '--model', 'auto'], ['run', '--jobs', '4', '--reviewed-sha256', 'x']])
def test_unsafe_flags(args):
    with pytest.raises(SystemExit):
        g.main(args)


def test_order_and_isolation(run):
    code, result, log = run('ok', ['slow', '第二筆', 'third'], jobs=2)
    assert not code and [r['text'] for r in result] == ['slow', '第二筆', 'third']
    assert [r['row'] for r in result] == [1, 2, 3] and all(r['status'] == 'completed' for r in result)
    assert len({p for p, _, _ in log}) == 3 and all(not Path(p).exists() for p, _, _ in log)
    assert len(log) == 12 and len([m for _, m, _ in log if m == 'session/prompt']) == 3


@pytest.mark.parametrize('case', ['api', 'billed', 'mcp', 'memory', 'switched', 'duplicate'])
def test_not_sent(run, case):
    code, result, log = run(case)
    assert code and result[0]['status'] == 'not_sent' and not any(m == 'session/prompt' for _, m, _ in log)


def test_future_model_not_yet_listed(run):
    code, result, log = run('ok', model='grok-5')
    assert code and result[0]['reason'] == 'unlisted' and len(log) == 2


@pytest.mark.parametrize('case', ['grant', 'tool', 'max_tokens', 'cancelled', 'trimmed', 'fallback', 'foreign',
                                  'malformed', 'disconnected', 'error'])
def test_discard_partial_without_replay(run, case):
    code, result, log = run(case, ['alpha', 'untouched'])
    assert code and [r['status'] for r in result] == ['unconfirmed', 'not_sent']
    assert all('text' not in r for r in result) and len(log) == 4


def test_wave_stops_after_failure(run):
    code, result, log = run('ok', ['bad', 'ok', 'never'], jobs=2)
    assert code and [r['status'] for r in result] == ['unconfirmed', 'completed', 'not_sent'] and len(log) == 8


@pytest.mark.skipif(sys.platform != 'linux', reason='public batch requires Linux signal delivery')
def test_interrupt(run):
    code, result, log = run('interrupt', ['done', 'interrupt', 'never'])
    assert code == 130 and [r['status'] for r in result] == ['completed', 'unconfirmed', 'not_sent'] and len(log) == 8


def test_no_duplicate_or_inherited_fields():
    for data in (b'{"model":"grok-5","model":"grok-4.7","texts":["x"]}',
                 b'{"model":"grok-4.7","texts":["x"],"history":[]}', b'{"texts":["x"]}'):
        with pytest.raises(g.Blocked):
            g.parse(data)


# An opt-in measurement on the pinned binary in a private network namespace. No account mount or host API.
WIRE = r'''
import http.server, json, os, subprocess, sys, threading
frames = json.load(sys.stdin)
seen = []
class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(*args):
        pass
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"object":"list","data":[{"id":"grok-4.7","object":"model","name":"Grok 4.7"}]}')
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        seen.append(body)
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.end_headers()
        for delta, stop in [({'role':'assistant','content':'observed'},None), ({},'stop')]:
            item = dict(id='a',model='grok-4.7',choices=[dict(index=0,delta=delta,finish_reason=stop)])
            self.wfile.write(('data: '+json.dumps(item)+'\n\n').encode())
        self.wfile.write(b'data: [DONE]\n\n')
server = http.server.ThreadingHTTPServer(('127.0.0.1',0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
env = dict(os.environ, GROK_MODELS_BASE_URL='http://127.0.0.1:%d/v1'%server.server_port, XAI_API_KEY='offline-fixture')
proc = subprocess.Popen(frames['args'], stdin=-1, stdout=-1, text=True, env=env)
sid = None
for number, (method, params) in enumerate(frames['requests'],1):
    if method=='session/prompt':
        params['sessionId']=sid
    print(json.dumps(dict(jsonrpc='2.0',id=number,method=method,params=params)),file=proc.stdin,flush=True)
    for line in proc.stdout:
        msg = json.loads(line)
        if 'id' not in msg:
            continue
        assert msg['id']==number and 'result' in msg
        if method=='session/new':
            sid = msg['result']['sessionId']
        if method=='session/prompt':
            assert msg['result']['stopReason']=='end_turn'
        break
    else:
        raise RuntimeError('no reply')
proc.terminate()
proc.wait(timeout=4)
print(json.dumps(seen))
'''


@pytest.mark.skipif(os.environ.get('MEASURE_GROK_OFFLINE') != '1', reason='pinned CLI on Linux only')
def test_real_cli_in_network_namespace(run, monkeypatch, tmp_path):
    import subprocess
    assert g.pinned()
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    (tmp_path / '.grok').mkdir()
    (tmp_path / '.grok/auth.json').touch(mode=0o600)
    actual = g.sandbox()
    code, _, log = run('ok', ['Return hello.'])
    assert code == 0
    frames = {'args': actual[actual.index('/grok', actual.index('--chdir')):],
              'requests': [[method, p] for _, method, p in log if not method.startswith('_')]}
    cmd = ['/usr/bin/bwrap', '--unshare-all', '--die-with-parent', '--new-session', '--hostname', 'public',
           '--clearenv', '--ro-bind', '/usr', '/usr', '--symlink', 'usr/lib', '/lib', '--symlink', 'usr/lib', '/lib64',
           '--ro-bind', str(g.BINARY), '/grok', '--dev', '/dev', '--tmpfs', '/tmp', '--dir', '/home/public',
           '--dir', '/public', '--chdir', '/public']
    for k, v in g.ENV.items():
        cmd.extend(['--setenv', k, v])
    result = subprocess.run(cmd + ['/usr/bin/python3', '-I', '-c', WIRE], text=True, capture_output=True,
                            timeout=25, env={}, input=json.dumps(frames), check=True)
    request, = json.loads(result.stdout)
    assert request['model'] == 'grok-4.7' and not request.get('tools')
    assert request['messages'] == [
        {'role': 'system', 'content': 'You read a text and answer in text.'},
        {'role': 'user', 'content': 'Respond to the attached public text.'},
        {'role': 'user', 'content': '\n\n<system-reminder>\nBelow are some potentially helpful/relevant pieces of '
         'information for figuring out how to respond\n\n<attached_files>\n\n<file_contents path="urn:public:text" '
         'isFullFile="true">\n1→Return hello.\n</file_contents>\n\n</attached_files>\n\n</system-reminder>'},
    ]


def test_build_change_stops_before_login(run, monkeypatch):
    monkeypatch.setattr(g, 'pinned', lambda: False)
    code, result, log = run('ok')
    assert code and not log and result[0]['status'] == 'not_sent'


def test_cli_skips_normal_setup(monkeypatch):
    from freehand import __main__
    marker = []
    monkeypatch.setattr(g, 'main', lambda args: marker.append(args) or 17)
    monkeypatch.setattr(sys, 'argv', ['freehand', 'grok-public', 'review'])
    assert __main__.main() == 17 and marker == [['review']]
