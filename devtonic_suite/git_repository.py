"""Bounded Git metadata and explicitly approved, local-only transactions.

Use the panel's disposable Git directory even for writes. Git never discovers
project config, hooks, filters or other repositories. Publish only a checked
index or ref through Git's regular lockfile protocol.
"""
from contextlib import ExitStack, contextmanager, nullcontext, suppress
from dataclasses import dataclass, replace
from functools import partial
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import unicodedata
from time import monotonic

from .project import (MAX_BYTES, ProjectError, _identity, _link, _local_stop, _relative, _safe, _version, _write_guard,
                      check_private_text)
from .review import check_review_path
from . import studio_git as panel


_CHANGED = 'Git state changed or is unavailable. Refresh the Git panel.'
_INVALID = 'Choose a listed change or a valid local branch.'
_PARTIAL = 'Review all staged changes in Git before committing. Some changes are hidden or incomplete.'
_DIRTY = 'This Git action requires a clean working tree and index. Create from HEAD keeps local changes.'
_IDENTITY = 'Configure your Git user.name and user.email before committing.'
_FAILED = 'Could not verify the Git operation. Refresh and check the repository before retrying.'
_RECOVERY = 'Git could not restore every change. Check the working tree and index before retrying.'
_LARGE = 'Use a separate Git client to switch branches with large changes.'
_NESTED = 'This change would affect a nested Git worktree. Use a separate Git client.'
_ATTRIBUTES = 'These Git attributes need a separate Git client. No changes were staged.'
_META = Path('.git')
_ZERO = '0' * 40
_ERRORS = (ValueError, OSError, RuntimeError, subprocess.SubprocessError)


def _require(condition, message=_CHANGED):
    if not condition:
        raise ProjectError(message)


def valid_branch(value):
    """The same portable, non-private subset for actions, refs and display."""
    if (not isinstance(value, str) or not re.fullmatch(r'[\w][\w./+-]{0,199}', value)
            or value.upper() == 'HEAD' or value.startswith('refs/') or '..' in value or value.count('/') > 29
            or any(not part or part.endswith(('.', '.lock')) for part in value.split('/'))):
        return False
    try:
        check_review_path(_relative(value))
        check_private_text(value, for_tools=True)
        return True
    except ProjectError:
        return False


def _public_path(name, project=None):
    path = project.relative(name) if project and name == '.gitignore' else _relative(name)
    _require(len(name) <= 1024 and path.as_posix() == name, _INVALID)
    check_review_path(path)
    check_private_text(name, for_tools=True)
    return path


def _origin(url):
    if not url or len(url) > 2048 or not url.isprintable() or url != url.strip():
        return '', '', ''
    if ((Path(url).is_absolute() or url.startswith(('./', '../'))) and not url.startswith(('//', '\\\\'))):
        return url, 'Local repository', ''
    match = re.fullmatch(r'(?:(https://|ssh://(?:git@)?)([A-Za-z0-9.-]+)(?::([0-9]{1,5}))?/|'
                         r'git@([A-Za-z0-9.-]+):)([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*)/?', url)
    if not match:
        return '', '', ''
    protocol, host, port, scp, path = match.groups()
    host = (host or scp).lower()
    if (not all(re.fullmatch('[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', part) for part in host.split('.'))
            or port and not 0 < int(port) <= 65535 or any(p in ('.', '..') for p in path.split('/'))):
        return '', '', ''
    try:
        check_private_text(host + '/' + path, for_tools=True)
    except ProjectError:
        return '', '', ''
    repo = path.removesuffix('.git')
    if (host == 'github.com' and port in (None, '443' if protocol == 'https://' else '22')
            and re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?/[A-Za-z0-9_.-]{1,100}', repo)
            and repo.split('/')[1] not in ('.', '..')):
        return url, host + '/' + repo, repo
    return url, host, ''


def _config(reader, raw, *, origin=None):
    # Parse bounded bytes, never a path supplied by the repository. In
    # particular, --file - does not turn include.path into a host file read.
    values = {}
    if raw:
        data = reader.run('config', '--no-includes', '--file', '-', '--null', '--list', data=raw)
        for item in data.rstrip(b'\0').split(b'\0'):
            key, _, value = item.partition(b'\n')
            key = key.decode()
            if origin is not None and key in ('remote.origin.url', 'remote.origin.pushurl'):
                # Bind all destinations, including duplicates and redacted URLs,
                # without retaining their text in draft state.
                origin.update(item + b'\0')
            values[key] = '' if key == 'remote.origin.url' and key in values else value.decode()
    return values


def _attribute_files(project, paths):
    # Only copy bounded, regular rule files from the approved paths' ancestors.
    # Git falls back to the private index when a .gitattributes file is absent.
    names = {parent / '.gitattributes' for path in paths for parent in Path(path).parents}
    with panel._folder(project, _META) as meta:
        if panel._stat(meta, 'info'):
            names.add(_META / 'info/attributes')
    result = {}
    size = 0
    for name in names:
        raw = panel._metadata(project, name, MAX_BYTES)
        if raw is not None:
            size += len(raw)
            _require(size <= panel._OUTPUT, _ATTRIBUTES)
            result[name] = raw
    return result


def _copy_attributes(reader, files):
    for name, raw in files.items():
        path = reader.work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)


def _rules(reader, paths):
    if not paths:
        return {}
    keys = ('text', 'eol', 'crlf', 'filter', 'working-tree-encoding', 'ident')
    names = b''.join(path.encode() + b'\0' for path in paths)
    raw = reader.run('check-attr', '-z', '--stdin', *keys, data=names)
    fields = iter(raw.split(b'\0'))
    result = {}
    for path in paths:
        values = {}
        for key in keys:
            _require(next(fields, None) == path.encode() and next(fields, None) == key.encode(), _ATTRIBUTES)
            values[key] = next(fields, b'').decode()
        result[path] = values
    _require(list(fields) == [b''], _ATTRIBUTES)
    return result


def _check_conversions(reader, paths):
    rules = _rules(reader, paths)
    for values in rules.values():
        _require(all(values[key] in ('unset', 'unspecified') for key in ('filter', 'working-tree-encoding', 'ident')),
                 _ATTRIBUTES)
    return rules


