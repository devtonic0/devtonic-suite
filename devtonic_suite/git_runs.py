"""Desktop-only, bounded comparisons of saved project text during one run.

No Git commands, index or HEAD: the baseline includes local work and the
comparison survives a commit. It may include other writers, not authorship.
Only filtered diffs can outlive the run. Nothing here supplies model context.
"""
from collections import deque
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import re
from secrets import token_hex
import stat
from time import monotonic
from weakref import WeakKeyDictionary

from . import home, workspace_store as files
from .project import MAX_BYTES, MAX_ENTRIES, ProjectError, _relative, _safe, _version, check_private_text
from .review import check_review_path
from .search import MAX_DEPTH, MAX_FILES, MAX_FOLDERS, _GENERATED
from .worker_store import run_id


_MISSING = 'No saved comparison for this run in the selected project.'
_SOURCE = 4 * 1024 * 1024
_PATCH = 256 * 1024
_LIMIT = 1024 * 1024
_CHANGES = 80
_KEEP = 64
# Accessed only by the serialized Studio owner. A temporary window's reviews
# disappear with its Project, and cannot be looked up by a new window.
_local = WeakKeyDictionary()


@dataclass(frozen=True)
class _Scope:
    profile: str
    owner: tuple
    root: str
    identity: tuple


@dataclass
class _Review:
    scope: _Scope
    raw: bytes
    attempted: bool = False


def _scope(project):
    identity = files._root(project)  # Re-walk the trusted root, including its creation time.
    home.check_current()
    profile = home.active_home()
    if str(profile) != os.environ.get('HERMES_HOME') or profile.is_relative_to(project.root):
        raise ProjectError(_MISSING)
    owner = files._identity(home._check(profile, directory=True))
    return _Scope(str(profile), owner, str(project.root), tuple(identity))


def _path(project, text):
    path = _relative(text)
    if (path.as_posix() != text or not text.isprintable() or len(text.encode()) > 1024
            or project._in_profile(project.root / path) or any(p.casefold() in _GENERATED for p in path.parts)):
        raise ProjectError(_MISSING)
    check_review_path(path)
    check_private_text(text, for_tools=True)
    return path


def _plain(text):
    if not text.replace('\n', '').replace('\t', '').isprintable():
        raise ProjectError(_MISSING)


def _document(project, path, *, missing_ok=False):
    doc = project.read(path, missing_ok=missing_ok)
    if doc:
        _plain(doc.text)  # No hidden or bidirectional controls, even outside a diff hunk.
    return doc


class _Inventory:
    """Keep existence separate from readability, including for missing parents."""
    def __init__(self, project, stopped):
        self.paths = {}
        self.seen = set()
        self.complete = set()
        self.limited = False
        pending = deque([Path()])
        deadline = monotonic() + .2
        count = 1
        while pending:
            folder = pending.popleft()
            try:
                with project._folder(folder) as root, os.scandir(root.fd if root.fd is not None else root.path) as entries:
                    for i, entry in enumerate(entries):
                        if stopped() or monotonic() >= deadline or len(self.paths) >= MAX_FILES:
                            self.limited = True
                            return
                        if i >= MAX_ENTRIES:
                            self.limited = True
                            break
                        try:
                            path = _path(project, (folder / entry.name).as_posix())
                            self.seen.add(path)
                            info = root.stat(entry.name)
                        except ProjectError:
                            continue
                        except OSError:
                            self.limited = True
                            continue
                        if not _safe(info, project.identity[0]):
                            continue
                        if stat.S_ISDIR(info.st_mode):
                            if count >= MAX_FOLDERS or len(path.parts) > MAX_DEPTH:
                                self.limited = True
                            else:
                                pending.append(path)
                                count += 1
                        elif info.st_size <= MAX_BYTES:
                            self.paths[path] = _version(info)
                        else:
                            self.limited = True
                    else:
                        self.complete.add(folder)
            except ProjectError:
                self.limited = True

    def absent(self, path):
        # A link, private file, unreadable subtree or truncated listing is
        # never evidence of an addition/deletion in the opposite snapshot.
        while path.parts:
            if path.parent in self.complete:
                return path not in self.seen
            path = path.parent
        return False


