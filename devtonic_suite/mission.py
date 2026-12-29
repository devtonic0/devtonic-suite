"""Shared Electron project document. Expose projections, not arbitrary config or paths."""
from hashlib import sha256
import json
from pathlib import Path
import re
from secrets import token_hex
from uuid import uuid4

from .profile import _unique
from .progress import MAX_ITEMS, load_progress
from .project import MISSION_FILE, PROGRESS_FILE, ProjectError, _relative, check_private_text


_INVALID = 'Check devtonic.config.json. Use a valid project object with unique JSON keys and plain text.'
_CHANGED = 'Project config changed. Copy your edits, then reload before saving.'
_FIELDS = {'mission.load': set(), 'mission.notes': {'revision', 'notes'}, 'mission.phases': {'revision', 'phases'},
           'mission.create': {'revision'}}


def valid_request(name, args):
    return args.keys() == _FIELDS.get(name)


def _text(value, limit=100_000, *, line=False):
    if not isinstance(value, str) or len(value) > limit or line and not value.strip():
        raise ProjectError(_INVALID)
    if re.search(r'[\x00-\x1f\x7f-\x9f\ud800-\udfff]', value if line else value.translate({9: 32, 10: 32, 13: 32})):
        raise ProjectError(_INVALID)
    check_private_text(value)
    return value


def _rows(value):
    if not isinstance(value, list) or len(value) > MAX_ITEMS or not all(isinstance(r, dict) for r in value):
        raise ProjectError(_INVALID)
    return value


def _reference(row):
    name = row.get('file')
    if not isinstance(name, str) or not name or len(name) > 4096 or '\\' in name:
        return {}
    try:
        path = _relative(name)
        if not path.name:
            return {}
        check_private_text(name)
    except ProjectError:
        return {}
    line = row.get('line')
    return {'file': path.as_posix(), 'line': line if type(line) is int and 1 <= line <= 1_000_000 else None}


def _card(row):
    # Unknown fields and private file references are not renderer data.
    result = {key: _text(row[key]) for key in ('name', 'detail', 'purpose', 'desc', 'why', 'status')
              if isinstance(row.get(key), str)}
    if isinstance(row.get('color'), str) and re.fullmatch('#[0-9a-fA-F]{6}', row['color']):
        result['color'] = row['color']
    stack = row.get('stack', [])
    result['stack'] = [_text(s) for s in stack if isinstance(s, str)] if isinstance(stack, list) else []
    result['refs'] = [dict(ref, note=_text(item.get('note', ''))) for item in _rows(row.get('refs') or [])
                      if (ref := _reference(item))]
    result['flow'] = []
    flow = row.get('flow') or []
    for step in flow if isinstance(flow, list) else []:
        if isinstance(step, str):
            result['flow'].append({'title': _text(step)})
        elif isinstance(step, dict):
            result['flow'].append(dict(_reference(step), title=_text(step.get('title', '')),
                                       detail=_text(step.get('detail', ''))))
    return result


def _field(row, tasks):
    if tasks:
        if type(row.get('done', False)) is not bool:
            raise ProjectError(_INVALID)
        return {'title': _text(row.get('text'), 4096, line=True), 'done': row.get('done', False)}
    return {'name': _text(row.get('name'), 512, line=True), 'status': _text(row.get('status', 'pending'), 64, line=True)}


def _edit(rows, previous, tasks=False):
    known = {'title', 'done'} if tasks else {'name', 'status'}
    seen = set()
    output = []
    for row in _rows(rows):
        if row.keys() not in (known, known | {'index'}):
            raise ProjectError(_INVALID)
        if 'index' in row:
            index = row['index']
            if type(index) is not int or not 0 <= index < len(previous) or index in seen:
                raise ProjectError(_INVALID)
            seen.add(index)
            old = previous[index]
        else:
            old = {'id': str(uuid4())}
        if tasks:
            edit = {'text': row['title'], 'done': row['done']}
        else:
            edit = {'name': row['name'], 'status': row['status']}
            if edit['status'] not in ('pending', 'active', 'done') and edit['status'] != old.get('status'):
                raise ProjectError(_INVALID)
        _field(edit, tasks)
        output.append(old | edit)
    return output