def _text_rule(values):
    text = values['text']
    if text == 'unspecified':
        text = values['crlf']
    if text == 'unspecified' and values['eol'] in ('lf', 'crlf'):
        return 'set'
    return text


def normalized_crlf(reader, paths):
    """Resolve CRLF-only status differences in one batch, without running filters."""
    _copy_attributes(reader, _attribute_files(reader.project, paths))
    config = _config(reader, panel._metadata(reader.project, _META / 'config', MAX_BYTES))
    auto = config.get('core.autocrlf', '').lower() in ('true', 'input', 'yes', 'on', '1')
    return {path for path, values in _rules(reader, paths).items()
            if _text_rule(values) in ('set', 'auto', 'input') or auto and _text_rule(values) == 'unspecified'}


def _oid(raw):
    raw = raw.removesuffix(b'\n')
    _require(panel._OID.fullmatch(raw) and raw != _ZERO.encode())
    return raw.decode()


def _refs(project, packed):
    # Keep names as data; never pass them through revision or pathspec parsing.
    refs = {}
    for line in packed.splitlines():
        oid, _, key = line.partition(b' ')
        if key.startswith((b'refs/heads/', b'refs/remotes/')):
            refs[key.decode()] = _oid(oid)
    pending = [Path('refs')]
    count = 0
    while pending:
        path = pending.pop()
        with panel._folder(project, _META / path) as folder:
            with os.scandir(folder.fd if folder.fd is not None else folder.path) as entries:
                for entry in entries:
                    count += 1
                    _require(count <= 4096 and len(path.parts) <= 32)
                    if entry.name.endswith('.lock') or path == Path('refs') and entry.name not in ('heads', 'remotes'):
                        continue
                    info = folder.stat(entry.name)
                    _require(_safe(info, project.identity[0]))
                    ref = path / entry.name
                    if stat.S_ISDIR(info.st_mode):
                        pending.append(ref)
                        continue
                    raw = panel._metadata(project, _META / ref, 1024) or b''
                    if ref.parts[1] == 'remotes' and raw.startswith(b'ref: refs/remotes/'):
                        refs[ref.as_posix()] = raw[5:].rstrip(b'\n').decode()
                    else:
                        refs[ref.as_posix()] = _oid(raw)
    return refs


def _overlaps(left, right):
    # Also protect parent/child conflicts in packed refs and unborn branches.
    a, b = (unicodedata.normalize('NFC', value).casefold() + '/' for value in (left, right))
    return a.startswith(b) or b.startswith(a)


def _worktrees(project, expected_directory):
    """Snapshot sibling reservations in the primary .git, never follow gitdir paths."""
    with panel._folder(project, _META) as meta:
        _require(_identity(meta.stat('.')) == expected_directory)
        if panel._stat(meta, 'worktrees') is None:
            return {}
    registry = _META / 'worktrees'
    heads = {}
    with panel._folder(project, registry) as folder:
        with os.scandir(folder.fd if folder.fd is not None else folder.path) as entries:
            for entry in entries:
                _require(len(heads) < 256)
                directory = registry / entry.name
                with panel._folder(project, directory) as linked:
                    # A rebase or bisect can hide an occupied branch behind a
                    # detached HEAD. Do not guess while ownership is uncertain.
                    for marker in ('HEAD.lock', 'rebase-apply', 'rebase-merge', 'BISECT_START', 'sequencer'):
                        _require(panel._stat(linked, marker) is None)
                    _require(panel._metadata(project, directory / 'commondir', 32) in (b'../..\n', b'../..\r\n'))
                    raw = panel._metadata(project, directory / 'HEAD', 1024) or b''
                    raw = raw.removesuffix(b'\n').removesuffix(b'\r')
                    if raw.startswith(b'ref: refs/heads/'):
                        ref = raw[5:].decode()
                        _require(ref.removeprefix('refs/heads/') and ref.isprintable() and ' ' not in ref)
                    else:
                        ref = _oid(raw)
                    heads[entry.name, _identity(linked.stat('.'))] = ref
    return heads


@dataclass(frozen=True)
class _State:
    directory: tuple
    executable: tuple
    head: tuple
    index: tuple | None
    refs: dict
    packed: bytes
    config: bytes
    exclude: bytes
    worktrees: dict

    def require_available(self, branch, *, live_project=None):
        reservations = self.worktrees if live_project is None else _worktrees(live_project, self.directory)
        for ref in reservations.values():
            _require(not _overlaps('refs/heads/' + branch, ref), 'That branch is reserved by another worktree.')


def _binary(project, git):
    _require(git and Path(git).is_absolute() and not Path(git).is_relative_to(project.root)
             and not Path(git).resolve().is_relative_to(project.root))
    return _version(os.stat(git))


def _state(project, git):
    with panel._folder(project, _META) as folder:
        directory = _identity(folder.stat('.'))
        # Only the primary checkout owns the local metadata and object store.
        for name in ('commondir', 'rebase-apply', 'rebase-merge', 'MERGE_HEAD', 'REVERT_HEAD',
                     'CHERRY_PICK_HEAD', 'sequencer', 'BISECT_START', 'config.worktree', 'reftable'):
            _require(panel._stat(folder, name) is None)
        exclude = panel._metadata(project, _META / 'info/exclude', MAX_BYTES) if panel._stat(folder, 'info') else None
    packed = panel._metadata(project, _META / 'packed-refs', panel._OUTPUT) or b''
    config = panel._metadata(project, _META / 'config', MAX_BYTES) or b''
    # Switching to an existing branch needs no ref lock. Read sibling HEADs
    # last, so switches during the index read or ref walk invalidate verification.
    state = _State(directory, _binary(project, git), panel._head(project),
                   panel._metadata(project, _META / 'index', panel._OUTPUT, with_mtime=True),
                   _refs(project, packed), hashlib.sha256(packed).digest(), hashlib.sha256(config).digest(),
                   hashlib.sha256(exclude or b'').digest(), _worktrees(project, directory))
    if state.head[0]:
        state.require_available(state.head[0])
    return state, config


