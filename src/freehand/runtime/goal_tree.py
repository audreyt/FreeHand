# not Bend: Freehand's JSON tool protocol, event projection and display adapter for the generated goal policy.
"""A goal owns one append-only sequence of atomic task batches, not a mutable copy of its plan in the chat."""
from __future__ import annotations

import re
from typing import Any

try:
    from . import goal_policy as policy
except ImportError:  # standalone runtime
    import goal_policy as policy

ROOT = 'root'
ID = r'[A-Za-z0-9][A-Za-z0-9_.-]*'
PENDING, ACTIVE, BLOCKED, DONE = [policy.label(n) for n in range(4)]
REVIEW, WORK, RECHECK, WAIT = range(4)
ACTIONS = ('review', 'work', 'recheck-blocked', 'wait')
RECEIPTS = {'type': 'array', 'items': {'type': 'string'}, 'description': 'Bash receipt IDs for this check.'}
TASKS = {
    'type': 'array',
    'description': ('One atomic batch. Define siblings together, parents first: id, check, optional parent (root), '
                    'weight (1), priority (0 highest to 4, inherited). Initially pending or active, no receipts. '
                    'Split unfinished leaves only. For existing '
                    'leaves send id, status, note and, for done only, receipts. Omit definition fields or repeat '
                    'their exact values. Reopen done with active to recheck.'),
    'items': {'type': 'object', 'properties': {
        'id': {'type': 'string', 'pattern': '^' + ID + '$'}, 'check': {'type': 'string'},
        'parent': {'type': 'string'}, 'weight': {'type': 'integer', 'minimum': 1},
        'priority': {'type': 'integer', 'minimum': 0, 'maximum': 4},
        'status': {'type': 'string', 'enum': [PENDING, ACTIVE, BLOCKED, DONE]},
        'note': {'type': 'string'}, 'receipts': RECEIPTS,
    }, 'required': ['id'], 'additionalProperties': False},
}


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def valid_ids(ids: Any) -> bool:
    return isinstance(ids, list) and all(_text(i) for i in ids) and len(set(ids)) == len(ids)


def _rank(row: dict) -> tuple[bool, int, bool]:
    return row['status'] == BLOCKED, row['priority'], row['status'] == ACTIVE


