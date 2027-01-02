# not Bend: adapt a successful goal reply to Rich text; todo_policy governs folding and review badges.
"""A terminal snapshot, never a second source of goal state. No command output or evidence in the log."""
from __future__ import annotations

from typing import Any, Callable

from rich.console import Console
from rich.text import Text

from freehand import todo_policy as policy
from freehand.runtime.goal_tree import ACTIVE, BLOCKED, DONE, ROOT


_MARKS = {DONE: ('[✓]', 'dim'), ACTIVE: ('[•]', 'accent.bold'), BLOCKED: ('[!]', 'warn')}


def _roman(number: int) -> str:
    out = ''
    for n, digits in ((1000, 'M'), (900, 'CM'), (500, 'D'), (400, 'CD'), (100, 'C'), (90, 'XC'),
                      (50, 'L'), (40, 'XL'), (10, 'X'), (9, 'IX'), (5, 'V'), (4, 'IV'), (1, 'I')):
        count, number = divmod(number, n)
        out += count * digits
    return out


class Todo:
    """Keep only presentation fields for reflow at a new width or on Ctrl+O. Parents precede children."""

    def __init__(self, name: str, args: dict[str, Any], data: dict, plan: dict, error: str | None,
                 clean: Callable[[Any], str]) -> None:
        def label(value: str) -> str:
            return ' '.join(clean(value).split())

        status = data.get('status')
        badge = policy.badge(error is None, status == 'pending_review', status == 'complete')
        self.header = Text('todo', style='bold')
        if name == 'get_goal':
            self.header.append(' view', style='dim')
        self.children: dict[str, list[str]] = {}
        self.rows: dict[str, tuple[str, str, str]] = {}
        self.focus: set[str] = set()
        self.tally: dict[str, tuple[int, int]] = {}
        self.detail = ''
        self.role = 'dim'
        if not badge:
            self.header.append(' · failed', style='err')
            self.detail, self.role = clean(error or 'Goal request rejected.'), 'err'
            return

        touched = {row['id'] for row in args['tasks']} if args.get('status') == 'tasks' else set()
        for row in plan.get('tasks', []):
            key, state = row['id'], row['status']
            self.children.setdefault(row['parent'], []).append(key)
            self.rows[key] = (label(row['check']), state, label(row.get('note', '')) if state == BLOCKED else '')
            if policy.attention(key in touched, key == plan.get('next'), state == ACTIVE, state == BLOCKED):
                self.focus.add(key)
        for key in reversed(self.rows):
            if key not in self.children:
                self.tally[key] = (int(self.rows[key][1] == DONE), 1)
                continue
            self._group(key)
        if self.rows:
            done, total = self._group(ROOT)
            self.header.append(f" · {done}/{total} done · {plan['percent']}%", style='dim')
        elif data.get('objective'):
            self.detail = label(data.get('criteria') or data['objective'])
        if badge == 3:
            self.header.append(' · reviewed', style='ok')
        elif badge == 2:
            self.header.append(' · pending review', style='warn')
        elif status in ('paused', 'blocked'):
            self.header.append(f' · {status}', style='warn')
        if data.get('reason'):
            self.detail = label(data['reason'])

    def _group(self, key: str) -> tuple[int, int]:
        done = total = 0
        for child in self.children[key]:
            count, size = self.tally[child]
            done, total = done + count, total + size
            if child in self.focus:
                self.focus.add(key)
        self.tally[key] = (done, total)
        return done, total

    def render(self, console: Console, expanded: bool, gutter: Callable, branch: str, pipe: str) -> Text:
        out = gutter(console, Text(branch, 'rule'), self.header, Text(pipe + '  ', 'rule'))

        def line(depth: int, marker: str, body: str, role: str, *, strike: bool = False) -> None:
            # gutter reserves at least ten cells for the body. Ordinals can be wider than a checkbox.
            room = max(0, console.width - len(pipe) - len(marker) - 10)
            pad = pipe + ' ' * min(3 + depth * 2, room)
            prefix = Text(pad, 'rule')
            prefix.append(marker, role)
            text = Text(body, role)
            if strike:
                prefix.stylize('strike', len(pad))
                text.stylize('strike')
            out.append('\n')
            out.append_text(gutter(console, prefix, text, Text(pad + ' ' * len(marker), 'rule')))

        def children(parent: str, depth: int):
            index = 0
            for key in self.children.get(parent, []):
                if key in self.children:
                    index += 1
                yield key, depth, index

        stack = list(children(ROOT, 0))
        stack.reverse()
        while stack:
            key, depth, index = stack.pop()
            check, state, note = self.rows[key]
            if key in self.children:
                ordinal = _roman(index) + '. '
                if policy.show_phase(expanded, len(self.children[ROOT]) == 1, key in self.focus):
                    line(depth, ordinal, check, 'accent.bold')
                    stack.extend(reversed(list(children(key, depth + 1))))
                else:
                    done, total = self.tally[key]
                    line(depth, ordinal, f'{check} - {done}/{total} done', 'dim')
            else:
                mark, role = _MARKS.get(state, ('[ ]', ''))
                line(depth, mark + ' ', check + (' — ' + note if note else ''), role, strike=state == DONE)
        if self.detail:
            for text in self.detail.splitlines():
                line(0, '', text, self.role)
        return out