def _entries(reader, tree=None):
    # Compare *unfiltered* names and modes. A private deletion, a conflict or
    # an entry skipped by the editor must not disappear from the commit gate.
    raw = reader.run('ls-tree', '-rz', tree) if tree else reader.run('ls-files', '-v', '--stage', '-z')
    entries = {}
    for row in raw.split(b'\0'):
        if not row:
            continue
        header, path = row.split(b'\t', 1)
        if tree:
            mode, _, oid = header.split()
        else:
            tag, mode, oid, stage = header.split()
            _require(tag == b'H' and stage == b'0')
        _require(path not in entries)
        entries[path] = mode, _oid(oid)
    return entries


def _delta(a, b):
    return {key for key in a.keys() | b.keys() if a.get(key) != b.get(key)}


def _log(reader, revision, count):
    raw = reader.run('log', '-z', '--no-show-signature', '--format=%H%x00%s', f'-{count}', revision, '--')
    rows = raw.split(b'\0')[:-1]
    result = []
    for oid, text in zip(rows[::2], rows[1::2], strict=True):
        try:
            subject = text.decode()
            _require(len(text) <= 1024 and subject.isprintable() and '@' not in subject)
            check_private_text(subject, for_tools=True)
            check_review_path(Path(subject))
            for word in re.findall(r'[\w./\\-]+', subject):
                if word.rstrip('.') and any(c in word for c in './\\'):
                    _public_path(word.rstrip('.'))
        except ValueError:
            subject = '[Private subject]'
        result.append({'oid': _oid(oid), 'subject': subject[:240]})
    return result


class Repository:
    def __init__(self, reader, changes):
        self.project, self.git = reader.project, os.fsdecode(reader.git)
        self.branch, self.head = reader.branch or '', (reader.commit or b'').decode()
        self.origin = ''
        self.info = {'head': self.head, 'branches': [], 'detached': not self.branch, 'remote': '', 'github': '',
                     'upstream': '', 'ahead': None, 'behind': None, 'log': [], 'stagedSafe': False, 'base': 'main'}
        self._state = None
        self.draft_identity = None
        self._visible = frozenset(changes)
        self._targets = {}
        try:
            state, raw = _state(self.project, self.git)
            _require(state.head == (reader.branch, reader.commit) and state.index == reader.index)
            origin = hashlib.sha256()
            config = _config(reader, raw, origin=origin)
            _require('core.worktree' not in config and config.get('core.bare', 'false').lower() in ('false', 'no', '0')
                     and not any(key.startswith('extensions.') for key in config))
            self._conversion = {key: config['core.' + key].lower() for key in ('autocrlf', 'safecrlf', 'eol')
                                if 'core.' + key in config}
            self._custom_attributes = 'core.attributesfile' in config
            self.origin, self.info['remote'], self.info['github'] = _origin(config.get('remote.origin.url'))
            branches = [ref[11:] for ref in state.refs if ref.startswith('refs/heads/') and valid_branch(ref[11:])]
            self.info['branches'] = sorted(branches)[:500]
            default = state.refs.get('refs/remotes/origin/HEAD', '').removeprefix('refs/remotes/origin/')
            if valid_branch(default) and 'refs/remotes/origin/' + default in state.refs:
                self.info['base'] = default
            elif 'main' not in branches and 'master' in branches:
                self.info['base'] = 'master'
            index = _entries(reader)
            before = _entries(reader, self.head) if self.head else {}
            staged = {p.encode() for group, p in changes if group == 'staged'}
            # The working-tree list can be capped. Require complete staged diffs
            # for exactly the unfiltered HEAD-to-index delta, including deletions.
            self._can_commit = bool(staged and self.branch and staged == _delta(before, index)
                                    and all(not panel._diff(p, *pair)['limited'] for (g, p), pair in changes.items()
                                            if g == 'staged'))
            self._targets = {p: reader.disk_versions[p] for group, p in changes if group != 'staged'}
            self._attribute_paths = [path for path, version in self._targets.items() if version is not None]
            self._attributes = _attribute_files(self.project, self._attribute_paths)
            self._state = state
            self.draft_identity = (state.directory, origin.digest(), self.branch or self.head)
            self.info['stagedSafe'] = self._can_commit
            if self.head:
                self.info['log'] = _log(reader, self.head, 8)
                remote = config.get(f'branch.{self.branch}.remote', '')
                merge = config.get(f'branch.{self.branch}.merge', '')
                name = merge.removeprefix('refs/heads/')
                if (self.branch and (remote == '.' or valid_branch(remote)) and merge != name and valid_branch(name)):
                    ref = merge if remote == '.' else f'refs/remotes/{remote}/{name}'
                    oid = state.refs.get(ref, '')
                    if panel._OID.fullmatch(oid.encode()):
                        counts = reader.run('rev-list', '--left-right', '--count', self.head + '...' + oid, '--')
                        self.info['ahead'], self.info['behind'] = map(int, counts.split())
                        self.info['upstream'] = name if remote == '.' else remote + '/' + name
        except _ERRORS:
            # Unusable optional metadata must not hide a perfectly good diff.
            if self._state is None:
                self.info['unavailableReason'] = ('Open the primary checkout and check for Git operations in progress '
                                                  'or conflicting worktrees.')

    def check(self):
        try:
            _require(self._state is not None)
            panel._objects(self.project)
            _require(_state(self.project, self.git)[0] == self._state)
        except _ERRORS:
            raise ProjectError(_CHANGED) from None


@contextmanager
def _view(repo):
    repo.check()
    try:
        with tempfile.TemporaryDirectory(prefix='suite-local-', dir=panel._scratch(repo.project)) as work:
            reader = panel._Reader(repo.project, repo.git, Path(work))
            _require((reader.branch, reader.commit) == repo._state.head and reader.index == repo._state.index)
            if repo._conversion:
                # Only built-in line-ending settings, never a repository filter.
                with (reader.work / '.git/config').open('ab') as config:
                    config.write(b'[core]\n')
                    for key, value in repo._conversion.items():
                        _require(value in ('true', 'false', 'input', 'yes', 'no', 'on', 'off', '0', '1',
                                           'warn', 'lf', 'crlf', 'native'), _ATTRIBUTES)
                        config.write(f'\t{key} = {value}\n'.encode())
            _copy_attributes(reader, repo._attributes)
            yield reader
    except ProjectError:
        raise
    except _ERRORS:
        raise ProjectError(_FAILED) from None