def _load(project, legacy=False):
    document = project.read_mission()
    if not document and legacy:
        document = project.read_mission(legacy=True)
    if not document:
        return None, {}
    try:
        data = json.loads(document.text, object_pairs_hook=_unique)
        if not isinstance(data, dict) or '_moved' in data:
            raise ValueError
        json.dumps(data, allow_nan=False, ensure_ascii=False).encode()
    except (ValueError, RecursionError, OverflowError):
        raise ProjectError(_INVALID) from None
    return document, data


def _encode(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2) + '\n'


class Mission:
    """Section revisions let Notes and Progress share one file without losing edits."""
    def __init__(self, project):
        self.project = project
        self._salt = token_hex(16)

    def _revision(self, source, key, value):
        # Include IDs and custom metadata, not just the displayed fields. The
        # host still rereads and pins the entire document at the write boundary.
        return sha256(json.dumps([self._salt, source, key, value]).encode()).hexdigest()

    @staticmethod
    def title(value):
        return _text(value, 4096, line=True)

    def progress(self, changes=None):
        doc, data = _load(self.project)
        if not doc:
            if changes is not None:
                raise ProjectError(_CHANGED)
            return None
        rows = _rows(data.get('todos', []))
        revision = self._revision(MISSION_FILE, 'todos', rows)
        if changes is not None:
            if changes['revision'] != revision:
                raise ProjectError(_CHANGED)
            rows = _edit(changes['items'], rows, tasks=True)
            self.project.save_mission(doc, _encode(data | {'todos': rows}))
            revision = self._revision(MISSION_FILE, 'todos', rows)
        with self.project._folder(Path()) as folder:
            try:
                folder.stat(PROGRESS_FILE)
                has_suite = True
            except FileNotFoundError:
                has_suite = False
        return {'source': MISSION_FILE, 'revision': revision, 'exists': True, 'hasSuite': has_suite,
                'maxItems': MAX_ITEMS, 'items': [dict(_field(row, True), index=i) for i, row in enumerate(rows)]}

    def handle(self, name, args):
        if not self.project or not valid_request(name, args):
            raise ProjectError('Open a project and choose a valid project action.')
        doc, data = _load(self.project, legacy=True)
        source = doc.path.as_posix() if doc else ''
        revision = self._revision(source, 'create', data)
        if name == 'mission.create':
            if args['revision'] != revision or source == MISSION_FILE:
                raise ProjectError(_CHANGED)
            if not doc:
                saved = load_progress(self.project)
                data = {'notes': '', 'todos': [{'id': str(uuid4()), 'text': item.title, 'done': item.done}
                                                for item in saved.items], 'phases': []}
            self._view(source, data, revision)
            self.project.save_mission(None, doc.text if doc else _encode(data))
            return self.handle('mission.load', {})
        if name == 'mission.load':
            return self._view(source, data, revision)
        key = name.split('.')[1]
        previous = data.get(key, '' if key == 'notes' else [])
        if source != MISSION_FILE or args['revision'] != self._revision(source, key, previous):
            raise ProjectError(_CHANGED)
        data[key] = (_text(args[key], 200_000) if key == 'notes' else _edit(args[key], _rows(previous)))
        result = self._view(source, data, self._revision(source, 'create', data))
        self.project.save_mission(doc, _encode(data))
        return result

    def _view(self, source, data, revision):
        phases = _rows(data.get('phases', []))
        notes = _text(data.get('notes', ''), 200_000)
        arch = data.get('architecture') or {}
        if not isinstance(arch, dict):
            raise ProjectError(_INVALID)
        todos = [_field(row, True) for row in _rows(data.get('todos', []))]
        return {'source': source, 'revision': revision, 'notes': notes,
                'notesRevision': self._revision(source, 'notes', notes),
                'phasesRevision': self._revision(source, 'phases', phases),
                'phases': [dict(_field(row, False), index=i) for i, row in enumerate(phases)],
                'layers': [{'name': _text(layer.get('name', '')), 'items': [_card(item) for item in _rows(layer.get('items', []))]}
                           for layer in _rows(arch.get('layers', []))],
                'features': [_card(row) for row in _rows(data.get('features', []))],
                'count': len(todos), 'done': sum(item['done'] for item in todos),
                'upNext': [item['title'] for item in todos if not item['done']][:6]}
