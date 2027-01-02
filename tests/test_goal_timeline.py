# not Bend: Freehand's offline turn loop, real shell, session storage and terminal integration tests.
"""Only the network peer is scripted. Exercise the generated policy through the actual tool and review paths."""
import json
import threading

import pytest

from fakes import FakeResponses, call, make_session, say
from freehand import session
from freehand.runtime import goal_tree
from freehand.runtime.agent import Agent, Cancelled
from repl_driver import Driver, wait_until


@pytest.fixture
def peer():
    srv = FakeResponses([])
    try:
        yield srv
    finally:
        srv.close()


def start(tmp_path, peer):
    a = Agent(make_session(tmp_path, peer.url))
    a.start()
    return a


def tasks(n, *updates):
    return [call('update_goal', n, status='tasks', tasks=list(updates))]


def accept(*ids):
    return [say(json.dumps(dict(verdict='pass', receipts=ids, reason='Exits checked', suggestion='')))]


def done(key, rid):
    return dict(id=key, status='done', note='Exit checked', receipts=[rid])


def packet(peer, request=-2):
    body = peer.requests[request]
    assert body['tools'] == []
    return json.loads(body['input'][0]['content'][0]['text'])


A = dict(id='a', check='Check first exit', weight=3, priority=0)
B = dict(id='b', check='Check last exit')


def test_all_checks_cited_across_33_commands_in_one_batch(tmp_path, peer):
    commands = [call('bash', 1, command='printf PRIVATE_TOOL_OUTPUT')]
    commands += [call('bash', k, command='true', task_id='b') for k in range(2, 34)]
    peer.script = [tasks(1, A, B), commands, tasks(3, done('a', 't002_c1'), done('b', 't002_c33')),
                   accept('t002_c1', 't002_c33'), [say('Checked both')]]
    a = start(tmp_path, peer)
    assert a.submit('Check both', goal='Check both') == ('replied', 'Checked both')
    assert len(peer.requests) == 5 and a.read_goal()['status'] == 'complete'
    assert len(a.review_evidence(a.read_goal()['evidence_scope'])) == 33
    audit = packet(peer)
    assert set(audit['observations']) == {'t002_c1', 't002_c33'}
    assert [c['receipts'] for c in audit['checks']] == [['t002_c1'], ['t002_c33']]
    assert 'PRIVATE_TOOL_OUTPUT' not in str(audit) and 'worker_scope' not in str(audit)
    assert 'Tasks 100% · reviewed' in a.goal_status()
    assert not a.provider.open_calls(a.items)


def test_implicit_root_preserves_early_receipt_without_planning_call(tmp_path, peer):
    peer.script = [[call('bash', k, command='true') for k in range(1, 34)],
                   [call('update_goal', 2, status='complete', reason='Checked exit', receipts=['t001_c1'])],
                   accept('t001_c1'), [say('OK')]]
    a = start(tmp_path, peer)
    assert a.submit('verify', goal='verify') == ('replied', 'OK')
    assert len(peer.requests) == 4 and set(packet(peer)['observations']) == {'t001_c1'}
    assert 'timeline' not in a.read_goal() and 'checks' not in packet(peer)


def test_reopen_only_uncited_leaf_old_evidence_cannot_pass(tmp_path, peer):
    peer.script = [tasks(1, A, B), [call('bash', 2, command='true'), call('bash', 3, task_id='b', command='true')],
                   tasks(4, done('a', 't002_c1'), done('b', 't002_c2')), accept('t002_c1')]
    a = start(tmp_path, peer)
    assert a.submit('Check both', goal='Check both')[0] == 'stopped_goal_review'
    assert len(peer.requests) == 4 and a.read_goal()['status'] == 'pending_review'
    assert 'Tasks 75% · Next: work b' in a.goal_status()
    assert 'Missing citations: b' in a.goal_status()
    spent = a.read_goal()['tokens_used']
    b = Agent(a.h)
    b.start()
    assert b.goal_status() == a.goal_status() and len(peer.requests) == 4
    peer.script += [tasks(5, done('b', 't002_c2')), [call('bash', 6, command='true')],
                    tasks(7, done('b', 't005_c1')), accept('t002_c1', 't005_c1'), [say('OK')]]
    assert b.submit('/goal resume', goal='resume') == ('replied', 'OK')
    assert 'stale receipt for b' in str(peer.requests[5]['input'])
    assert set(packet(peer)['observations']) == {'t002_c1', 't005_c1'}
    assert b.read_goal()['tokens_used'] > spent and b.read_goal()['status'] == 'complete'