def summary(repo, base):
    """No patch, file contents, private pathnames, author details or raw diagnostics."""
    _require(valid_branch(base) and repo.head, _INVALID)
    with _view(repo) as reader:
        refs = repo._state.refs
        oid = refs.get('refs/heads/' + base) or refs.get('refs/remotes/origin/' + base, '')
        _require(panel._OID.fullmatch(oid.encode()), 'Choose a base branch available locally.')
        commits = _log(reader, oid + '..' + repo.head, 24)
        _require(commits, 'There are no branch commits to summarize.')
        lines = ['Branch commits:'] + [c['oid'][:10] + ' ' + c['subject'] for c in commits]
        lines.append('File statistics (+added -removed):')
        stats = reader.run('diff', '--no-ext-diff', '--no-textconv', '--no-renames', '--numstat', '-z',
                           oid + '...' + repo.head, '--')
        for row in stats.split(b'\0'):
            if not row:
                continue
            added, removed, name = row.split(b'\t', 2)
            try:
                path = _public_path(name.decode())
                if repo.project._in_profile(repo.project.root / path):
                    continue
            except ValueError:
                continue
            lines.append(f'+{added.decode()} -{removed.decode()} {path.as_posix()}')
            if len(lines) >= 150:
                break
        repo.check()
        return '\n'.join(lines).encode()[:12000].decode(errors='ignore')


def _write(root, git, env, *args, data=b''):
    """Only fixed-output plumbing: no renderer paths or messages in argv."""
    from .project_command import _posix_cwd

    argv = [git, '--no-pager', '-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=' + os.devnull,
            '-c', 'submodule.recurse=false', '-c', 'gc.auto=0', *args]
    with (nullcontext(root.path) if root.fd is None else _posix_cwd(root.fd)) as cwd:
        result = subprocess.run(argv, env=dict(env, GIT_WORK_TREE='.', GIT_OBJECT_DIRECTORY='.git/objects'),
                                cwd=cwd, input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=12, shell=False, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    _require(result.returncode == 0, _FAILED)
    return result.stdout


def initialize(project, confirm, check, *, stopped=None):
    try:
        git = shutil.which('git.exe' if os.name == 'nt' else 'git')
        executable = _binary(project, git)
        with project._folder(Path()) as root:
            _require(panel._stat(root, '.git') is None and not project._in_profile(root.path / _META))
        if confirm('Initialize a local Git repository?\n\nFolder: ' + str(project.root) +
                   '\nCreate .git on branch main. No files will be staged or committed.') is not True:
            return False
        with tempfile.TemporaryDirectory(prefix='suite-init-', dir=panel._scratch(project)) as work:
            env = {'GIT_DIR': '.git', 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull,
                   'GIT_ATTR_NOSYSTEM': '1', 'GIT_TERMINAL_PROMPT': '0', 'GIT_ALLOW_PROTOCOL': '',
                   'GIT_NO_LAZY_FETCH': '1', 'HOME': work, 'XDG_CONFIG_HOME': work, 'LC_ALL': 'C'}
            if os.name == 'nt':
                env['SYSTEMROOT'] = os.environ['SYSTEMROOT']
            check()
            with project._folder(Path()) as root, _write_guard(root):
                _require(_binary(project, git) == executable and panel._stat(root, '.git') is None)
                # mkdir is exclusive: never reinitialize a concurrent arrival.
                _local_stop(stopped)
                os.mkdir(root.child('.git'), dir_fd=root.fd)
                created = root.stat('.git')
                _write(root, git, env, 'init', '-q', '--template=', '--initial-branch=main')
                _require(os.path.samestat(created, root.stat('.git')) and panel._head(project) == ('main', None)
                         and panel._metadata(project, _META / 'index', panel._OUTPUT) is None, _FAILED)
                panel._objects(project)
        return {'message': 'Initialized a local repository on main.'}
    except ProjectError:
        raise
    except _ERRORS:
        raise ProjectError(_FAILED) from None


@contextmanager
def _lock(project, path):
    """Cooperate with Git and never remove another writer's lockfile."""
    name = path.name + '.lock'
    with panel._folder(project, path.parent) as folder:
        fd = os.open(folder.child(name), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0),
                     0o600, dir_fd=folder.fd)
        with os.fdopen(fd, 'wb') as stream:
            created = os.fstat(fd)
            consumed = False

            def publish(data, *, undo=None, check_undo=None, mtime=None, append=False, stopped=None,
                        before_replace=None):
                nonlocal consumed
                old = panel._metadata(project, path, panel._OUTPUT, with_mtime=True)
                if append:
                    previous = old[0] if old else b''
                    _require(not previous or previous.endswith(b'\n'))
                    data = previous + data
                    _require(len(data) <= panel._OUTPUT)
                stream.write(data)
                stream.flush()
                os.fsync(fd)
                stream.close()
                if mtime is not None:
                    os.utime(folder.child(name), ns=(mtime, mtime), dir_fd=folder.fd)
                with panel._folder(project, path.parent) as current:
                    _require(os.path.samestat(current.stat('.'), folder.stat('.'))
                             and os.path.samestat(created, current.stat(name))
                             and panel._metadata(project, path.with_name(name), len(data)) == data)
                _require(panel._metadata(project, path, panel._OUTPUT, with_mtime=True) == old)
                _local_stop(stopped)
                if before_replace:
                    before_replace()
                os.replace(folder.child(name), folder.child(path.name), src_dir_fd=folder.fd, dst_dir_fd=folder.fd)
                consumed = True  # Any subsequent lock belongs to another writer, even on inode reuse.
                if undo is not None:
                    undo.callback(_restore_metadata, project, path, created, data, old, check_undo)
                _require(panel._metadata(project, path, len(data)) == data, _FAILED)

            try:
                yield publish
            finally:
                stream.close()
                with suppress(FileNotFoundError):
                    if not consumed and os.path.samestat(created, folder.stat(name)):
                        os.unlink(folder.child(name), dir_fd=folder.fd)


