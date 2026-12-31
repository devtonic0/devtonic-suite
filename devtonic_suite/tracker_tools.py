"""Allowlisted fields for saved Progress and Mission, never the full config or a live plan."""
import json
from uuid import uuid4

from . import mission
from .progress import Item, MAX_ITEMS
from .project import MISSION_FILE, ProjectError, check_private_text


def _label(text):
    # Recheck decoded JSON strings, including escaped package tokens and hidden text.
    if not text.isprintable():
        raise ProjectError('Progress requires plain single-line labels.')
    check_private_text(text, for_tools=True)
    return text


def projection(project, data):
    # Apply the same whole-document validation as Mission. Explicitly pick each
    # field so future additions to its UI view cannot broaden model access.
    view = mission.Mission(project)._view(MISSION_FILE, data, '')
    return {'configured': True,
            'tasks': [{'index': i, 'text': _label(row['text']), 'done': row.get('done', False)}
                      for i, row in enumerate(data.get('todos', []))],
            'phases': [{'index': row['index'], 'name': _label(row['name']), 'status': _label(row['status'])}
                       for row in view['phases']]}


def _quote(text):
    # Only existing titles can exceed this bound. Never shorten an insertion.
    return json.dumps(text if len(text) <= 240 else text[:239] + '…', ensure_ascii=False)


def change(data, args):
    """One row per approval. Never reconstruct an existing row from agent data."""
    if 'task_index' in args or 'text' in args:
        key, label, rows = 'task_index', 'Progress task', data.setdefault('todos', [])
        title, field, default = 'text', 'done', False
    else:
        key, label, rows = 'phase_index', 'Mission phase', data.setdefault('phases', [])
        title, field, default = 'name', 'status', 'pending'
    if args.keys() not in ({title, field}, {key, field}, {key, title}, {key, 'remove'}):
        raise ProjectError('Specify a new task or phase, or one change to the latest read_progress index.')
    index = args.get(key, len(rows))
    if title in args:
        text = Item(args[title]).title
        if any(i != index and row[title].strip().casefold() == text.strip().casefold() for i, row in enumerate(rows)):
            raise ProjectError(f'{label} already saved. Use its {key} from read_progress.')
    if key not in args:
        if index >= MAX_ITEMS:
            raise ProjectError('The project tracker has reached its row limit.')
        rows.append({'id': str(uuid4()), **args})
        preview = f'Append {label} at index {index}: {_quote(args[title])}\n{field}: {json.dumps(args[field])}'
        return {key: index, field: args[field]}, preview
    if index >= len(rows):
        raise ProjectError('Use an index returned by read_progress.')
    row = rows[index]
    if 'remove' in args:
        if not args['remove']:
            raise ProjectError('To remove an obsolete entry, specify remove=true.')
        rows.pop(index)
        preview = (f'Remove {label} at index {index}: {json.dumps(row[title], ensure_ascii=False)}\n'
                   f'{field}: {json.dumps(row.get(field, default))}\nThis also removes any metadata on this row.')
        return {key: index, 'removed': True, 'hint': 'Call read_progress again; indices changed.'}, preview
    if title in args:
        field = title
    old, new = row.get(field, default), args[field]
    if old == new:
        raise ProjectError('Progress already has that value. No change made.')
    row[field] = new
    preview = (f'{label} at index {index}: {_quote(row[title])}\n'
               f'{field}: {json.dumps(old, ensure_ascii=False)} → {json.dumps(new)}')
    return ({key: index, 'renamed': True} if field == title else args), preview
