"""On-demand search of saved, editor-readable files. No index or Tk objects."""
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
import re
from threading import Event

from .project import MAX_ENTRIES, ProjectError, check_private_text


MAX_RESULTS = 200
MAX_FILES = 2000
MAX_FOLDERS = 200
MAX_DEPTH = 12
MAX_TEXT_BYTES = 32 * 1024 * 1024
_GENERATED = {'build', 'dist', 'target', 'out', 'coverage', 'htmlcov', 'vendor', 'generated',
              '__generated__', 'obj', 'node_modules', '__pycache__', 'venv'}
_JOINED = re.compile(r'[\w-]{2}')


@dataclass(frozen=True)
class Hit:
    path: Path
    line: int | None = None
    needle: str = ''
    preview: str = ''
    whole_words: slice = field(default_factory=lambda: slice(None), repr=False, compare=False)


@dataclass(frozen=True)
class Results:
    hits: tuple[Hit, ...]
    limit: str = ''
    skipped: bool = False


def read_hit(hit, project):
    """Reopen through the normal file guards, never from the search preview."""
    document = project.read(hit.path)
    if hit.line is not None:
        lines = document.text.split('\n')
        if hit.line > len(lines) or hit.needle not in lines[hit.line - 1]:
            raise ProjectError('Match changed on disk. Search again.')
    return document


def _whole_words(text, left, right):
    # Exclude only words crossing a window edge, never scan past the preview.
    # Count from each end: whitespace stripped at one end cannot affect the
    # opposite offset, and a stripped separator is already a word boundary.
    start, stop = left, right
    while start < stop and start and _JOINED.fullmatch(text, start - 1, start + 1):
        start += 1
    while stop > start and _JOINED.fullmatch(text, stop - 1, stop + 1):
        stop -= 1
    return slice(start - left, stop - right or None)


def _lines(document, needle):
    # Use only the editor's normalized LF boundaries (not Unicode splitlines).
    text = document.text
    start = number = 0
    while (pos := text.find(needle, start)) != -1:
        number += text.count('\n', start, pos) + 1
        end = text.find('\n', pos)
        if end == -1:
            end = len(text)
        left = max(start, text.rfind('\n', start, pos) + 1, pos - 24)
        right = min(end, left + 96)
        excerpt = text[left:right]
        preview = ''.join(c if c.isprintable() else ' ' for c in excerpt).strip()
        yield Hit(document.path, number, needle, preview, _whole_words(text, left, right))
        start = end + 1


def search(project, query, names=False, cancel=None):
    """Breadth first, with budgets even for inaccessible folders and misses."""
    if len(query) > 256 or not query.strip() or '\n' in query or '\r' in query:
        raise ProjectError('Enter one line of text (1–256 characters).')
    check_private_text(query)
    if names:
        query = query.replace('\\', '/').casefold()
    cancel = cancel or Event()
    pending = deque([Path()])
    folders = 1  # Count on admission so even the queue is bounded.
    files = size = 0
    hits = []
    limit = ''
    skipped = False
    while pending:
        if cancel.is_set():
            return Results(())
        directory = pending.popleft()
        try:
            entries, limited = project.listing(directory)
        except ProjectError:
            if not directory.parts:
                raise
            skipped = True
            continue
        if limited:
            limit = f'{MAX_ENTRIES} entries per folder'
        for name, folder in entries:
            if cancel.is_set():
                return Results(())
            path = directory / name
            if folder:
                if name.casefold() in _GENERATED:
                    continue
                if len(path.parts) > MAX_DEPTH:
                    limit = f'depth {MAX_DEPTH}'
                elif folders >= MAX_FOLDERS:
                    limit = f'{MAX_FOLDERS} folders'
                else:
                    pending.append(path)
                    folders += 1
                continue
            if files >= MAX_FILES:
                return Results(tuple(hits), f'{MAX_FILES} files', skipped)
            files += 1
            if names and query not in path.as_posix().casefold():
                continue
            try:
                # Even Quick Open must exclude binary, oversized and private text.
                document = project.read(path)
            except ProjectError:
                skipped = True
                continue
            if cancel.is_set():
                return Results(())
            size += len(document.text.encode('utf-8'))
            if size > MAX_TEXT_BYTES:
                return Results(tuple(hits), f'{MAX_TEXT_BYTES:,} text bytes', skipped)
            for hit in (Hit(path),) if names else _lines(document, query):
                if cancel.is_set():
                    return Results(())
                hits.append(hit)
                if len(hits) >= MAX_RESULTS:
                    return Results(tuple(hits), f'{MAX_RESULTS} results', skipped)
    return Results(tuple(hits), limit, skipped)