class Capture:
    """Created on the turn thread; no discovery until an approved action."""
    def __init__(self, project, stopped=lambda: False):
        self.project = project
        self.stopped = stopped
        self.scope = self.inventory = None
        self.before = {}
        self.remaining = _SOURCE
        self.limited = self.closed = False

    def begin(self, kind=None, detail=None):
        if self.closed or self.inventory is not None or self.stopped():
            return
        try:
            if kind == 'terminal':
                from .project_command import routine_command
                if routine_command(self.project, detail):  # Verified Git metadata / JS syntax inspections.
                    return
            if self.scope is None:
                self.scope = _scope(self.project)
                self.source = self.project.for_tools()
            if kind == 'edit':
                # ProjectTools' own unified header is a hint for a narrow
                # snapshot, never evidence that an edit actually took place.
                try:
                    header = detail.split('\n', 2)[1]
                    if not header.startswith('+++ b/'):
                        raise ProjectError(_MISSING)
                    path = _path(self.source, header[6:])
                    if path in self.before:
                        return
                    if self.remaining < MAX_BYTES:
                        self.limited = True
                        return
                    doc = _document(self.source, path, missing_ok=True)
                    self.before[path] = doc
                    self.remaining -= doc.version[2] if doc else 0
                except (IndexError, ProjectError):
                    self.limited = True
                return
            # A command (or an approved chain) can affect previously unknown
            # paths. Expand only once, retaining earlier direct-edit baselines.
            self.inventory = _Inventory(self.source, self.stopped)
            self.limited |= self.inventory.limited
            deadline = monotonic() + .45
            for path, version in self.inventory.paths.items():
                if self.stopped() or monotonic() >= deadline:
                    self.limited = True
                    break
                if path in self.before:
                    continue
                if version[2] > self.remaining:
                    self.limited = True
                    continue
                self.remaining -= version[2]
                try:
                    doc = _document(self.source, path)
                    if doc.version == version:
                        self.before[path] = doc
                    else:
                        self.limited = True
                except ProjectError:
                    self.limited = True
        except Exception:
            # A review is optional. Never block, repeat or authorize a tool on its behalf.
            self.closed = True

    def _changes(self):
        from .project_command import _matches
        from .studio_git import _diff  # Pure bounded formatter, never the live Git controller.
        paths = set(self.before)
        current = None
        if self.inventory is not None:
            current = _Inventory(self.source, self.stopped)
            self.limited |= current.limited
            paths.update(path for path in current.paths if self.inventory.absent(path))
        # Check likely changes first. Never trust timestamps alone on coarse filesystems.
        same_stamp = {p for p, doc in self.before.items() if current and doc and current.paths.get(p) == doc.version}
        changes = []
        source = _SOURCE
        remaining = _PATCH
        deadline = monotonic() + .5
        for path in sorted(paths, key=lambda p: (p in same_stamp, p.as_posix())):
            if self.stopped() or monotonic() >= deadline or len(changes) >= _CHANGES:
                self.limited = True
                break
            prior = self.before.get(path)
            try:
                if current and path not in current.paths:
                    if not current.absent(path):
                        self.limited = True
                        continue
                    doc = None
                else:
                    size = current.paths[path][2] if current else MAX_BYTES
                    if size > source:
                        self.limited = True
                        continue
                    source -= size
                    if path in same_stamp and _matches(self.source, prior):
                        continue
                    doc = _document(self.source, path, missing_ok=current is None)
                    if current and doc.version != current.paths[path]:
                        self.limited = True
                        continue
                    if current is None:
                        source += size - (doc.version[2] if doc else 0)
                if (prior is None and doc is None or prior and doc and prior.text == doc.text
                        and (prior.encoding, prior.newline, prior.version[-1]) ==
                        (doc.encoding, doc.newline, doc.version[-1])):
                    continue
                name = path.as_posix()
                preview = _diff(name, prior.text if prior else '', doc.text if doc else '')
                check_private_text(preview['diff'], for_tools=True)
            except ProjectError:
                self.limited = True
                continue
            remaining -= len(preview['diff'].encode())
            if remaining < 0:
                self.limited = True
                break
            self.limited |= preview['limited']
            changes.append(dict(path=name, status='D' if doc is None else 'A' if prior is None else 'M', **preview))
        return {'files': sorted(changes, key=lambda item: item['path']), 'limited': self.limited}

    def finish(self, worker=None, *, discard=False):
        try:
            if self.closed or discard or self.stopped() or not self.scope or _scope(self.project) != self.scope:
                return
            result = self._changes()
            if self.stopped() or _scope(self.project) != self.scope:
                return
            if worker is not None:
                _Store(self.project, self.scope).save(worker, result)
            elif result['files']:
                return _Review(self.scope, bytes(files._encode(result, _LIMIT)))
        except Exception:
            pass  # No diagnostics or source bytes in a reply, worker report or model error.
        finally:
            self.closed = True
            self.before.clear()
            self.inventory = None


