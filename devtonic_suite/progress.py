"""Explicit project backlog. Presentation order never becomes file order."""
from dataclasses import dataclass
import json
from pathlib import Path

from .project import Document, PROGRESS_FILE, ProjectError, check_private_text


ORDERS = ('Original order', 'Unfinished first', 'Completed first')
MAX_ITEMS = 1000
_INVALID = 'Unrecognized devtonic-progress.json. Check the project file before reloading.'


@dataclass(frozen=True)
class Item:
    title: str
    done: bool = False

    def __post_init__(self):
        if (not isinstance(self.title, str) or not self.title.strip()
                or not self.title.isprintable() or len(self.title) > 240):
            raise ProjectError('Use a single line of 1–240 printable characters.')
        check_private_text(self.title)  # Also check after decoding JSON escape sequences.
        if not isinstance(self.done, bool):
            raise ProjectError(_INVALID)


def visible_indices(items, order, hide_completed):
    indices = [i for i, item in enumerate(items) if not (hide_completed and item.done)]
    if order != ORDERS[0]:
        indices.sort(key=lambda i: items[i].done, reverse=order == 'Completed first')
    return indices


@dataclass(frozen=True)
class Backlog:
    document: Document | None
    items: tuple[Item, ...]

    def save(self, project, items, *, check_source=None):
        if len(items) > MAX_ITEMS:
            raise ProjectError('Progress supports up to 1,000 items.')
        if items == self.items:
            if load_progress(project) != self:
                raise ProjectError('File changed. Reload before saving.')
            return self
        data = {'version': 1, 'items': [{'title': item.title, 'done': item.done} for item in items]}
        text = json.dumps(data, ensure_ascii=False, indent=2) + '\n'
        if self.document is None:
            document = project.create_progress(text, check_source=check_source)
        elif self.document.path == Path(PROGRESS_FILE):
            document = project.save(self.document, text, check_source=check_source)
        else:
            raise ProjectError(_INVALID)
        return Backlog(document, items)


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ProjectError(_INVALID)
    return obj


def load_progress(project):
    document = project.read(PROGRESS_FILE, missing_ok=True)
    if document is None:
        return Backlog(None, ())
    try:
        data = json.loads(document.text, object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        raise ProjectError(_INVALID) from None
    if (not isinstance(data, dict) or data.keys() != {'version', 'items'}
            or type(data['version']) is not int or data['version'] != 1
            or not isinstance(data['items'], list) or len(data['items']) > MAX_ITEMS):
        raise ProjectError(_INVALID)
    items = []
    for row in data['items']:
        if not isinstance(row, dict) or row.keys() != {'title', 'done'}:
            raise ProjectError(_INVALID)
        items.append(Item(row['title'], row['done']))
    return Backlog(document, tuple(items))