class Tree:
    """Parents precede children. Replay is iterative even for deeply nested plans. Never replay a tool call."""

    def __init__(self, events: list) -> None:
        if not isinstance(events, list):
            raise ValueError('Malformed task timeline.')
        self.nodes: dict[str, dict] = {
            ROOT: dict(id=ROOT, parent=None, weight=1, priority=4, status=PENDING, epoch=0, receipts=[])}
        self.children: dict[str, list[str]] = {}
        self.events = events
        for index, batch in enumerate(events, 1):
            self._read(batch, index)
        self.next: dict | None = None
        # Derive group state bottom-up. Never accept a model-supplied subtotal.
        for key in reversed(self.nodes):
            row = self.nodes[key]
            if key not in self.children:
                row['percent'] = 100 if row['status'] == DONE else 0
                continue
            children = [self.nodes[k] for k in self.children[key]]
            states = {c['status'] for c in children}
            row['status'] = policy.label(policy.group(states == {DONE}, ACTIVE in states, BLOCKED in states))
            total = sum(c['weight'] for c in children)
            policy.credit(total, 100)  # Reject unrepresentable totals on definition, not on future completion.
            points = sum(policy.credit(c['weight'], c['percent']) for c in children)
            row['percent'] = policy.share(points, total)
        for row in self.leaves():
            if row['status'] != DONE and (self.next is None or policy.prefer(*_rank(row), *_rank(self.next))):
                self.next = row

    def _read(self, batch: list, index: int) -> None:
        if not isinstance(batch, list) or not batch:
            raise ValueError('Provide a nonempty tasks array.')
        changed: set[str] = set()
        defined: set[str] = set()
        split: set[str] = set()
        for item in batch:
            key = item.get('id') if isinstance(item, dict) else None
            if not isinstance(key, str) or not re.fullmatch(ID, key) or key == ROOT or key in changed:
                raise ValueError('Invalid, reserved or duplicate task id.')
            changed.add(key)
            old = self.nodes.get(key)
            defining = 'check' in item
            fields = ({'id', 'parent', 'weight', 'priority', 'check'} if defining
                      else {'id', 'status', 'note', 'receipts'})
            if not policy.patch(old is not None, defining, set(item) <= fields):
                raise ValueError('Define a new id with check, or update only status, note and receipts.')
            if old is None:
                parent = item.get('parent', ROOT)
                source = self.nodes.get(parent) if isinstance(parent, str) else None
                if source is None or not _text(item['check']):
                    raise ValueError('A nonempty check and an existing parent are required. Define parents first.')
                weight, level = item.get('weight', 1), item.get('priority', 0)
                if type(weight) is not int or type(level) is not int or not policy.shape(weight, level):
                    raise ValueError('Use a positive integer weight and priority 0 to 4.')
                # A first child freezes the parent's share. Only its siblings in this same batch can join it.
                if not policy.split(parent not in self.children or parent in split, source['status'] == DONE,
                                    parent not in changed or parent in defined):
                    raise ValueError('Only split an unfinished leaf once. Send all siblings together.')
                split.add(parent)
                defined.add(key)
                self.children.setdefault(parent, []).append(key)
                self.nodes[key] = dict(id=key, check=item['check'], parent=parent, weight=weight,
                                       priority=policy.priority('priority' in item, level, source['priority']),
                                       status=PENDING, epoch=index, receipts=[])
                source.pop('note', None)
            else:
                status, ids = item.get('status'), item.get('receipts', [])
                if not isinstance(status, str) or policy.phase(status) >= 4 or not valid_ids(ids):
                    raise ValueError('Invalid task status or receipt list.')
                if not policy.change(key not in self.children, status == DONE, bool(ids), _text(item.get('note'))):
                    raise ValueError('Change only leaves, with a note and receipts exactly when done.')
                old.update(status=status, note=item['note'], receipts=ids,
                           epoch=policy.epoch(old['status'] == DONE, old['epoch'], index))

    def leaves(self):
        return (row for key, row in self.nodes.items() if key not in self.children)

    @property
    def percent(self) -> int:
        return self.nodes[ROOT]['percent']

    def route(self, waiting: bool = False) -> int:
        return policy.route(waiting, self.next is not None, self.next is not None and self.next['status'] == BLOCKED)

    def summary(self) -> str:
        row = self.next
        # Only a validated ID goes into the live harness meter, never model-written instructions.
        tail = 'review' if row is None else f"{ACTIONS[self.route()]} {row['id']}"
        return f'Tasks {self.percent}% · Next: {tail}'

    def describe(self, accepted: bool = False) -> str:
        head = self.summary() if not accepted else 'Tasks 100% · reviewed'
        lines = [head]
        stack = [(k, 0) for k in reversed(self.children.get(ROOT, []))]
        while stack:
            key, depth = stack.pop()
            row = self.nodes[key]
            mark = {DONE: '✓', ACTIVE: '◐', BLOCKED: '!', PENDING: '○'}[row['status']]
            note = f" — {row['note']}" if row.get('note') else ''
            lines.append('  ' * depth + f"{mark} {key} · {row['percent']}% · {row['check']}{note}")
            stack.extend((k, depth + 1) for k in reversed(self.children.get(key, [])))
        return '\n'.join(lines)

    def assignment(self, requested: Any) -> tuple[str, int]:
        default = policy.use_next(requested is None, requested == '')
        row = self.next if default else self.nodes.get(requested) if isinstance(requested, str) else None
        if not row or not policy.assign(row['id'] not in self.children, row['status'] == DONE,
                                        row['status'] == BLOCKED):
            raise ValueError('Use an open leaf task_id. Reopen a blocked or done leaf with active first.')
        return row['id'], row['epoch']

    def matches(self, row: dict, receipt: dict) -> bool:
        # Scope is checked when reading the journal. Older, untagged receipts only belong to the implicit root.
        return policy.binding(bool(receipt), receipt.get('task', ROOT) == row['id'],
                              receipt.get('epoch', 0) == row['epoch'])

    def view(self, evidence: dict) -> dict:
        available: dict[str, list] = {}
        for key, receipt in evidence.items():
            row = self.nodes.get(receipt.get('task', ROOT))
            if row and self.matches(row, receipt) and row['id'] not in self.children:
                available.setdefault(row['id'], []).append(key)
        return {'percent': self.percent, 'tasks': list(self.nodes.values())[1:], 'available': available,
                'action': ACTIONS[self.route()], 'next': self.next and self.next['id']}

    def _wire_batches(self, batch: list) -> list[list]:
        """Read sparse and provider-filled rows; persist only the original split/change event vocabulary."""
        if not isinstance(batch, list) or not batch:
            raise ValueError('Provide a nonempty tasks array.')
        rows, starts = [], []
        for item in batch:
            if not isinstance(item, dict) or not isinstance(item.get('id'), str):
                raise ValueError('Expected an object with a string task id.')
            if set(item) - TASKS['items']['properties'].keys():
                raise ValueError('Unknown field in task row.')
            key = item['id']
            old = self.nodes.get(key)
            if old is None:
                status, note = item.get('status', PENDING), item.get('note', '')
                if not isinstance(status, str) or not policy.initial(
                        policy.phase(status), isinstance(note, str), item.get('receipts', []) == []):
                    raise ValueError('Start new checks as pending or active without receipts.')
                rows.append({k: v for k, v in item.items() if k not in ('status', 'note', 'receipts')})
                if policy.default_parent('parent' not in item, item.get('parent') == ''):
                    rows[-1].pop('parent', None)
                if status == ACTIVE or note.strip():
                    starts.append(dict(id=key, status=status, note=note if note.strip() else 'Marked active.'))
                continue
            # An update may echo a definition, not replace it. Do not let False equal priority 0 or True equal 1.
            weight, level = item.get('weight', old['weight']), item.get('priority', old['priority'])
            if not policy.echo(item.get('check', '') in ('', old.get('check')),
                               item.get('parent', '') in ('', old['parent']),
                               type(weight) is int and weight == old['weight'],
                               type(level) is int and level == old['priority']):
                raise ValueError(f'Cannot change check, parent, weight or priority of {key}. Omit or echo them.')
            rows.append({k: v for k, v in item.items() if k in ('id', 'status', 'note', 'receipts')})
        # A group never takes a model-supplied status. Only its children determine it.
        parents = {r['parent'] for r in rows if isinstance(r.get('parent'), str)}
        starts = [r for r in starts if r['id'] not in parents]
        return [rows, starts] if starts else [rows]

    def updated(self, batch: list, evidence: dict) -> Tree:
        # Validate on an unpublished projection; a bad final row cannot leave a partial split on disk.
        tree = Tree([*self.events, *self._wire_batches(batch)])
        for row in tree.leaves():
            if not all(tree.matches(row, evidence.get(key, {})) for key in row['receipts']):
                raise ValueError(f"Missing or stale receipt for {row['id']}. Use get_goal to see available IDs.")
        return tree

    def audit(self, observations: dict, ids: list | None) -> tuple[dict, list]:
        """Index by check, not recency. The sidecar gets no commands, worker prose, or raw output."""
        if not self.events:
            if ids is None:
                return observations, []
            if not valid_ids(ids) or not ids or any(key not in observations for key in ids):
                raise ValueError('Unknown root receipt.')
            return {key: observations[key] for key in ids}, []
        selected = {}
        checks = []
        for key, row in self.nodes.items():
            if key == ROOT:
                continue
            checks.append({k: row[k] for k in ('id', 'parent', 'check', 'receipts')})
            for rid in row['receipts']:
                receipt = observations.get(rid, {})
                if not self.matches(row, receipt):
                    raise ValueError('Missing or stale evidence.')
                selected[rid] = receipt
        return selected, checks

    def uncovered(self, observed: dict, cited: set) -> list[str]:
        missing = []
        for row in self.leaves():
            ids = row['receipts'] if self.events else observed.keys()
            current = all(self.matches(row, observed.get(key, {})) for key in ids)
            if not policy.covered(bool(ids), current, bool(cited.intersection(ids))):
                missing.append(row['id'])
        return missing