def test_restart_nested_split_priority_blocker_and_original_scope(tmp_path, peer):
    peer.script = [tasks(1, A, B), [call('bash', 2, command='true')], tasks(3, done('a', 't002_c1'))]
    a = start(tmp_path, peer)
    assert a.submit('test', goal='--tokens 5000 --steps 3 never publish')[0] == 'stopped_goal_limit'
    assert 'Tasks 75%' in a.goal_status()
    b = Agent(a.h)
    b.start()
    peer.script += [tasks(4, dict(id='c', parent='b', check='Later'),
                          dict(id='d', parent='b', check='First', priority=0)),
                    [call('update_goal', 5, status='complete', reason='Premature')],
                    [call('bash', 6, command='printf %s "$FREEHAND_GOAL_TASK" > assigned')],
                    tasks(7, done('d', 't006_c1'), dict(id='c', status='blocked', note='Needs a decision'))]
    assert b.submit('resume', goal='resume --steps 4')[0] == 'stopped_goal_limit'
    assert 'Tasks 75% · Next: work d' in str(peer.requests[4]['input'])
    assert 'finish all checks first' in str(peer.requests[5]['input'])
    assert (tmp_path / 'work' / 'assigned').read_text() == 'd'
    assert 'Tasks 87% · Next: recheck-blocked c' in b.goal_status()
    saved = b.read_goal()
    assert saved['objective'] == 'never publish' and saved['steps'] == 7 and saved['token_budget'] == 5000
    assert 'edited' in b.goal_command('edit New scope', False, b.cancel)
    current = b.read_goal()
    assert 'timeline' not in current and current['tokens_used'] == saved['tokens_used']
    assert not b.review_evidence(current['evidence_scope']) and current['status'] == 'paused'


@pytest.mark.parametrize('bad', [
    dict(id='a', weight=1), dict(id='a', status='retired', note='Skip it'), dict(id='a', check='easier'),
    dict(id='a', status='done', note='trust me'), done('b', 't002_c1'), done('a', 'invented'),
    dict(id='a', parent='b'), dict(id='root', check='override'), dict(id='z', check='extra'),
    dict(id='h', parent='h', check='self'), dict(id='h', parent='a', check='bad', weight=True),
    dict(id='h', parent='a', check='bad', priority=5), dict(id='h', parent='a', check='bad', weight=0),
    dict(id='h', parent='a', check='bad', token_budget=20000),
])
def test_bad_last_row_rejects_whole_batch_without_mutation(bad):
    tree = goal_tree.Tree([[A, B]])
    with pytest.raises(ValueError):
        tree.updated([dict(id='b', status='active', note='begin'), bad],
                     {'t002_c1': {'task': 'a', 'epoch': 1}})
    assert tree.nodes['b']['status'] == 'pending' and tree.next['id'] == 'a'


def test_untrusted_receipt_and_group_edit_fail_at_real_caller(tmp_path, peer):
    peer.script = [tasks(1, A, B, dict(id='x', parent='a', check='nested')),
                   [call('bash', 2, command='touch forbidden', task_id='a')],
                   [call('bash', 3, command='true')], tasks(4, done('b', 't003_c1')),
                   tasks(5, done('a', 't003_c1')), [call('get_goal', 6)]]
    a = start(tmp_path, peer)
    assert a.submit('verify', goal='--steps 6 verify')[0] == 'stopped_goal_limit'
    assert not (tmp_path / 'work' / 'forbidden').exists()
    assert len(a.read_goal()['timeline']) == 1
    assert 'stale receipt for b' in str(peer.requests[-1]['input'])
    view = json.loads(a.items[-1]['output'])['plan']
    assert view['next'] == 'x' and view['available'] == {'x': ['t003_c1']}
    assert view['tasks'][2]['priority'] == 0


def test_review_cancelled_by_edit_discards_tree_and_citations(tmp_path, peer):
    entered, release = threading.Event(), threading.Event()

    def hold(_):
        entered.set()
        release.wait(8)
        return accept('t002_c1')

    peer.script = [tasks(1, A), [call('bash', 2, command='true')], tasks(3, done('a', 't002_c1')), hold]
    a = start(tmp_path, peer)
    stopped = threading.Event()

    def submit():
        try:
            a.submit('verify', goal='verify')
        except Cancelled:
            stopped.set()

    thread = threading.Thread(target=submit)
    thread.start()
    try:
        assert entered.wait(5) and '100% · Next: review' in a.goal_status()
        assert 'edited' in a.goal_command('edit Different check', True, a.cancel)
    finally:
        release.set()
        thread.join(8)
    state = a.read_goal()
    assert stopped.is_set() and state['status'] == 'paused' and state['objective'] == 'Different check'
    assert 'timeline' not in state and 'review_turn' not in state and not a.review_evidence(state['evidence_scope'])


def test_terminal_tree_is_local_and_survives_reopening(tmp_path, isolated_home, peer):
    session.save_setting('api_base', peer.url)
    peer.script = [tasks(1, A, B)]
    folder = session.create(tmp_path, interactive=True)
    driver = Driver(folder, tmp_path)
    try:
        driver.turn('/goal --steps 1 verify')
    finally:
        driver.quit()
    driver = Driver(folder, tmp_path)
    try:
        driver.send('/goal\r')
        wait_until(lambda: 'Check last exit' in driver.out)
        assert 'Tasks 0%' in driver.out and 'Next: work a' in driver.out and len(peer.requests) == 1
        assert not Agent(session.fork(folder)).read_goal()
    finally:
        driver.quit()


