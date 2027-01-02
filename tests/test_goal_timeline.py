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


def dense(key, priority=0, weight=3, status='pending', note='', receipts=None, parent='root'):
    return dict(id=key, check='Verify ' + key, parent=parent, weight=weight, priority=priority,
                status=status, note=note, receipts=[] if receipts is None else receipts)


def batch(n, *rows, reason=''):
    return [call('update_goal', n, status='tasks', tasks=list(rows), receipts=[], reason=reason)]


def test_empty_task_id_dispatches_default_but_never_unknown_or_group(tmp_path, peer):
    peer.script = [[call('bash', 1, command='echo "$FREEHAND_GOAL_TASK" > assigned', task_id='')],
                   tasks(2, A, B), [call('bash', 3, command='echo "$FREEHAND_GOAL_TASK" >> assigned', task_id=''),
                                    call('bash', 4, command='touch bad', task_id='misspelled'),
                                    call('bash', 5, command='touch group', task_id='root')]]
    a = start(tmp_path, peer)
    assert a.submit('test', goal='--steps 3 test')[0] == 'stopped_goal_limit'
    assert (tmp_path / 'work' / 'assigned').read_text().splitlines() == ['root', 'a']
    assert not any((tmp_path / 'work' / path).exists() for path in ('bad', 'group'))
    assert not any('strict' in t for t in a.tools)
    assert all(t.get('strict') is False for t in peer.requests[0]['tools'] if t['name'] in ('bash', 'update_goal'))


@pytest.mark.parametrize('active', [False, True])
def test_filled_fields_after_stall_replay_and_complete(tmp_path, peer, active):
    a = start(tmp_path, peer)
    peer.script = [[call('bash', i, command='false')] for i in range(1, 4)]
    assert a.submit('test', goal='Verify three exits')[0] == 'stopped_goal_stalled'
    assert a.read_goal()['status'] == 'paused' and a.read_goal()['steps'] == 3
    a = Agent(a.h)
    a.start()
    first = dense('first', status='active', note='Checking') if active else dense('first')
    middle, last = dense('second', 1), dense('third', 2, 2)
    peer.script += [batch(1, first, middle, last, reason='Three tasks' if active else ''),
                   [call('bash', 2, command='true', task_id='')],
                   batch(3, dict(first, status='done', note='Checked', receipts=['t005_c1']))]
    assert a.submit('resume', goal='resume --steps 3')[0] == 'stopped_goal_limit'
    assert 'Tasks 37% · Next: work second' in a.goal_status()
    assert 'Define criteria first' not in str(peer.requests[4]['input'])
    assert 'first' in json.dumps(peer.requests[4]['input'])
    tree = goal_tree.Tree(a.read_goal()['timeline'])
    assert set(tree.events[0][0]) == {'id', 'parent', 'check', 'priority', 'weight'}
    assert tree.nodes['first']['epoch'] == 1
    assert tree.nodes['first']['receipts'] == ['t005_c1']
    peer.script += [[call('bash', 4, command='true', task_id=''), call('bash', 5, command='true', task_id='third')],
                    batch(6, dict(middle, status='done', note='Checked', receipts=['t007_c1']),
                          dict(last, status='done', note='Checked', receipts=['t007_c2'])),
                    accept('t005_c1', 't007_c1', 't007_c2'), [say('Complete')]]
    b = Agent(a.h)
    b.start()
    assert b.submit('resume', goal='resume --steps 6') == ('replied', 'Complete')
    assert b.read_goal()['status'] == 'complete'
    # Three repeated failures + three planning and checking turns + three finishing turns.
    assert b.read_goal()['steps'] == 9 and len(peer.requests) == 10
    assert len([r for r in peer.requests if 'observations' in str(r['input']) and not r['tools']]) == 1
    assert len(packet(peer)['checks']) == 3


def test_nested_rows_and_active_initial_state():
    initial = [dense('group'), dense('one', parent='group', status='active', note='Checking'),
               dense('two', parent='group', priority=1)]
    tree = goal_tree.Tree([]).updated(initial, {})
    assert tree.next['id'] == 'one' and tree.nodes['one']['status'] == 'active'
    assert tree.nodes['one']['note'] == 'Checking' and tree.nodes['group']['status'] == 'active'
    assert tree.percent == 0 and tree.assignment('') == ('one', 1)
    receipt = {'t001_c1': {'task': 'one', 'epoch': 1}}
    row = dict(initial[1], status='done', note='Checked', receipts=['t001_c1'])
    after = tree.updated([row], receipt)
    assert after.percent == 50 and after.next['id'] == 'two'
    assert goal_tree.Tree(after.events).describe() == after.describe()
    with pytest.raises(ValueError):
        after.assignment('one')


@pytest.mark.parametrize('alter', [dict(check='replace'), dict(parent='other'), dict(weight=2),
                                   dict(priority=1), dict(priority=False), dict(weight=True), dict(steps=99),
                                   dict(receipts=['fake']), dict(status='done')])
