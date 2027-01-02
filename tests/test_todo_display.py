# not Bend: exercise actual Rich and prompt_toolkit layout, the installed tool protocol and the offline turn loop.
import io
import json

import pytest
from rich.console import Console

from fakes import FakeResponses, call, make_session, say
from freehand import tui, ui
from freehand.runtime import goal_tree, goals
from freehand.runtime.agent import Agent


def screen(width=74):
    log = tui.ScreenLog()
    console = Console(file=log, force_terminal=True, color_system='truecolor', width=width, legacy_windows=False)
    history = tui.LogConsole(console, log)
    r = ui.Renderer(console, live=True, draw_spinner=False)
    r.logc, r.live_blocks = history, True
    return r, log


def lines(log):
    return '\n'.join(log.plain(i) for i in range(len(log.lines)))


def show(r, data, name='get_goal', args=None):
    args = args or {}
    r('tool_start', {'name': name, 'args': args})
    r('tool_end', dict(name=name, args=args, result=goals._reply(data), ok=True))


def test_todo_update_draws_omo_markers_and_reflows_without_leaking_receipts():
    r, log = screen(58)
    tree = goal_tree.Tree([[
        dict(id='done', check='先查附件', weight=3),
        dict(id='open', check='查核資料與回覆內容，確認日期與地點都正確。'),
        dict(id='wait', check='等候確認'), dict(id='stop', check='索取資料')], [
        dict(id='done', status='done', note='ok', receipts=['proof123']),
        dict(id='open', status='active', note='working'),
        dict(id='stop', status='blocked', note='缺少附件')]])
    show(r, tree.view({}), 'update_goal', dict(status='tasks', tasks=[dict(id='done')]))
    assert '1/4 done' in lines(log) and '50%' in lines(log)
    assert '[✓] 先查附件' in lines(log) and '[•] 查核資料' in lines(log)
    assert '[ ] 等候確認' in lines(log) and '[!] 索取資料' in lines(log) and '缺少附件' in lines(log)
    assert all(x not in lines(log) for x in ('epoch', 'proof123', '_goal(', '"tasks"', '"percent"'))
    assert any('strike' in st for row in log.view(80) for st, _ in row)
    r.logc.reflow(24)
    log.sel = ((0, 0), (len(log.lines) - 1, 24))
    assert '查核資料與回覆內容，確認日期與地點都正確。' in log.selected()
    assert all(tui.get_cwidth(line) <= 24 for line in lines(log).splitlines())
    r.logc.reflow(84)
    assert '[•] 查核資料與回覆內容，確認日期與地點都正確。' in lines(log)


def test_todo_nested_touch_and_ctrl_o():
    r, log = screen()
    tree = goal_tree.Tree([[
        dict(id='v', check='Validate'), dict(id='a', parent='v', check='Check first'),
        dict(id='p', check='Publish'), dict(id='b', parent='p', check='Make preview'),
        dict(id='z', check='Archive'), dict(id='sub', parent='z', check='Nested'),
        dict(id='c', parent='sub', check='File locally'), dict(id='w', check='Waiting'),
        dict(id='d', parent='w', check='Confirm')], [
        dict(id='a', status='active', note='working'), dict(id='b', status='done', note='ok', receipts=['id']),
        dict(id='d', status='blocked', note='Missing source')]])
    show(r, tree.view({}), 'update_goal', dict(status='tasks', tasks=[dict(id='b')]))
    folded = lines(log)
    assert 'I. Validate' in folded and '[•] Check first' in folded
    assert 'II. Publish' in folded and '[✓] Make preview' in folded
    assert 'III. Archive - 0/1 done' in folded and 'File locally' not in folded
    assert 'IV. Waiting' in folded and '[!] Confirm' in folded and 'Missing source' in folded
    r.expanded = True
    r.logc.reflow(74, force=True)
    assert 'Nested' in lines(log) and '[ ] File locally' in lines(log) and 'III. Archive -' not in lines(log)
    r.expanded = False
    r.logc.reflow(74, force=True)
    assert lines(log) == folded
    show(r, tree.view({}), 'update_goal', dict(status='tasks', tasks=[dict(id='c')]))
    assert 'File locally' in lines(log).split(folded.strip())[-1]
    assert 'II. Publish - 1/1 done' in lines(log)