def _restore_metadata(project, path, created, data, old, check_undo):
    # Publication consumed our lock. Take it again and only undo our own bytes.
    with _lock(project, path) as restore, panel._folder(project, path.parent) as folder:
        # Check the repository first, but defer the last reservation read
        # until after the ownership checks and any lockfile write/fsync.
        before_write = check_undo(path) if check_undo else None
        _require(os.path.samestat(created, folder.stat(path.name))
                 and panel._metadata(project, path, len(data)) == data, _RECOVERY)
        if old is None:
            if before_write:
                before_write()
            os.unlink(folder.child(path.name), dir_fd=folder.fd)
        else:
            restore(old[0], mtime=old[1], before_replace=before_write)


def _metadata_lock(stack, project, path):
    parent = _META
    for part in path.parts[1:-1]:
        with panel._folder(project, parent) as folder:
            if panel._stat(folder, part) is None:
                os.mkdir(folder.child(part), dir_fd=folder.fd)
        parent /= part
    return stack.enter_context(_lock(project, path))


def _author(reader):
    # Consult only the standard identity keys, only when the user requests a
    # commit. Never load an ambient config into a repository operation.
    project = reader.project
    local = _config(reader, panel._metadata(project, _META / 'config', MAX_BYTES))
    config = {}
    if not all(k in local for k in ('user.name', 'user.email')):
        home = Path.home()
        xdg = Path(os.getenv('XDG_CONFIG_HOME') or home / '.config')
        for path in (xdg / 'git/config', home / '.gitconfig'):
            if not path.is_absolute() or path.is_relative_to(project.root) or project._in_profile(path):
                continue
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            _require(not _link(info) and stat.S_ISREG(info.st_mode) and info.st_size <= MAX_BYTES
                     and not path.resolve().is_relative_to(project.root), _IDENTITY)
            with path.open('rb') as stream:
                _require(os.path.samestat(info, os.fstat(stream.fileno())), _IDENTITY)
                config.update(_config(reader, stream.read(MAX_BYTES + 1)))
    config.update(local)
    name, email = config.get('user.name', ''), config.get('user.email', '')
    for value in (name, email):
        _require(0 < len(value) <= 256 and value == value.strip() and value.isprintable()
                 and '<' not in value and '>' not in value, _IDENTITY)
        check_private_text(value, for_tools=True)
    _require('@' in email and ' ' not in email, _IDENTITY)
    return name, email


def _approved_document(repo, reader, path):
    doc = reader.document(path)
    _require((panel._version_key(doc) if doc else None) == repo._targets[path])
    return doc


def _check_ignored(repo, reader, paths):
    names = b''.join(path.encode() + b'\0' for path in paths if ('untracked', path) in repo._visible)
    if names:
        # update-index doesn't check ignore rules. Check the live rules again
        # even if the approved file itself didn't change during confirmation.
        reader.env['GIT_WORK_TREE'] = str(repo.project.root)
        try:
            _require(not reader.run('check-ignore', '--no-index', '-z', '--stdin', data=names))
        finally:
            reader.env['GIT_WORK_TREE'] = str(reader.work)


def _stage(repo, reader, root, paths, stage):
    # Prepare all entries in the private index. Never publish only a prefix
    # of a multi-file operation when a later path changes or cannot be read.
    index = _entries(reader)
    baseline = _entries(reader, repo.head) if not stage and repo.head else {}
    rows = []
    if stage:
        _check_ignored(repo, reader, paths)
        _require(not repo._custom_attributes, _ATTRIBUTES)
        _require(repo._attributes == _attribute_files(repo.project, repo._attribute_paths))
        rules = _check_conversions(reader, [p for p in paths if repo._targets[p] is not None])
    for path in paths:
        key = path.encode()
        doc = _approved_document(repo, reader, path) if stage else None
        entry = baseline.get(key)
        if doc:
            raw = doc.text.replace('\n', doc.newline).encode(doc.encoding)
            # Resolve the path in the isolated view. Store only verified bytes,
            # never an uncontrolled filter's output or a second live file read.
            clean = _oid(reader.run('hash-object', '--path=' + path, '--stdin', data=raw))
            if clean.encode() != panel._blob_id(raw):
                lf = doc.text.encode(doc.encoding)
                _require(doc.newline == '\r\n' and clean.encode() == panel._blob_id(lf), _ATTRIBUTES)
                # hash-object reads the conversion rules, not the old blob.
                # In auto mode Git add preserves an existing CRLF index entry.
                if (_text_rule(rules[path]) not in ('unspecified', 'auto') or key not in index
                        or b'\r\n' not in reader.run('cat-file', 'blob', index[key][1])):
                    raw = lf
            oid = _oid(_write(root, reader.git, reader.env, 'hash-object', '-w', '--no-filters', '--stdin', data=raw))
            _require(oid.encode() == panel._blob_id(raw) and reader.run('cat-file', 'blob', oid) == raw, _FAILED)
            mode = index.get(key, (b'100644',))[0]
            if panel._TRUST_FILEMODE:
                mode = b'100755' if doc.version[-1] & stat.S_IXUSR else b'100644'
            entry = mode, oid
        if entry:
            index[key] = entry
        else:
            _require(index.pop(key, None) is not None)
        mode, oid = entry or (b'0', _ZERO)
        rows.append(mode + b' ' + oid.encode() + b'\t' + key + b'\0')
    reader.run('update-index', '-z', '--index-info', data=b''.join(rows))
    _require(_entries(reader) == index, _FAILED)