def test_background_keeps_launch_assignment_and_waits_for_delivery(tmp_path, peer):
    # The background command waits on a pipe, not on the timing of the next request.
    import os
    if not hasattr(os, 'mkfifo'):
        pytest.skip('requires a POSIX named pipe')
    a = start(tmp_path, peer)
    pipe = tmp_path / 'work' / 'signal'
    os.mkfifo(pipe)
    peer.script = [tasks(1, A, B),
                   [call('bash', 2, command='read result <signal; test "$FREEHAND_GOAL_TASK" = b', task_id='b',
                         background=True, timeout_s=12), call('bash', 3, command='true'),
                    call('bash', 4, command='true', task_id='b')],
                   tasks(5, done('a', 't002_c2'), done('b', 't002_c3')),
                   tasks(6, done('a', 't002_c2'), done('b', 't002_c1')),
                   accept('t002_c1', 't002_c2'), [say('Final')]]
    waiting = threading.Event()
    a.observer = lambda kind, _: waiting.set() if kind == 'background_wait' else None
    results = []
    thread = threading.Thread(target=lambda: results.append(a.submit('verify', goal='verify')))
    thread.start()
    try:
        assert waiting.wait(6) and len(peer.requests) == 3
        assert len(a.read_goal()['timeline']) == 1
        with pipe.open('w') as stream:
            stream.write('ready\n')
        thread.join(8)
        assert results == [('replied', 'Final')] and len(peer.requests) == 6
        observation = packet(peer)['observations']['t002_c1']
        assert observation['task'] == 'b' and observation['exit_code'] == 0
        assert 'receipt t002_c1' in str(peer.requests[3]['input'])
    finally:
        a.cancel()
        thread.join(5)


def test_worker_header_does_not_grant_goal_or_pass_through_fork(tmp_path, isolated_home, monkeypatch):
    parent = session.create(tmp_path, interactive=True)
    monkeypatch.setenv('FREEHAND_SESSION', str(parent))
    monkeypatch.setenv('FREEHAND_PARENT_GOAL', 'e' * 32)
    monkeypatch.setenv('FREEHAND_GOAL_TASK', 'check-mac')
    child = Agent(session.create(tmp_path, interactive=False))
    child.start()
    assert child.meta['parent_task'] == 'check-mac' and child.active_goal is None
    assert all('goal' not in t['name'] for t in child.tools)
    forked = Agent(session.fork(child.h))
    forked.start()
    assert 'parent_task' not in forked.meta and 'parent_goal' not in forked.meta


def test_corrupt_history_does_not_start_a_new_run(tmp_path, peer):
    a = start(tmp_path, peer)
    a.save_goal(dict(status='active', objective='verify', worker_scope='e' * 32, steps=1,
                     timeline=[[dict(id='x', check='bad parent', parent='x')]]))
    assert 'Invalid goal task history' in a.goal_status()
    assert 'Invalid goal task history' in a.goal_command('resume', False, a.cancel)
    assert not peer.requests and a.read_goal()['steps'] == 1


def test_real_caller_observes_changed_policy(tmp_path, peer, monkeypatch):
    # With priority ignored, the earlier definition wins. A second scheduler in the adapter would mask this.
    monkeypatch.setattr(goal_tree.policy, 'prefer', lambda *_: False)
    peer.script = [tasks(1, B, A), [call('bash', 2, command='printf %s "$FREEHAND_GOAL_TASK" > assigned')]]
    a = start(tmp_path, peer)
    a.submit('verify', goal='--steps 2 verify')
    assert (tmp_path / 'work' / 'assigned').read_text() == 'b'


def test_same_failure_on_same_leaf_stalls_despite_different_receipt_ids(tmp_path, peer):
    peer.script = [tasks(1, A, B)] + [[call('bash', k, command='false')] for k in range(2, 5)]
    a = start(tmp_path, peer)
    assert a.submit('verify', goal='--steps 5 verify')[0] == 'stopped_goal_stalled'
    assert len(peer.requests) == 4 and a.read_goal()['status'] == 'paused'
    assert len(a.review_evidence(a.read_goal()['evidence_scope'])) == 3


def test_ambiguous_root_requests_selection_before_dispatch(tmp_path, peer):
    peer.script = [[call('bash', 1, command='true'), call('bash', 2, command='false')],
                   [call('update_goal', 3, status='complete', reason='Check first exit')],
                   [call('update_goal', 4, status='complete', reason='Check first exit', receipts=['t001_c1'])],
                   accept('t001_c1'), [say('OK')]]
    a = start(tmp_path, peer)
    assert a.submit('verify', goal='verify')[0] == 'replied'
    assert peer.requests[2]['tools'] and 'Select receipt IDs' in str(peer.requests[2]['input'])
    assert len(peer.requests) == 5 and set(packet(peer)['observations']) == {'t001_c1'}


def test_same_command_other_leaf_starts_a_new_failure_sequence(tmp_path, peer):
    peer.script = [tasks(1, A, B)] + [[call('bash', k, command='false', task_id=key)]
                                     for k, key in enumerate(('a', 'a', 'b'), 2)]
    a = start(tmp_path, peer)
    assert a.submit('verify', goal='--steps 4 verify')[0] == 'stopped_goal_limit'
    assert 'goal task b · receipt' in a.items[-1]['output']
