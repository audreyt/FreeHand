# not Bend: drive the real session loop and the disposable sidecar with an offline Responses server.
import json
import threading

import pytest

from fakes import FakeResponses, call, make_session, say
from freehand import suggestions
from freehand.runtime.agent import Agent, Cancelled


def verdict(status='pass', cites=('t001_c1',), hint='Check the missing receipt'):
    return [say(json.dumps(dict(verdict=status, reason='Exit receipt checked', receipts=list(cites), suggestion=hint)))]


@pytest.mark.parametrize('on,decision,cites,expected', [(True, 'pass', ['t001_c1'], 'complete'),
    (False, 'pass', ['t001_c1'], 'complete'), (True, 'pending', [], 'pending_review'),
    (True, 'pass', ['unrelated'], 'pending_review')])
def test_review_with_suggestion_in_one_call(tmp_path, on, decision, cites, expected):
    srv = FakeResponses([[call('bash', 1, command='printf PRIVATE_FIXTURE')],
                         [call('update_goal', 2, status='complete', reason='The command exited')],
                         verdict(decision, cites), [say('Done')]])
    try:
        a = Agent(make_session(tmp_path, srv.url, next_question=on)); a.start()
        a.submit('verify', goal='Verify the command exited')
        state = a.read_goal()
        assert state['status'] == expected
        assert len(srv.requests) == (4 if expected == 'complete' else 3)
        req = srv.requests[2]; assert req['tools'] == [] and 'PRIVATE_FIXTURE' not in json.dumps(req)
        packet = json.loads(req['input'][0]['content'][0]['text'])
        assert packet['want_suggestion'] is on and packet['observations']['t001_c1']['exit_code'] == 0
        result = suggestions.reviewed(a, suggestions.turn_id(a))
        assert result is not None and result['text'] == ('Check the missing receipt' if on and (expected == 'complete' or decision == 'pending') else '')
        assert 'Check the missing receipt' not in json.dumps(a.items)
        assert 'edited' in a.goal_command('edit New scope', False, a.cancel)
        assert suggestions.reviewed(a, suggestions.turn_id(a)) is None
    finally:
        srv.close()


@pytest.mark.parametrize('edit', [False, True])
def test_cancel_and_edit_discard_both_fields(tmp_path, edit):
    running, release = threading.Event(), threading.Event()
    def delayed(body):
        running.set(); release.wait(5); return verdict()
    srv = FakeResponses([[call('bash', 1, command='true')], [call('update_goal', 2, status='complete', reason='Done')], delayed])
    try:
        a = Agent(make_session(tmp_path, srv.url)); a.start(); stopped=[]
        def submit():
            try: a.submit('verify', goal='Verify')
            except Cancelled: stopped.append(True)
        w=threading.Thread(target=submit); w.start(); assert running.wait(4)
        a.goal_command('edit Changed' if edit else 'pause', True, a.cancel); release.set(); w.join(4)
        state=a.read_goal(); assert stopped and state['status']=='paused'
        assert state['objective']==('Changed' if edit else 'Verify') and 'review_turn' not in state
    finally:
        release.set(); srv.close()


@pytest.mark.parametrize('budget,review,reason', [('--steps 2', None, 'budget'),
    ('--steps 8', [say('not JSON')], 'unavailable'), ('--steps 8', [call('bash', 9, command='false')], 'unavailable'),
    ('--tokens 400', verdict(), 'budget')])
def test_unavailable_and_budget_do_not_retry(tmp_path, budget, review, reason):
    srv = FakeResponses([[call('bash', 1, command='true')], [call('update_goal', 2, status='complete', reason='Checked')]]
                        + ([review] if review is not None else []))
    try:
        a = Agent(make_session(tmp_path, srv.url)); a.start(); status, _ = a.submit('verify', goal=budget+' Verify')
        assert status == 'stopped_goal_review' and a.read_goal()['status']=='pending_review'
        assert reason in a.read_goal()['reason'].lower() and len(srv.requests)==2+int(review is not None)
    finally: srv.close()


def test_web_reuses_review_for_repeated_requests(tmp_path):
    from freehand import session
    from repl_driver import wait_until
    from test_server import Client
    srv=FakeResponses([[call('bash',1,command='true')],[call('update_goal',2,status='complete',reason='Checked')],
                       verdict('pending',[], 'Check coverage')]); client=Client(tmp_path/'project')
    try:
        session.save_setting('api_base',srv.url); session.save_setting('next_question',True);session.set_trust(client.hub.cwd,True)
        sid=client.request('/api/sessions',{})[1]['id']; base='/api/sessions/'+sid
        assert client.request(base+'/message',{'text':'/goal Verify'})[1]['result']=='started'
        c=client.hub.controller(sid);wait_until(lambda:not c.busy); turn=c.suggestion_turn
        for _ in range(2):
            result=client.request(base+'/suggestion',{'turn':turn})[1]; assert result['text']=='Check coverage'
        assert len(srv.requests)==3
        client.request(base+'/message',{'text':'/goal edit Revised'}); assert c.suggest(turn)['status']=='stale'
        assert len(srv.requests)==3
    finally: client.close();srv.close()


@pytest.mark.parametrize('explicit', [False, True])
def test_default_passes_step_32_while_explicit_limit_survives_restart(tmp_path, explicit):
    """Do real work on step 33 and require the sidecar to see that particular observation."""
    calls = [[call('bash', n, command=f'printf {n}')] for n in range(1, 33)]
    srv = FakeResponses(calls + [[call('bash', 33, command='echo done > verified')],
                                 [call('update_goal', 34, status='complete', reason='Checked exit', receipts=['t033_c1'])],
                                 verdict(cites=('t033_c1',)), [say('Done')]])
    try:
        a = Agent(make_session(tmp_path, srv.url, max_turns=None))
        a.start()
        goal = '--steps 32 Verify' if explicit else 'Verify'
        result = a.submit(goal, goal=goal)
        marker = tmp_path / 'work' / 'verified'
        if explicit:
            assert result[0] == 'stopped_goal_limit' and len(srv.requests) == 32 and not marker.exists()
            a = Agent(a.h)
            a.start()
            assert a.read_goal()['step_budget'] == 32
            result = a.submit('resume', goal='resume --steps unlimited')
        assert result == ('replied', 'Done')
        assert marker.read_text() == 'done\n'
        assert a.read_goal()['step_budget'] is None and a.read_goal()['steps'] == 35
        assert a.read_goal()['status'] == 'complete' and len(srv.requests) == 36
        review = json.loads(srv.requests[34]['input'][0]['content'][0]['text'])
        assert set(review['observations']) == {'t033_c1'}
    finally:
        srv.close()