def test_full_row_update_cannot_change_definition_or_smuggle_claims(alter):
    before = goal_tree.Tree([[dict(id='a', check='Verify a', weight=3, priority=0)]])
    with pytest.raises(ValueError):
        before.updated([dict(dense('a', status='active', note='Checking'), **alter)], {})
    assert before.nodes['a']['status'] == 'pending' and len(before.events) == 1


@pytest.mark.parametrize('alter', [dict(status='done'), dict(status='blocked'), dict(note=4), dict(status='other'),
                                   dict(receipts=['stolen']), dict(receipts=False), dict(extra=''), dict(weight=0)])
def test_full_definition_cannot_grant_credit(alter):
    with pytest.raises(ValueError):
        goal_tree.Tree([]).updated([dense('first'), dict(dense('last'), **alter)], {})


def test_dense_envelope_rejects_unknown_fields_budget_and_cross_purpose_evidence(tmp_path, peer):
    bad = dict(status='tasks', tasks=[dense('a')], reason='', receipts=[])
    peer.script = [[call('update_goal', i, **dict(bad, **extra))] for i, extra in enumerate(
        (dict(receipts=['outside']), dict(token_budget=999), dict(reason=4)), 1)]
    a = start(tmp_path, peer)
    assert a.submit('test', goal='--steps 3 test')[0] == 'stopped_goal_limit'
    assert not a.read_goal().get('timeline') and not a.read_goal().get('token_budget')
    assert all('Define criteria first' not in str(req['input']) for req in peer.requests)


def test_dense_complete_with_only_one_root_receipt(tmp_path, peer):
    peer.script = [[call('bash', 1, command='true')],
                   [call('update_goal', 2, status='complete', tasks=[], receipts=[], reason='Checked exit')],
                   accept('t001_c1'), [say('OK')]]
    a = start(tmp_path, peer)
    assert a.submit('test', goal='--steps 4 test') == ('replied', 'OK')
    assert a.read_goal()['status'] == 'complete'


def test_real_terminal_only_rejected_goal_tool_is_failed(tmp_path, isolated_home, peer):
    session.save_setting('api_base', peer.url)
    peer.script = [[call('get_goal', 1)], tasks(2, A), tasks(3, dict(id='missing'))]
    driver = Driver(session.create(tmp_path, interactive=True), tmp_path)
    try:
        driver.turn('/goal --steps 3 test')
        headers = [line.strip() for line in driver.out.splitlines() if '├─ todo' in line]
        assert len(headers) == 3 and ['failed' in line for line in headers] == [False, False, True], headers
        assert 'Task batch rejected:' in driver.out
        assert '[ ] Check first exit' in driver.out
        assert not any(word in driver.out for word in ('_goal(', '"percent"', '"objective"', 'Tasks 0%'))
    finally:
        driver.quit()


def test_goal_reply_signal_and_echo_policy_are_wired_to_callers(monkeypatch):
    from freehand.runtime import goals
    tree = goal_tree.Tree([[dict(id='a', check='Verify a', weight=3, priority=0)]])
    with pytest.raises(ValueError):
        tree.assignment('missing')
    monkeypatch.setattr(goal_tree.policy, 'use_next', lambda *_: False)
    with pytest.raises(ValueError):
        tree.assignment('')
    monkeypatch.setattr(goal_tree.policy, 'echo', lambda *_: False)
    with pytest.raises(ValueError, match='Cannot change'):
        tree.updated([dense('a', status='active', note='Working')], {})
    assert not goals.result_ok('get_goal', '{"status":"active"}')
    assert goals.result_ok('get_goal', goals.Reply('{}'))
    monkeypatch.setattr(goal_tree.policy, 'display_ok', lambda *_: False)
    assert not goals.result_ok('get_goal', goals.Reply('{}'))


def test_dense_close_cannot_drop_task_rows_or_use_unrelated_evidence(tmp_path, peer):
    peer.script = [batch(1, dense('a')), [call('bash', 2, command='true', task_id='')],
                   [call('update_goal', 3, status='complete', tasks=[dense('b')], receipts=[], reason='Checked')],
                   [call('update_goal', 4, status='paused', tasks=[], receipts=['t002_c1'], reason='Pause')],
                   [call('update_goal', 5, status='paused', tasks=[], receipts=[], reason='Paused here')]]
    a = start(tmp_path, peer)
    assert a.submit('test', goal='--steps 5 test')[0] == 'stopped_goal_paused'
    assert a.read_goal()['reason'] == 'Paused here' and len(peer.requests) == 5
    assert [e['id'] for e in a.read_goal()['timeline'][0]] == ['a']


def test_empty_parent_means_root_and_child_can_echo_its_own_priority():
    tree = goal_tree.Tree([]).updated([dense('branch', parent=''), dense('child', 1, parent='branch')], {})
    assert tree.nodes['branch']['parent'] == 'root' and tree.next['priority'] == 1
    active = tree.updated([dense('child', 1, parent='branch', status='active', note='Started')], {})
    assert active.nodes['child']['parent'] == 'branch' and active.nodes['child']['priority'] == 1
    with pytest.raises(ValueError):
        goal_tree.Tree([]).updated([dense('leaf', parent='missing')], {})
