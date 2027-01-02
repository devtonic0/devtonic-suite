"""Read-only comparison of local HEAD, index and editor-readable project text."""
from collections import deque
from contextlib import contextmanager
from difflib import unified_diff
import hashlib
import os
from pathlib import Path
import re
from secrets import token_hex
import shutil
import stat
import subprocess
import tempfile
from threading import Timer
from time import monotonic

from .project import MAX_BYTES, ProjectError, _Folder, _decode, _link, _relative, _safe, _version, check_private_text
from .review import check_review_path
from .search import MAX_DEPTH, MAX_FILES, MAX_FOLDERS, MAX_TEXT_BYTES


_GIT = Path('.git')
_OID = re.compile(rb'[0-9a-f]{40}')
_OUTPUT = 4 * 1024 * 1024
_MAX_CHANGES = 200
_INVALID = 'Choose a listed Git change or refresh the panel.'
_UNAVAILABLE = 'This repository cannot be inspected safely.'
_TRUST_FILEMODE = os.name == 'posix'
_SYSTEM_TEMP = Path('/tmp') if os.name == 'posix' else None


def _scratch(project):
    # gettempdir() itself probes candidates by writing a file. Validate even
    # the cached override first, and never fall back to the current directory.
    candidates = (tempfile.tempdir, os.getenv('TMPDIR'), os.getenv('TEMP'), os.getenv('TMP'))
    # Embedded runtimes can cache a temp root under an excluded Agent home.
    # Discard those overrides before considering the normal OS fallback. An
    # explicit project-relative or project-internal override still fails closed.
    candidates = [candidate for candidate in candidates if candidate and
                  not project._in_profile(Path(os.fsdecode(candidate)))]
    if not candidates and _SYSTEM_TEMP:
        candidates = [_SYSTEM_TEMP]
    for candidate in candidates:
        path = Path(os.fsdecode(candidate))
        if not path.is_absolute() or path.anchor.startswith(('//', '\\\\')):
            continue
        try:
            path = path.resolve(strict=True)
            if (path.is_dir() and not project._in_profile(path) and not path.is_relative_to(project.root)
                    and not any(parent.samefile(project.root) for parent in (path, *path.parents))):
                return path
        except (OSError, RuntimeError):
            continue
    raise ProjectError(_UNAVAILABLE)


def _blob_id(raw):
    return hashlib.sha1(b'blob %d\0' % len(raw) + raw, usedforsecurity=False).hexdigest().encode()


def _stat(folder, name):
    try:
        return folder.stat(name)
    except FileNotFoundError:
        return None


@contextmanager
def _folder(project, directory):
    # Git for Windows marks .git itself hidden. Allow that one attribute only
    # on the metadata directory, retaining the Project reparse/device checks.
    if os.name != 'nt' or not directory.is_relative_to(_GIT):
        with project._folder(directory) as folder:
            yield folder
        return
    with project._folder(Path()) as root:
        path = root.path
        for part in directory.parts:
            path /= part
            info = path.lstat()
            if (not stat.S_ISDIR(info.st_mode) or _link(info) or info.st_dev != project.identity[0]
                    or info.st_file_attributes & stat.FILE_ATTRIBUTE_SYSTEM or project._in_profile(path)
                    or path != root.path / _GIT and not _safe(info, project.identity[0])):
                raise ProjectError(_UNAVAILABLE)
        yield _Folder(path, None)


def _metadata(project, path, limit, *, with_mtime=False):
    # Only fixed metadata paths and a validated local branch ref. Don't use
    # Project.read for Git internals, or relax the editor's dotfile policy.
    with _folder(project, path.parent) as folder:
        info = _stat(folder, path.name)
        if info is None:
            return None
        if not stat.S_ISREG(info.st_mode) or not _safe(info, project.identity[0]) or info.st_size > limit:
            raise ProjectError(_UNAVAILABLE)
        flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0)
        if os.name == 'posix':
            flags |= os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(folder.child(path.name), flags, dir_fd=folder.fd), 'rb') as stream:
            current = os.fstat(stream.fileno())
            if not os.path.samestat(info, current) or not _safe(current, project.identity[0]):
                raise ProjectError(_UNAVAILABLE)
            raw = stream.read(limit + 1)
            if len(raw) != info.st_size:
                raise ProjectError(_UNAVAILABLE)
            if with_mtime:
                # Bind the timestamp to these bytes. As in Project._read_document,
                # compare path and handle versions separately for Windows ctime.
                if (current.st_size != info.st_size or current.st_mtime_ns != info.st_mtime_ns
                        or _version(os.fstat(stream.fileno())) != _version(current)
                        or _version(folder.stat(path.name)) != _version(info)):
                    raise ProjectError(_UNAVAILABLE)
                return raw, current.st_mtime_ns
            return raw