class _Store(files.WorkspaceStore):
    """Separate private gate, immutable per-run files, no catalog or chat payloads."""
    def __init__(self, project, scope):
        super().__init__()
        self._path = self._path.with_name('git-runs')
        self.project, self.binding = project, scope
        if not scope.identity[-1] or scope != _scope(project):
            raise ProjectError(_MISSING)

    def _check(self):
        super()._check()
        if self.binding != _scope(self.project):
            raise ProjectError(_MISSING)

    def _name(self, run):
        if not run_id(run):
            raise ProjectError(_MISSING)
        key = self._key({'path': self.binding.root, 'identity': [self.binding.profile, *self.binding.identity, run]})
        return f'v1-{key}.json'

    @staticmethod
    def _record(name, data):
        # Detect damaged or misfiled private records, not an untrusted OS user.
        digest = sha256(files._encode([name, data], _LIMIT)).hexdigest()
        return {'digest': digest, 'review': data}

    def save(self, run, data):
        with self._access() as folder:
            name = self._name(run)
            old = []
            with os.scandir(folder.fd if folder.fd is not None else folder.path) as entries:
                for i, entry in enumerate(entries):
                    if i >= _KEEP * 2:
                        raise ProjectError(_MISSING)
                    if re.fullmatch(r'v1-[0-9a-f]{32}\.json', entry.name):
                        old.append((entry.name, files._revision(folder, entry.name)))
            self._publish(folder, name, self._record(name, data), None, _LIMIT)
            for item, version in sorted(old, key=lambda pair: pair[1][3], reverse=True)[_KEEP - 1:]:
                self._check()
                if files._revision(folder, item) == version:
                    os.unlink(folder.child(item), dir_fd=folder.fd)

    def load(self, run):
        with self._access() as folder:
            name = self._name(run)
            raw, _ = files._read(folder, name, _LIMIT)
            self._check()
        if raw is None:
            raise ProjectError(_MISSING)
        data = files._decode(raw)['review']
        if raw != files._encode(self._record(name, data), _LIMIT):
            raise ProjectError(_MISSING)
        return data


def attach(project, receipt):
    """Admit only a completed, accepted reply, not an error or a late answer."""
    try:
        if receipt and receipt.scope == _scope(project):
            run = token_hex(16)
            pending = _local.setdefault(project, {})
            pending[run] = receipt
            if len(pending) > 16:
                pending.pop(next(iter(pending)))
            return run
    except Exception:
        pass


def remember(project, items):
    """Only Studio's workspace save opts a chat into disk persistence."""
    if project is None or not (pending := _local.get(project)):
        return
    for item in items:
        for message in item['messages']:
            run = message.get('gitRun')
            if run in pending and not pending[run].attempted:
                receipt = pending[run]
                receipt.attempted = True
                try:
                    _Store(project, receipt.scope).save(run, files._decode(receipt.raw))
                    del pending[run]
                except Exception:
                    pass  # Keep a temporary review usable on a read-only profile.


def review(project, run):
    """Resolve the exact historical copy. Never substitute the current checkout."""
    try:
        if not run_id(run):
            raise ProjectError(_MISSING)
        scope = _scope(project)
        pending = _local.get(project, {}).get(run)
        if pending and pending.scope == scope:
            return files._decode(pending.raw)
        data = _Store(project, scope).load(run)
        if (data.keys() != {'files', 'limited'} or type(data['limited']) is not bool
                or not isinstance(data['files'], list) or len(data['files']) > _CHANGES):
            raise ProjectError(_MISSING)
        seen = set()
        for item in data['files']:
            if (item.keys() != {'path', 'status', 'diff', 'limited'} or item['status'] not in ('A', 'M', 'D')
                    or type(item['limited']) is not bool or not isinstance(item['diff'], str)
                    or len(item['diff'].encode()) > 65536 or item['path'] in seen):
                raise ProjectError(_MISSING)
            _path(project, item['path'])
            _plain(item['diff'])
            check_private_text(item['diff'], for_tools=True)
            seen.add(item['path'])
        if scope != _scope(project):
            raise ProjectError(_MISSING)
        return data
    except Exception:
        raise ProjectError(_MISSING) from None