def _commit(repo, reader, root, message, author):
    name, email = author
    env = dict(reader.env, GIT_AUTHOR_NAME=name, GIT_AUTHOR_EMAIL=email,
               GIT_COMMITTER_NAME=name, GIT_COMMITTER_EMAIL=email)
    tree = _oid(_write(root, reader.git, env, 'write-tree'))
    # Do not trust an index cache-tree extension to describe what was shown.
    _require(_entries(reader, tree) == _entries(reader), _PARTIAL)
    parent = ['-p', repo.head] if repo.head else []
    body = message.encode() + b'\n'
    oid = _oid(_write(root, reader.git, env, 'commit-tree', tree, *parent, '-F', '-', data=body))
    header, _, actual = reader.run('cat-file', 'commit', oid).partition(b'\n\n')
    parents = [line[7:] for line in header.splitlines() if line.startswith(b'parent ')]
    _require(header.startswith(b'tree ' + tree.encode() + b'\n') and actual == body
             and parents == ([repo.head.encode()] if repo.head else []), _FAILED)
    return oid


def _clean(reader):
    # Status includes changes hidden by the editor and untracked files, but
    # still uses the isolated config/index, without a recursive submodule walk.
    reader.env['GIT_WORK_TREE'] = str(reader.project.root)
    _require(not reader.run('status', '--porcelain', '-z', '--untracked-files=all', '--ignore-submodules=all'), _DIRTY)


def _checkout_names(reader, source, target):
    # Use the complete, bounded plumbing output, not the panel's filtered list.
    # Disabling rename detection gives us both the deleted and the added path.
    names = reader.run('diff-tree', '-r', '-z', '--name-only', '--no-commit-id', '--no-renames',
                       '--no-ext-diff', '--no-textconv', '--ignore-submodules=none', source, target, '--').split(b'\0')
    _require(names.pop() == b'' and len(names) <= panel.MAX_FILES, _FAILED)
    return (name.decode() for name in names)


def _checkout_parents(project, path, *, mkdir_undo=None):
    """Return the parent identity or None for missing ancestors; never cross a nested checkout."""
    _require(not project._in_profile(project.root / path))
    parent = Path()
    for part in path.parts:
        with project._folder(parent) as folder:
            if parent.parts:
                _require(panel._stat(folder, '.git') is None, _NESTED)
            if parent == path.parent:
                # A new blob may replace a directory, including the root of a
                # nested worktree. That root is not one of the path's parents.
                info = panel._stat(folder, part)
                if info and stat.S_ISDIR(info.st_mode):
                    with project._folder(path) as target:
                        _require(panel._stat(target, '.git') is None, _NESTED)
                return _identity(folder.stat('.'))
            if panel._stat(folder, part) is None:
                if mkdir_undo is None:
                    return  # A missing ancestor, not an inaccessible or linked one.
                os.mkdir(folder.child(part), dir_fd=folder.fd)
                mkdir_undo.callback(_remove_empty, project, parent / part, folder.stat(part))
        parent /= part


def _checkout_file(project, path, before, after, undo=None):
    """Swap one checked regular file. Rollback must not destroy a later edit."""
    parent = _checkout_parents(project, path, mkdir_undo=undo if after is not None else None)
    with project._folder(path.parent) as folder, _write_guard(folder), ExitStack() as stage:
        _require(parent == _identity(folder.stat('.')))
        if after is not None:
            raw, mode = after
            tmp, written = stage.enter_context(folder.stage(raw, mode))
            folder.check_stage(tmp, written, raw, reviewed=False, stopped=None)
            written = folder.stat(tmp)
            _require(_checkout_parents(project, path) == parent)
        current = panel._stat(folder, path.name)
        if before is None:
            _require(current is None, _DIRTY)
        else:
            original, info = before
            # A rename/link can change ctime. Verify the inode, mode, mtime
            # and actual contents, including on coarse timestamp filesystems.
            _require(current and os.path.samestat(current, info) and current.st_mode == info.st_mode
                     and current.st_mtime_ns == info.st_mtime_ns
                     and panel._metadata(project, path, panel._OUTPUT) == original,
                     _DIRTY if undo is not None else _RECOVERY)
            _require(_checkout_parents(project, path) == parent)
        name = folder.child(path.name)
        if after is None:
            os.unlink(name, dir_fd=folder.fd)
        elif before is None:
            os.link(folder.child(tmp), name, src_dir_fd=folder.fd, dst_dir_fd=folder.fd, follow_symlinks=False)
        else:
            os.replace(folder.child(tmp), name, src_dir_fd=folder.fd, dst_dir_fd=folder.fd)
        if undo is not None:
            undo.callback(_checkout_file, project, path, (raw, written) if after is not None else None, before)


def _remove_empty(project, path, created):
    with project._folder(path.parent) as folder, suppress(OSError):
        _require(_checkout_parents(project, path) == _identity(folder.stat('.')))
        if os.path.samestat(folder.stat(path.name), created):
            os.rmdir(folder.child(path.name), dir_fd=folder.fd)


def _checkout_ref(repo, reader, branch, target):
    # Have Git generate the standard checkout record, including @{-1}, but
    # never let it discover the live repository's config or run its hooks.
    ref = 'refs/heads/' + branch
    reader.run('update-ref', '--create-reflog', '-m', 'branch: Created from HEAD', ref, target, _ZERO)
    reader.run('symbolic-ref', '-m', f'checkout: moving from {repo.branch or repo.head} to {branch}', 'HEAD', ref)


def _check_head_undo(repo, _path):
    # Only the source must be free: a sibling taking the target may be the
    # very reason we need to leave it. A detached source has no reservation.
    def check_source():
        packed = panel._metadata(repo.project, _META / 'packed-refs', panel._OUTPUT) or b''
        _require(_refs(repo.project, packed).get('refs/heads/' + repo.branch) == repo.head)
        repo._state.require_available(repo.branch, live_project=repo.project)

    return check_source if repo.branch else None


def _undo_checkout(head, checkout):
    # ExitStack normally runs every callback even on failure. The published
    # files, index, refs and logs must stay together if HEAD cannot go back.
    try:
        head.close()
    except _ERRORS:
        raise ProjectError('Git could not restore the prior checkout. Check the branch, worktrees and index.') from None
    checkout.close()