def _head(project):
    head = (_metadata(project, _GIT / 'HEAD', 1024) or b'').rstrip(b'\n')
    if _OID.fullmatch(head):
        return None, head
    if not head.startswith(b'ref: refs/heads/'):
        raise ProjectError(_UNAVAILABLE)
    ref = head[5:]
    branch = ref[len(b'refs/heads/'):].decode()
    if not branch or _relative(branch).as_posix() != branch or '..' in branch:
        raise ProjectError(_UNAVAILABLE)
    check_private_text(branch)
    path = _GIT / 'refs/heads'
    for part in branch.split('/')[:-1]:
        with _folder(project, path) as folder:
            if not _stat(folder, part):
                break
        path /= part
    else:
        oid = _metadata(project, _GIT / ref.decode(), 128)
        if oid is not None:
            if not _OID.fullmatch(oid.rstrip(b'\n')):
                raise ProjectError(_UNAVAILABLE)
            return branch, oid.rstrip(b'\n')
    for line in (_metadata(project, _GIT / 'packed-refs', _OUTPUT) or b'').splitlines():
        oid, _, name = line.partition(b' ')
        if name == ref:
            if not _OID.fullmatch(oid):
                raise ProjectError(_UNAVAILABLE)
            return branch, oid
    return branch, None


def _objects(project):
    # Git may consult alternates without consulting config. Accept only a
    # bounded plain local object store, never gitfiles, links or shared stores.
    root = _GIT / 'objects'
    pending = [root]
    count = 0
    while pending:
        path = pending.pop()
        with _folder(project, path) as folder:
            with os.scandir(folder.fd if folder.fd is not None else folder.path) as items:
                for item in items:
                    count += 1
                    info = folder.stat(item.name)
                    if (count > 30000 or not _safe(info, project.identity[0])
                            or item.name.casefold() in ('alternates', 'http-alternates')):
                        raise ProjectError(_UNAVAILABLE)
                    if stat.S_ISDIR(info.st_mode):
                        if path != root or not re.fullmatch('info|pack|[0-9a-f]{2}', item.name):
                            raise ProjectError(_UNAVAILABLE)
                        pending.append(path / item.name)
    return str(project.root / root)


class _GitView:
    """Disposable metadata for the Git panel and verified inspection commands."""

    def __init__(self, project, work):
        self.project = project
        self.work = work
        self.branch, self.commit = _head(project)
        # Never copy config/includes, hooks, remotes, replacement refs or filters.
        meta = work / '.git'
        (meta / 'refs').mkdir(parents=True)
        if not _TRUST_FILEMODE:
            # NTFS lacks the POSIX execute bit. Supply only this fixed setting.
            (meta / 'config').write_bytes(b'[core]\n\tfileMode = false\n')
        if self.branch is None:
            head = self.commit
        else:
            ref = b'refs/heads/' + self.branch.encode()
            head = b'ref: ' + ref
            if self.commit:
                # Keep branch names data, never scratch paths.
                (meta / 'packed-refs').write_bytes(self.commit + b' ' + ref + b'\n')
        (meta / 'HEAD').write_bytes(head + b'\n')
        self.index = _metadata(project, _GIT / 'index', _OUTPUT, with_mtime=True)
        if self.index is not None:
            # A newer index would let Git trust racy, same-size worktree entries.
            raw, mtime = self.index
            index = meta / 'index'
            index.write_bytes(raw)
            os.utime(index, ns=(mtime, mtime))
            if index.stat().st_mtime_ns != mtime:
                raise ProjectError(_UNAVAILABLE)
        with _folder(project, _GIT) as folder:
            exclude = _metadata(project, _GIT / 'info/exclude', MAX_BYTES) if _stat(folder, 'info') else None
        if exclude:
            (meta / 'info').mkdir()
            (meta / 'info/exclude').write_bytes(exclude)
        self.env = {'GIT_DIR': str(meta), 'GIT_WORK_TREE': str(work), 'GIT_OBJECT_DIRECTORY': _objects(project),
                    'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_ATTR_NOSYSTEM': '1',
                    'GIT_TERMINAL_PROMPT': '0', 'GIT_NO_LAZY_FETCH': '1', 'GIT_ALLOW_PROTOCOL': '',
                    'GIT_NO_REPLACE_OBJECTS': '1', 'GIT_OPTIONAL_LOCKS': '0',
                    'HOME': str(work), 'XDG_CONFIG_HOME': str(work), 'LC_ALL': 'C'}

    def check(self):
        if (_head(self.project) != (self.branch, self.commit)
                or _metadata(self.project, _GIT / 'index', _OUTPUT, with_mtime=True) != self.index):
            raise ProjectError(_UNAVAILABLE)