def test_todo_read_without_plan_and_failed_submission_are_not_json():
    buf = io.StringIO()
    r = ui.Renderer(Console(file=buf, width=62), draw_spinner=False, live=False)
    show(r, dict(objective='Check dates', plan={'tasks': []}, status='active', tokens_used=1123))
    show(r, dict(objective='Check dates', criteria='Use original dates'), 'create_goal', {'objective': 'private-arg'})
    r.tool_start('update_goal', {'tasks': [{'check': 'private-arg'}]})
    r.tool_end('update_goal', {}, 'Task batch rejected: cannot split.\nTry a leaf.')
    out = buf.getvalue()
    assert 'Check dates' in out and 'Use original dates' in out and 'failed' in out and 'Try a leaf.' in out
    assert not any(key in out for key in ('private-arg', '_goal(', 'tokens_used', '{'))


@pytest.mark.parametrize('approved', [True, False])
def test_todo_final_reply_uses_post_review_tree_but_model_keeps_original_result(tmp_path, approved):
    reviewer = dict(verdict='pass' if approved else 'pending', receipts=['t002_c1'] if approved else [],
                    reason='Checked' if approved else 'Missing proof', suggestion='')
    peer = FakeResponses([[call('update_goal', 1, status='tasks', tasks=[dict(id='a', check='Verify dates')])],
                               [call('bash', 2, command='true')],
                               [call('update_goal', 3, status='tasks', tasks=[
                                   dict(id='a', status='done', note='Exit OK', receipts=['t002_c1'])])],
                               [say(json.dumps(reviewer))], [say('Report')]])
    try:
        a = Agent(make_session(tmp_path, peer.url))
        a.start()
        r, log = screen()
        a.observer = r
        a.submit('test', goal='Verify dates')
        out = lines(log)
        assert 'update_goal(' not in out and '"receipts"' not in out
        assert 'Tasks 0%' not in out and 'Tasks 100%' not in out
        if approved:
            assert '[✓] Verify dates' in out and '1/1 done' in out and 'reviewed' in out
        else:
            assert '[•] Verify dates' in out and 'pending review' in out.lower() and 'reviewed' not in out
        result = [i['output'] for i in a.items if i['type'] == 'function_call_output'][-1]
        assert set(json.loads(result)) == {'status', 'reason'}
    finally:
        peer.close()


def test_todo_status_not_inferred_from_weight_and_terminal_escape_is_not_executed():
    r, log = screen(58)
    tree = goal_tree.Tree([[dict(id='a', check='Check\x1b[2J files')],
                           [dict(id='a', status='done', note='Done', receipts=['first'])]])
    show(r, {'status': 'pending_review', 'plan': tree.view({}), 'reason': 'Not reviewed yet.'})
    assert '1/1 done · 100% · pending review' in lines(log)
    assert '· reviewed' not in lines(log) and '[✓] Check files' in lines(log)
    assert not any('\x1b[2J' in raw for raw in log.lines)


def test_todo_nested_roman_prefix_reserves_its_actual_width():
    r, log = screen(28)
    definitions = [dict(id=f'g{n}', parent=f'g{n-1}' if n else 'root', check='Level') for n in range(5)]
    for n in range(8):
        definitions.extend([dict(id=f'phase{n}', parent='g4', check='這是測試的階段標題'),
                            dict(id=f'task{n}', parent=f'phase{n}', check='Nested leaf')])
    r.expanded = True
    show(r, goal_tree.Tree([definitions]).view({}))
    assert 'VIII.' in lines(log)
    assert max(map(tui.get_cwidth, lines(log).splitlines())) <= 28
    log.sel = ((0, 0), (len(log.lines) - 1, 28))
    assert log.selected().count('這是測試的階段標題') == 8