def _check_creation_undo(repo, ref, path):
    # A sibling can adopt the ref without changing its bytes. Check under
    # each reacquired lock, after restoring the primary HEAD (if published).
    try:
        current, _ = _state(repo.project, repo.git)
        _require(current.directory == repo._state.directory and current.head == repo._state.head)
        branch = ref.removeprefix('refs/heads/')
        current.require_available(branch)
        if path == _META / 'logs' / ref:
            # Ref rollback runs first. Keep its log if a competing writer
            # locked, changed or recreated the branch.
            _require(ref not in current.refs)
        return partial(current.require_available, branch, live_project=repo.project)
    except _ERRORS:
        raise ProjectError('Git could not restore the new branch safely. Check the branch and worktrees.') from None


def _publish_logs(repo, reader, stack, undo, action, ref, oid, check_undo):
    previous = repo.head or _ZERO
    logs = {'HEAD': previous}
    if action != 'switchBranch':
        logs[ref] = previous if action == 'commit' else _ZERO
    for name, old in logs.items():
        path = _META / 'logs' / name
        record = (reader.work / path).read_bytes()
        _require(record.startswith(f'{old} {oid} '.encode()) and record.endswith(b'\n')
                 and record.count(b'\n') == 1 and len(record) <= 8192, _FAILED)
        publish = _metadata_lock(stack, repo.project, path)
        publish(record, undo=undo, check_undo=check_undo if name == ref else None, append=True)


def _switch(repo, reader, branch, target, check, undo):
    # Let Git materialize only the checked delta in its private worktree.
    # A failed checkout, timeout or oversized index cannot half-update the
    # live files. Record inverse operations until HEAD and index both verify.
    project = repo.project
    before, after = _entries(reader), _entries(reader, target)
    changes = sorted(_delta(before, after))
    _require(len(changes) <= panel._MAX_CHANGES, _LARGE)
    paths, originals = {}, {}
    size = 0
    for name in changes:
        path = _public_path(name.decode(), project if project._git_setup else None)
        parent = _checkout_parents(project, path)
        for entry in (before.get(name), after.get(name)):
            _require(not entry or entry[0] in (b'100644', b'100755'))
        paths[name] = path
        if name in before:
            with project._folder(path.parent) as folder:
                _require(parent == _identity(folder.stat('.')))
                info = folder.stat(path.name)
                _require(not info.st_mode & 0o7000)
                raw = panel._metadata(project, path, panel._OUTPUT, with_mtime=True)
                _require(raw and info.st_mtime_ns == raw[1])
                originals[name] = raw[0], info
                size += len(raw[0])
                _require(size <= panel.MAX_TEXT_BYTES, _LARGE)
        else:
            _require(reader.document(name.decode()) is None, _DIRTY)  # Includes ignored collisions.
    check()
    repo.check()
    _clean(reader)
    reader.env['GIT_WORK_TREE'] = str(reader.work)
    reader.run('read-tree', target)
    _require(_entries(reader) == after, _FAILED)
    _checkout_ref(repo, reader, branch, target)
    checkout = [name for name in changes if name in after]
    if checkout:
        _require(not repo._custom_attributes, _ATTRIBUTES)
        _check_conversions(reader, [name.decode() for name in checkout])
        sizes = reader.run('cat-file', '--batch-check', data=b''.join(after[n][1].encode() + b'\n' for n in checkout))
        for name, row in zip(checkout, sizes.splitlines(), strict=True):
            oid, kind, length = row.split()
            size += int(length)
            _require(oid == after[name][1].encode() and kind == b'blob' and int(length) <= panel._OUTPUT
                     and size <= panel.MAX_TEXT_BYTES, _LARGE)
        reader.run('checkout-index', '-z', '--stdin', data=b''.join(n + b'\0' for n in checkout))
    check()
    repo.check()
    for name, path in paths.items():
        new = None
        if name in after:
            source = reader.work / path
            info = source.lstat()
            _require(stat.S_ISREG(info.st_mode) and info.st_size <= panel._OUTPUT, _LARGE)
            new = source.read_bytes(), info
        _checkout_file(project, path, originals.get(name), new, undo)
    _clean(reader)


def _apply(repo, reader, action, args, author, check, stopped):
    project, expected = repo.project, repo._state
    branch = args.get('branch', repo.branch)
    ref = 'refs/heads/' + branch
    with ExitStack() as stack:
        root = stack.enter_context(project._folder(Path()))
        meta = stack.enter_context(panel._folder(project, _META))
        stack.enter_context(_write_guard(meta))
        _require(_identity(meta.stat('.')) == expected.directory)
        index = stack.enter_context(_lock(project, _META / 'index'))
        head = stack.enter_context(_lock(project, _META / 'HEAD'))
        if action not in ('stage', 'unstage'):
            _require(valid_branch(branch), _INVALID)
            update_ref = _metadata_lock(stack, project, _META / ref)
        undo = stack.enter_context(ExitStack())
        repo.check()
        if action in ('stage', 'unstage'):
            _stage(repo, reader, root, args['paths'], action == 'stage')
        elif action == 'commit':
            oid = _commit(repo, reader, root, args['message'].strip(), author)
            reader.env.update(GIT_COMMITTER_NAME=author[0], GIT_COMMITTER_EMAIL=author[1])
            reader.run('update-ref', '--create-reflog', '-m', 'commit', ref, oid, repo.head or _ZERO)
        elif action == 'switchBranch':
            oid = expected.refs[ref]
            _switch(repo, reader, branch, oid, check, undo)
        else:
            oid = repo.head

        # Only the prepared index/commit can be published. A late edit or
        # a newly selected workspace cannot get credit for this approval.
        check()
        repo.check()
        if action == 'stage':
            _check_ignored(repo, reader, args['paths'])
            _require(repo._attributes == _attribute_files(repo.project, repo._attribute_paths))
            for path in args['paths']:
                _approved_document(repo, reader, path)
        if author:
            _require(_author(reader) == author)
        check_undo = None
        if action == 'createBranch':
            # Same commit: publish refs and reflogs only. The locked index is
            # checked byte-for-byte in _state below, never rebuilt from HEAD.
            _checkout_ref(repo, reader, branch, oid)
            check_undo = partial(_check_creation_undo, repo, ref)
        if action not in ('stage', 'unstage'):
            _publish_logs(repo, reader, stack, undo, action, ref, oid, check_undo)
        if action in ('stage', 'unstage', 'switchBranch'):
            data = (reader.work / '.git/index').read_bytes()
            _require(0 < len(data) <= panel._OUTPUT)
            index(data, undo=undo, stopped=stopped)
            current = panel._metadata(project, _META / 'index', panel._OUTPUT, with_mtime=True)
            _require(current and current[0] == data, _FAILED)
            expected = replace(expected, index=current)
        if action not in ('stage', 'unstage'):
            if action != 'switchBranch':
                update_ref(oid.encode() + b'\n', undo=undo, check_undo=check_undo, stopped=stopped)
                expected = replace(expected, refs={**expected.refs, ref: oid})
                if action == 'createBranch':
                    _require(_state(project, repo.git)[0] == expected)
            if action != 'commit':
                checkout_undo, head_undo = undo.pop_all(), ExitStack()
                undo.callback(_undo_checkout, head_undo, checkout_undo)
                head(b'ref: ' + ref.encode() + b'\n', undo=head_undo, check_undo=partial(_check_head_undo, repo),
                     stopped=stopped)
            expected = replace(expected, head=(branch, oid.encode()))
        _require(_state(project, repo.git)[0] == expected, _FAILED)
        undo.pop_all()
        return oid if action == 'commit' else None