class _Reader(_GitView):
    def __init__(self, project, git, work):
        self.deadline = monotonic() + 5
        super().__init__(project, work)
        self.git = git
        if os.name == 'nt':
            self.env['SYSTEMROOT'] = os.environ['SYSTEMROOT']
        self.limited = self.skipped = False
        self.disk_versions = {}

    def run(self, *args, data=b''):
        # Bounded stdin on a separate descriptor avoids pipe deadlocks. Don't
        # buffer arbitrary stdout/stderr or pass diagnostics through the bridge.
        command = [self.git, '--no-pager', '-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=' + os.devnull,
                   *args]
        with tempfile.TemporaryFile(dir=self.work) as source:
            source.write(data)
            source.seek(0)
            remaining = self.deadline - monotonic()
            if remaining <= 0:
                raise ProjectError(_UNAVAILABLE)
            with subprocess.Popen(command, cwd=self.work, env=self.env, stdin=source, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) as p:
                timer = Timer(remaining, p.kill)
                timer.start()
                try:
                    output = p.stdout.read(_OUTPUT + 1)
                    if len(output) > _OUTPUT:
                        p.kill()
                        raise ProjectError(_UNAVAILABLE)
                    if p.wait() not in ((0, 1) if args[0] == 'check-ignore' else (0,)):
                        raise ProjectError(_UNAVAILABLE)
                    return output
                finally:
                    timer.cancel()
                    timer.join()

    def reviewable(self, path):
        # Apply the same exclusions before fetching blobs or walking a folder,
        # even when there is no working copy left for Project.read to check.
        try:
            check_review_path(path)
            return True
        except ProjectError:
            self.skipped = True
            return False

    def entries(self, raw, blocked, skip_worktree=None):
        result = {}
        for row in raw.split(b'\0'):
            if not row:
                continue
            meta, name = row.split(b'\t', 1)
            if skip_worktree is not None:
                tag, meta = meta.split(b' ', 1)
            mode, second, third = meta.split(b' ')
            oid = third if second == b'blob' else second
            try:
                path = name.decode()
                if not path or len(path) > 1024:
                    continue
                relative = self.project.relative(path) if path == '.gitignore' else _relative(path)
                if (relative.as_posix() != path or self.project._in_profile(self.project.root / relative)
                        or not self.reviewable(relative)):
                    continue
                check_private_text(path)
            except (UnicodeError, ProjectError):
                continue
            if (mode not in (b'100644', b'100755') or not _OID.fullmatch(oid)
                    or second != b'blob' and third != b'0'):
                blocked.add(path)
                self.skipped = True
            else:
                result[path] = mode, oid
                if skip_worktree is not None and tag == b'S':
                    skip_worktree.add(path)
        return result

    def working(self, blocked):
        paths = set()
        folders = deque([Path()])
        seen = size = 0
        while folders:
            directory = folders.popleft()
            if seen >= MAX_FOLDERS or len(paths) >= MAX_FILES or monotonic() > self.deadline:
                self.limited = True
                break
            seen += 1
            with self.project._folder(directory) as folder:
                if directory.parts and _stat(folder, '.git'):
                    blocked.add(directory.as_posix())
                    continue
            ignore = _metadata(self.project, directory / '.gitignore', MAX_BYTES)
            if not directory.parts and ignore is not None and self.project._allow_gitignore:
                paths.add(self.project.relative('.gitignore').as_posix())
            if ignore:
                size += len(ignore)
                if size > _OUTPUT:
                    raise ProjectError(_UNAVAILABLE)
                (self.work / directory).mkdir(parents=True, exist_ok=True)
                (self.work / directory / '.gitignore').write_bytes(ignore)
            entries, limited = self.project.listing(directory)
            self.limited |= limited
            for name, is_dir in entries:
                path = directory / name
                if path.as_posix() in blocked or not self.reviewable(path):
                    continue
                if is_dir:
                    if len(path.parts) <= MAX_DEPTH and len(folders) < MAX_FOLDERS:
                        folders.append(path)
                    else:
                        self.limited = True
                elif len(paths) < MAX_FILES:
                    paths.add(path.as_posix())
                else:
                    self.limited = True
        return paths

    def document(self, path):
        # A missing parent is a deletion; an unsafe parent is not. Never
        # synthesize deletions just because a directory listing was capped.
        directory = Path()
        for part in Path(path).parts:
            with self.project._folder(directory) as folder:
                if directory.parts and _stat(folder, '.git'):
                    raise ProjectError(_UNAVAILABLE)
                if _stat(folder, part) is None:
                    return None
            directory /= part
        return self.project.read(path)

    def changes(self, commit):
        blocked = set()
        head = self.entries(self.run('ls-tree', '-rz', commit.decode()), blocked) if commit else {}
        skip_worktree = set()
        index = self.entries(self.run('ls-files', '-t', '--stage', '-z'), blocked, skip_worktree)
        disk = self.working(blocked)
        others = disk - index.keys()
        if others:
            # check-ignore accepts literal filenames on stdin, not pathspec
            # magic. Project excludes colons, absolute paths and aliases.
            data = b''.join(p.encode() + b'\0' for p in others)
            others.difference_update(p.decode() for p in self.run('check-ignore', '--no-index', '-z', '--stdin',
                                                                  data=data).split(b'\0'))
        pending = {}
        crlf = {}
        size = 0
        paths = head.keys() | index.keys() | others
        for number, path in enumerate(sorted(paths, key=lambda p: (head.get(p) == index.get(p), p not in index, p))):
            if (number >= MAX_FILES or size >= MAX_TEXT_BYTES or len(pending) >= _MAX_CHANGES
                    or monotonic() > self.deadline):
                self.limited = True
                break
            if path in blocked or any(parent.as_posix() in blocked for parent in Path(path).parents):
                continue
            before, staged = head.get(path), index.get(path)
            try:
                check_private_text(path)
                doc = self.document(path)
            except ProjectError:
                self.skipped = True
                continue
            unstaged = staged is not None and doc is None and path not in skip_worktree
            if doc:
                raw = doc.text.replace('\n', doc.newline).encode(doc.encoding)
                size += len(raw)
                if staged:
                    # Allow Git's LF → CRLF checkout conversion, never repository
                    # filters. Preserve the encoding, final newline and mode.
                    matches = _blob_id(raw) == staged[1]
                    if not matches and doc.newline == '\r\n' and _blob_id(doc.text.encode(doc.encoding)) == staged[1]:
                        crlf[path] = before, staged, doc
                        matches = True  # Resolve the per-path attributes together below.
                    executable = bool(doc.version[-1] & stat.S_IXUSR)
                    unstaged = not matches or _TRUST_FILEMODE and executable != (staged[0] == b'100755')
            if before != staged or unstaged or doc and path in others:
                pending[path] = before, staged, doc, unstaged
                if unstaged or path in others:
                    self.disk_versions[path] = (_version_key(doc) if doc else None)
        if crlf:
            from .git_repository import normalized_crlf
            normalized = normalized_crlf(self, crlf)
            for path, (before, staged, doc) in crlf.items():
                if path not in normalized:
                    if path not in pending and len(pending) >= _MAX_CHANGES:
                        self.limited = True
                        break
                    pending[path] = before, staged, doc, True
                    self.disk_versions[path] = _version_key(doc)
        blobs = self.blobs({entry[1] for a, b, _, _ in pending.values() for entry in (a, b) if entry})
        for path, (a, b, doc, unstaged) in pending.items():
            if any(entry and entry[1] not in blobs for entry in (a, b)):
                self.skipped = True
                continue
            old = blobs[a[1]] if a else ''
            new = blobs[b[1]] if b else ''
            if a != b:
                yield 'staged', path, 'D' if not b else 'M' if a else 'A', old, new
            if unstaged:
                yield 'unstaged', path, 'M' if doc else 'D', new, doc.text if doc else ''
            if doc and path in others:
                yield 'untracked', path, '?', '', doc.text

    def blobs(self, ids):
        if not ids:
            return {}
        # Check sizes before asking for contents, then validate both complete
        # versions with the editor's decoding/privacy policy before diffing.
        sizes = self.run('cat-file', '--batch-check', data=b''.join(oid + b'\n' for oid in ids))
        selected = []
        total = 0
        for row in sizes.splitlines():
            oid, kind, length = row.split()
            if kind != b'blob' or oid not in ids or int(length) > MAX_BYTES:
                continue
            total += int(length) + 80
            if total > _OUTPUT:
                self.limited = True
                break
            selected.append(oid)
        data = self.run('cat-file', '--batch', data=b''.join(oid + b'\n' for oid in selected))
        result = {}
        pos = 0
        for oid in selected:
            end = data.index(b'\n', pos)
            name, kind, length = data[pos:end].split()
            pos = end + 1 + int(length)
            if name != oid or kind != b'blob' or data[pos:pos + 1] != b'\n':
                raise ProjectError(_UNAVAILABLE)
            try:
                result[oid] = _decode(data[end + 1:pos], for_tools=self.project._for_tools)[0]
            except ProjectError:
                self.skipped = True
            pos += 1
        return result


def _version_key(doc):
    return doc.version, doc.encoding, doc.newline, hashlib.sha256(doc.text.encode()).digest()


def _diff(path, before, after):
    if before.count('\n') > 3000 or after.count('\n') > 3000:
        return {'diff': '', 'limited': True}
    lines = []
    size = 0
    for line in unified_diff(before.splitlines(True), after.splitlines(True), 'a/' + path, 'b/' + path):
        if not line.endswith('\n'):
            line += '\n\\ No newline at end of file\n'
        size += len(line.encode())
        if size > 64 * 1024 or len(lines) >= 600:
            return {'diff': ''.join(lines), 'limited': True}
        lines.append(line)
    return {'diff': ''.join(lines), 'limited': False}


class GitController:
    def __init__(self, project):
        self.project = project.for_git() if project is not None else None
        self._draft_identity = self._draft_scope = None
        self.invalidate()

    def invalidate(self):
        self.snapshot = ''
        self.changes = {}
        self.repository = None

    def handle(self, name, args):
        if self.project is None:
            raise ProjectError('Open a project folder first.')
        if not isinstance(args, dict):
            raise ProjectError(_INVALID)
        if name == 'git.status' and not args:
            self.invalidate()
            try:
                return self._status()
            except (OSError, ValueError, subprocess.SubprocessError):
                return {'state': 'unavailable'}
        if (name == 'git.diff' and args.keys() == {'snapshot', 'path', 'group'}
                and all(isinstance(v, str) for v in args.values()) and self.snapshot == args['snapshot']):
            pair = self.changes.get((args['group'], args['path']))
            if pair:
                return _diff(args['path'], *pair)
        raise ProjectError(_INVALID)

    def _git(self):
        with self.project._folder(Path()) as folder:
            meta = _stat(folder, '.git')
            if meta is None:
                return None, 'no-repo'
            if not stat.S_ISDIR(meta.st_mode) or _link(meta) or meta.st_dev != self.project.identity[0]:
                return None, 'unavailable'
        git = shutil.which('git.exe' if os.name == 'nt' else 'git')
        if (not git or not Path(git).is_absolute() or Path(git).is_relative_to(self.project.root)
                or Path(git).resolve().is_relative_to(self.project.root)):
            return None, 'missing-git'
        return git, None

    def branch_source(self):
        """Pin HEAD and index without reading working files or issuing a panel snapshot."""
        from .git_repository import Repository
        git, _ = self._git()
        if not git:
            raise ProjectError('Open the primary checkout with Git installed to create a branch.')
        with tempfile.TemporaryDirectory(prefix='suite-git-', dir=_scratch(self.project)) as tmp:
            reader = _Reader(self.project, git, Path(tmp))
            repo = Repository(reader, {})
            reader.check()
            return repo

    def _status(self):
        git, problem = self._git()
        if problem:
            if problem == 'no-repo':
                self._draft_identity = self._draft_scope = None
            return {'state': problem}
        with tempfile.TemporaryDirectory(prefix='suite-git-', dir=_scratch(self.project)) as tmp:
            from .git_repository import Repository
            reader = _Reader(self.project, git, Path(tmp))
            files, changes = [], {}
            for group, path, status, before, after in reader.changes(reader.commit):
                files.append({'group': group, 'path': path, 'status': status})
                changes[group, path] = before, after
            try:
                repo = Repository(reader, changes)
                info = repo.info
            except (OSError, ValueError, subprocess.SubprocessError):
                # An unsupported remote or history must not hide a valid local diff.
                repo = None
                info = {'unavailableReason': 'Repository actions unavailable. Check Git metadata and refresh.'}
        reader.check()
        branch = reader.branch or 'Detached · ' + reader.commit[:8].decode()
        # Snapshot IDs rotate on every read. Drafts can outlive a failed read,
        # but must never reattach by a shared branch name or remote label.
        # Keep the actual directory identity and origin digest native only.
        identity = repo.draft_identity if repo else None
        if identity is None or identity != self._draft_identity:
            self._draft_identity, self._draft_scope = identity, token_hex(16)
        self.snapshot, self.changes = token_hex(16), changes
        self.repository = repo
        return {**info, 'state': 'ready', 'branch': branch, 'initial': reader.commit is None, 'files': files,
                'limited': reader.limited, 'skipped': reader.skipped, 'snapshot': self.snapshot,
                'draftScope': self._draft_scope}