def perform(repo, action, args, confirm, check, *, selected=None, stopped=None):
    _require(isinstance(args, dict) and all(isinstance(v, str) for v in args.values()), _INVALID)
    _require(selected is None or action == 'stage' and not args, _INVALID)
    args = args.copy()
    author = None
    with _view(repo) as reader:
        if action in ('stage', 'unstage', 'stageAll', 'unstageAll'):
            unstage = action in ('unstage', 'unstageAll')
            if selected is not None:
                paths = list(selected)
                eligible = {p for group, p in repo._visible if group in ('unstaged', 'untracked')}
                _require(paths and len(paths) == len(set(paths)) and set(paths) <= eligible, _INVALID)
            elif action.endswith('All'):
                _require(not args, _INVALID)
                paths = sorted({p for group, p in repo._visible if (group == 'staged') == unstage})
                _require(paths, _INVALID)
            else:
                _require(args.keys() == {'group', 'path'} and (args['group'], args['path']) in repo._visible
                         and (args['group'] == 'staged') == unstage, _INVALID)
                paths = [args['path']]
            for path in paths:
                _public_path(path, repo.project)
                if not unstage:
                    _approved_document(repo, reader, path)
            action = 'unstage' if unstage else 'stage'
            args = {'paths': paths}
            subject = 'this file' if len(paths) == 1 else f'these {len(paths)} visible files'
            question = f'{action.capitalize()} {subject}?'
            details = 'Update only the listed index entries, not the working copy:\n' + '\n'.join(paths)
            result = ('File' if len(paths) == 1 else f'{len(paths)} files') + f' {action}d.'
        elif action == 'commit':
            _require(args.keys() == {'message'}, _INVALID)
            message = args['message']
            _require(message.strip() and len(message.encode()) <= 8192
                     and all(c.isprintable() or c in '\n\t' for c in message), 'Enter a plain-text commit message.')
            check_private_text(message, for_tools=True)
            _require(repo._can_commit and valid_branch(repo.branch), _PARTIAL)
            author = _author(reader)
            paths = sorted(p for group, p in repo._visible if group == 'staged')
            question = 'Commit only the staged changes?'
            details = (f'Branch: {repo.branch}\n{len(paths)} staged file(s), without hooks or signing:\n'
                       + '\n'.join(paths) + '\n\nMessage:\n' + message.strip())
            if repo.project._git_setup:
                details = f'Author and committer: {author[0]} <{author[1]}>\n' + details
            result = 'Committed the staged changes locally.'
        elif action in ('createBranch', 'switchBranch'):
            _require(args.keys() == {'branch'} and valid_branch(args['branch']) and repo.head, _INVALID)
            branch = args['branch']
            ref = 'refs/heads/' + branch
            repo._state.require_available(branch)
            if action == 'createBranch':
                for key in repo._state.refs:
                    _require(not _overlaps(ref, key), _INVALID)
                target = repo.head
                question = 'Create and switch to a new local branch at HEAD?'
                result = 'Created and switched branches. Your files and staging are unchanged.'
            else:
                _require(not repo._visible, _DIRTY)
                _require(branch != repo.branch and branch in repo.info['branches'] and ref in repo._state.refs, _INVALID)
                target = repo._state.refs[ref]
                for name in _checkout_names(reader, repo.head, target):
                    _checkout_parents(repo.project, _public_path(name, repo.project))
                _clean(reader)
                if not repo.branch:
                    # Only local branches guarantee a durable way back. Feed
                    # verified IDs, not names, to the isolated revision walk.
                    tips = {oid for key, oid in repo._state.refs.items() if key.startswith('refs/heads/')}
                    revisions = repo.head + '\n' + ''.join('^' + tip + '\n' for tip in tips)
                    _require(not reader.run('rev-list', '--max-count=1', '--stdin', data=revisions.encode()),
                             'Detached commits need a local branch. Use Create from HEAD before switching.')
                question, result = 'Switch local branches?', 'Switched branches.'
            details = f'From: {repo.branch or repo.head[:12]}\nTo: {branch} at {target[:12]}'
            if action == 'createBranch':
                details += '\nKeep all staged, unstaged and untracked changes in place. Nothing will be committed or pushed.'
        else:
            raise ProjectError(_INVALID)
        if confirm(f'{question}\n\nFolder: {repo.project.root}\n{details}') is not True:
            return False
        reader.deadline = monotonic() + 12
        check()
        repo.check()
        if author:
            _require(author == _author(reader))
        head = _apply(repo, reader, action, args, author, check, stopped)
        return {'message': result, **({'head': head} if head and repo.project._git_setup else {})}
