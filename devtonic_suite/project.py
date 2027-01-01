"""Bounded local files for an explicitly chosen project. No Tk or agent imports."""
import codecs
from contextlib import contextmanager, nullcontext, suppress
from copy import copy
from dataclasses import dataclass
import os
from pathlib import Path, PureWindowsPath
import re
import secrets
import stat
import sys
from threading import Event, Lock
import unicodedata

from . import source_warnings


MAX_ENTRIES = 500
MAX_BYTES = 256 * 1024
PROGRESS_FILE = 'devtonic-progress.json'
MISSION_FILE = 'devtonic.config.json'
LEGACY_MISSION = Path('.hermes/mission.json')
_LIMIT = 'The editor limit is 256 KiB per file.'
_UNSAFE = 'Choose a regular, non-private file or folder inside this project.'
_ROOT = 'Choose a trusted local project, not a home, system, private or linked folder.'
_UNAVAILABLE = 'Cannot access this project item. Check permissions and refresh.'
_CHANGED = 'File changed or unavailable. Copy your edits before using Reload.'
_QUEUE_STAGE = r'(?:0[1-9]|[12][0-9]|3[0-2])-[a-z][a-z-]*'
_QUEUE_STATUS = Path('docs/chain/status')

# Apply the same portable name policy to discovery AND every direct operation.
_PRIVATE = re.compile(
    r'(?:^|[. _-])(?:env|envrc|(?:client)?secrets?|credentials?|creds|passwords?|passwd|tokens?|'
    r'auth|oauth|keys?|keypairs?|keytab|pub|ntuser|appsettings|'
    r'api[-_ ]?keys?|private[-_ ]?keys?|service[-_ ]?accounts?|id_(?:rsa|dsa|ecdsa|ed25519)|'
    r'pem|p8|p12|pfx|crt|cer|der|jks|keystore|keychain|gpg|asc|ppk|kdbx|mobileprovision|'
    r'profiles?|sessions?|history|cookies|wallet|db|sqlite\d*|log)(?:[. _-]|$)')
_RESERVED = re.compile(r'(?:con|prn|aux|nul|com\d|lpt\d|conin\$|conout\$) *(?:\.|$)')
_SKIP = {'node_modules', 'venv', '__pycache__', 'appdata', 'library', 'user data', 'hermes',
         'devtonic.config.json', 'config.yaml', 'config.yml', 'settings.json', 'login data',
         'local storage', 'ssh', 'aws', 'gnupg', 'authorized_keys', 'known_hosts'}
# Keep matching suffixes and unmatched quotes, but don't consume the value:
# another, stronger field may start inside the same run of non-whitespace.
_FIELD = re.compile(r'''(?P<opening>["']?)(?:secret|token)(?P<closing>["']?)\s*[:=](?=\s*\S)''', re.I)
# This broader sharing filter can also match public package and project names.
# Never apply it to the local editor, root policy or workspace catalog.
_PACKAGE_TOKEN = re.compile(r'npm_[a-z0-9]{16,}|pypi-[\w-]{16,}', re.I)
_CREDENTIAL = re.compile(
    r'-----BEGIN [A-Z0-9 ]*(?:PRIVATE|PUBLIC) KEY(?: BLOCK)?-----|\bBearer\s+\S+|'
    r'\b(?:ssh-(?:rsa|dss|ed25519)|ecdsa-sha2-\w+)\s+[A-Za-z0-9+/]{12,}|'
    r'\b(?:sk[-_]|gh[pousr]_|github_pat_|hf_|xox[baprs]-|AIza|AKIA|glpat-|ASIA)[\w-]{12,}|'
    r'\bBasic\s+[a-z0-9+/=]{8,}|\beyJ[\w-]+\.[\w-]+\.[\w-]+|\b[a-z]+://[^\s/]+@|'
    r'(?:\b|_)(?:authorization|cookie|passphrase|(?:access|secret)[-_ ]?key|'
    r'database[-_ ]?url|recovery[-_ ]?phrase)["\']?\s*[:=]\s*\S+|'
    r'(?:api[-_]?key|password|passwd|private[-_]?key)["\']?\s*[:=]\s*\S+', re.I)
_ESCAPED = re.compile(r'\\(?:u[0-9A-Fa-f]{4}|x[0-9A-Fa-f]{2})')


class ProjectError(ValueError):
    """Only fixed, user-facing messages cross the file boundary."""


class MissingFile(ProjectError):
    """A child component is absent beneath a verified project directory."""


class FolderNotFile(ProjectError):
    """A read targeted a verified directory, not a private path or link."""


class PrivateText(ProjectError):
    def __init__(self, text, message='This looks like private data. Use a separate secure editor.'):
        super().__init__(message)
        # A rejected preview carries only the validated names of omitted literals.
        self.names = text.names if isinstance(text, source_warnings.Preview) else source_warnings.names_in(text)


class FilteredField(PrivateText):
    """Text withheld by a bare field match, without a stronger match."""


def _check_stopped(stopped):
    # Queue events throttle polling inside long commands and file scans. Never
    # reuse a cached result at a launch or publication boundary.
    if stopped is not None and getattr(stopped, 'is_set_now', stopped.is_set)():
        raise ProjectError('Turn stopped.')


def _local_stop(stopped):
    # After validating inputs, never poll the worker journal again: even the
    # queue's is_set() can block. Only the foreground has a local editor guard.
    if not isinstance(stopped, Event):
        return
    check_editor = getattr(stopped, 'check_local_editor', None)
    if check_editor is not None and not Event.is_set(stopped):
        check_editor()
    if Event.is_set(stopped):
        raise ProjectError('Turn stopped.')


def _check_tool_write(path):
    # Git restore is a write too, even in ordinary chat or a non-queue worker.
    key = unicodedata.normalize('NFKC', path.as_posix()).casefold()
    if key.endswith('.gate') or key in ('scripts/chain/queue.mjs', 'scripts/chain/driver.py',
                                        'scripts/gate.sh', 'docs/chain/repairs.md'):
        raise ProjectError('Queue definitions, gates and receipts are read-only for project tools.')


def _bare_field(field):
    # Only a whole quoted key can be ambiguous, never the tail of a label.
    if field['opening'] != field['closing']:
        return False
    text = field.string
    start = field.start()
    while start and text[start - 1] in ' \t':
        start -= 1
    if not start or text[start - 1] in '\r\n{[(,;=':
        return True
    if field['opening']:
        return False
    # Recognize code syntax, not a list of possible credential qualifiers.
    rust_path = text.startswith('::', field.end() - 1)
    if rust_path and text.endswith('::', 0, start):
        return True
    if start == field.start():
        return False
    # Inspect just the preceding word, not the entire prefix for each match.
    before = start
    while before and text[before - 1] not in ' \t\r\n{[(,;=':
        before -= 1
    word = text[before:start]
    # A standalone documentation label can introduce a bare sample assignment.
    # Do not generalize this to arbitrary prefixes or to quoted key suffixes.
    if word.casefold() == 'example:':
        while before and text[before - 1] in ' \t':
            before -= 1
        return not before or text[before - 1] in '\r\n'
    return word in ('const', 'let', 'mut', 'pub', 'var') or rust_path and word in ('return', 'use')


def check_private_text(text, *, for_tools=False, source=False):
    if source:
        text = source_warnings.references(text)
    # Check escaped assignments and compatibility characters without changing the sent/saved text.
    decoded = _ESCAPED.sub(lambda m: chr(int(m[0][2:], 16)), text)
    normalized = unicodedata.normalize('NFKC', decoded)
    forms = (text,) if normalized == text else (text, normalized)
    # Check every form for stronger matches before classifying a bare field.
    bare = False
    for form in forms:
        if (_CREDENTIAL.search(form) or for_tools and _PACKAGE_TOKEN.search(form)
                or source and source_warnings.has_literal(form)):
            raise PrivateText(form)
        for field in _FIELD.finditer(form):
            if not _bare_field(field):
                raise PrivateText(form)
            bare = True
    if bare:
        raise FilteredField(normalized)


def _allowed(name):
    name = unicodedata.normalize('NFKC', name).casefold()
    return (bool(name) and not name.startswith(('.', ' ')) and not name.endswith(('.', ' '))
            and name.isprintable() and not any(c in name for c in '/\\:*?"<>|~')
            and name not in _SKIP and not _RESERVED.match(name)
            and not _PRIVATE.search(name) and not _CREDENTIAL.search(name) and not _FIELD.search(name))


def _queue_source_name(name):
    # Only for local build sources and exact queue artifacts. Match _PRIVATE's
    # delimiters (including underscore) without consuming a following delimiter.
    name = unicodedata.normalize('NFKC', name).casefold()
    return not _CREDENTIAL.search(name) and not _FIELD.search(name) and _allowed(
        re.sub(r'(^|[. _-])(?:tokens?|wallet|sessions?)(?=[. _-]|$)', r'\1source', name))


def valid_root(path, home):
    """Pure policy, before any scan. Do not resolve a link into an allowed path."""
    if not path.is_absolute() or not path.name or home.is_relative_to(path):
        return False
    if path.anchor.startswith(('//', '\\\\')) or '..' in path.parts:
        return False
    parts = tuple(p.casefold() for p in path.parts[1:])
    if parts[0] in {'bin', 'boot', 'dev', 'etc', 'lib', 'lib64', 'opt', 'proc', 'root', 'run',
                    'sbin', 'srv', 'sys', 'usr', 'system', 'applications', 'windows', 'winnt',
                    'program files', 'program files (x86)', 'programdata', '$recycle.bin',
                    'system volume information'}:
        return False
    if parts[0] in {'tmp', 'volumes', 'mnt', 'media'} and len(parts) == 1:
        return False
    if parts[0] in {'private', 'var'}:
        # macOS and Unix temporary projects, never the temp container itself.
        rest = parts[1:] if parts[0] == 'private' else parts
        if not (rest[:2] == ('var', 'folders') and len(rest) > 5
                or rest[:2] == ('var', 'tmp') and len(rest) > 2
                or rest[:1] == ('tmp',) and len(rest) > 1):
            return False
    if path.is_relative_to(home):
        parts = path.relative_to(home).parts
    elif parts[0] in {'home', 'users', 'documents and settings'}:
        return False
    return all(_allowed(part) for part in parts)


def _relative(name):
    path = Path(name)
    if path.anchor or PureWindowsPath(name).anchor or not all(_allowed(p) for p in path.parts):
        raise ProjectError(_UNSAFE)
    return path


def _identity(info):
    return info.st_dev, info.st_ino


def _link(info):
    return (stat.S_ISLNK(info.st_mode) or
            getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _safe(info, device):
    return (not _link(info) and info.st_dev == device
            and not getattr(info, 'st_file_attributes', 0) & (stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM)
            and (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode) and info.st_nlink == 1))


def review_writes_supported():
    # Don't guess at Windows security descriptors, macOS ACLs or absent primitives.
    return (sys.platform == 'linux' and os.open in os.supports_dir_fd
            and os.rename in os.supports_dir_fd and hasattr(os, 'O_NOFOLLOW')
            and all(callable(getattr(os, key, None)) for key in ('fchmod', 'fchown', 'listxattr')))


def _plain_file(fd):
    try:
        if not os.listxattr(fd):  # Includes POSIX access ACLs, also on a newly created file.
            return
    except (OSError, TypeError, NotImplementedError):
        pass
    raise ProjectError('Cannot preserve special file metadata. Use a separate editor.')


def _lock_save(fd):
    """Lock a stable directory (Windows: lock file) until the caller closes its descriptor."""
    try:
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return
    except (ImportError, OSError):
        pass
    raise ProjectError('Cannot lock this destination. Check for another window and try again.')


@contextmanager
def _write_guard(folder):
    if folder.fd is not None:
        _lock_save(folder.fd)  # Released with the pinned folder descriptor.
        yield
        return
    # No directory fd on Windows. Use the existence of a session-local kernel
    # object as a nonblocking lease. It vanishes on close, including crashes.
    import ctypes as c
    kernel = c.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.argtypes = [c.c_void_p, c.c_int, c.c_wchar_p]
    kernel.CreateMutexW.restype = c.c_void_p
    kernel.CloseHandle.argtypes = [c.c_void_p]
    volume, index = _identity(folder.stat('.'))
    handle = kernel.CreateMutexW(None, False, f'Local\\DevtonicSuite.Save.{volume:x}.{index:x}')
    try:
        if not handle or c.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            raise ProjectError('Another window may be saving here. Check the file and try again.')
        yield
    finally:
        if handle:
            kernel.CloseHandle(handle)


@dataclass(frozen=True)
class Document:
    path: Path
    text: str
    encoding: str
    newline: str
    version: tuple


def _decode(raw, *, for_tools=False, source=False):
    if len(raw) > MAX_BYTES:
        raise ProjectError(_LIMIT)
    encoding = 'utf-8-sig' if raw.startswith(codecs.BOM_UTF8) else 'utf-8'
    try:
        text = raw.decode(encoding)
    except UnicodeDecodeError:
        raise ProjectError('Open UTF-8 text only. This file is binary or uses another encoding.') from None
    if re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]', text) or text.startswith('%PDF-'):
        raise ProjectError('Binary files are not supported.')
    check_private_text(text, for_tools=for_tools, source=source)
    endings = set(re.findall(r'\r\n?|\n', text))
    if len(endings) > 1:
        raise ProjectError('Mixed line endings are not supported.')
    newline = next(iter(endings), '\n')
    return text.replace(newline, '\n'), encoding, newline


@dataclass(frozen=True)
class _Folder:
    path: Path
    fd: int | None

    def child(self, name):
        return name if self.fd is not None else self.path / name

    def stat(self, name):
        return os.stat(self.child(name), dir_fd=self.fd, follow_symlinks=False)

    @contextmanager
    def stage(self, raw, original, *, reviewed=False, private=False):
        """Keep failed writes off the live file. Clean up only our own inode."""
        name = '.suite-' + secrets.token_hex(16)
        access = os.O_RDWR if reviewed else os.O_WRONLY
        flags = access | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0)
        created = None
        fd = os.open(self.child(name), flags, 0o600, dir_fd=self.fd)
        try:
            with os.fdopen(fd, 'w+b' if reviewed else 'wb') as file:
                created = os.fstat(fd)
                if private and (not stat.S_ISREG(created.st_mode) or created.st_nlink != 1
                                or stat.S_IMODE(created.st_mode) != 0o600 or created.st_uid != os.geteuid()):
                    raise ProjectError('Cannot verify owner-only file permissions. Use a secure editor.')
                if reviewed or private:
                    _plain_file(fd)
                file.write(raw)
                file.flush()
                if original is not None and os.name == 'posix':
                    if created.st_gid != original.st_gid:
                        os.fchown(fd, -1, original.st_gid)
                    os.fchmod(fd, stat.S_IMODE(original.st_mode))
                os.fsync(fd)
                if reviewed:
                    _plain_file(fd)
                    actual = os.fstat(fd)
                    expected = original if original is not None else created
                    if (actual.st_uid, actual.st_gid, actual.st_mode) != (
                            expected.st_uid, expected.st_gid, expected.st_mode):
                        raise ProjectError('Could not preserve file permissions.')
                    file.seek(0)
                    if file.read(len(raw) + 1) != raw:
                        raise ProjectError(_CHANGED)
                    created = actual  # Compare the post-sync version before publishing it.
            yield name, created
        finally:
            with suppress(FileNotFoundError):
                if created is not None and os.path.samestat(created, self.stat(name)):
                    os.unlink(self.child(name), dir_fd=self.fd)

    def check_stage(self, name, written, raw, *, reviewed, stopped):
        staged = self.stat(name)
        if (not os.path.samestat(written, staged) or staged.st_nlink != 1
                or staged.st_size != len(raw) or (reviewed and _version(staged) != _version(written))):
            raise ProjectError(_CHANGED)
        # Pin the inode across the fresh worker check. It can wait on the
        # journal, so verify the bytes afterwards, even on coarse timestamps.
        flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0)
        if os.name == 'posix':
            flags |= os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(self.child(name), flags, dir_fd=self.fd), 'rb') as file:
            opened = os.fstat(file.fileno())
            if not os.path.samestat(staged, opened) or not _safe(opened, written.st_dev):
                raise ProjectError(_CHANGED)
            _check_stopped(stopped)
            if file.read(len(raw) + 1) != raw or _version(os.fstat(file.fileno())) != _version(opened):
                raise ProjectError(_CHANGED)
        return _version(staged)


class Project:
    _queue_path = None
    _for_tools = False
    _git_setup = False
    _git_panel = False

    def __init__(self, root):
        self.root = Path(root)
        self._writes = Lock()  # Progress and the text editor can have the same file open.
        try:
            # Use the launch path only to exclude a nonstandard runtime home.
            # Never probe or resolve the profile itself.
            excluded = (os.getenv('HERMES_HOME'), os.getenv('DEVTONIC_SUITE_EXCLUDE'))
            self._profiles = tuple(Path(os.path.abspath(folder)) for folder in excluded if folder)
            if not valid_root(self.root, Path.home()) or self._in_profile(self.root):
                raise ProjectError(_ROOT)
            # Reject linked ancestors as well as a linked final component.
            for directory in reversed((self.root, *self.root.parents)):
                info = directory.lstat()
                if _link(info) or not stat.S_ISDIR(info.st_mode):
                    raise ProjectError(_ROOT)
            if not _safe(info, info.st_dev):
                raise ProjectError(_ROOT)
            self.identity = _identity(info)
        except (OSError, RuntimeError, UnicodeError):
            raise ProjectError(_ROOT) from None

    def _in_profile(self, path):
        return any(path.is_relative_to(folder) for folder in self._profiles)

    @contextmanager
    def _folder(self, relative):
        # On POSIX pin each directory before descending. On Windows inspect
        # every component for reparse points; Python has no dir_fd there.
        if self._in_profile(self.root / relative):
            raise ProjectError(_UNSAFE)
        fd = None
        try:
            path = Path(self.root.anchor)
            for name in (*self.root.parts[1:], *relative.parts):
                path /= name
                try:
                    if os.name == 'posix':
                        new = os.open(name if fd is not None else path,
                                      os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                    else:
                        info = path.lstat()
                except FileNotFoundError:
                    # Never classify the root, its ancestors or an error after
                    # opening as absent. Confirm no entry, even a dangling link.
                    if path.parent.is_relative_to(self.root):
                        try:
                            _Folder(path.parent, fd).stat(name)
                        except FileNotFoundError:
                            raise MissingFile(_UNAVAILABLE) from None
                    raise
                if os.name == 'posix':
                    if fd is not None:
                        os.close(fd)
                    fd = new
                    info = os.fstat(fd)
                elif _link(info) or not stat.S_ISDIR(info.st_mode):
                    raise ProjectError(_UNSAFE)
                if path == self.root and _identity(info) != self.identity:
                    raise ProjectError('Project changed on disk. Choose the project again.')
                if path.is_relative_to(self.root) and not _safe(info, self.identity[0]):
                    raise ProjectError(_UNSAFE)
            yield _Folder(path, fd)
        except OSError:
            raise ProjectError(_UNAVAILABLE) from None
        finally:
            if fd is not None:
                os.close(fd)

    def listing(self, directory=Path()):
        entries = []
        limited = False
        with self._folder(_relative(directory)) as folder:
            with os.scandir(folder.fd if folder.fd is not None else folder.path) as items:
                for index, item in enumerate(items):
                    if index == MAX_ENTRIES:
                        limited = True
                        break
                    if not _allowed(item.name) or self._in_profile(folder.path / item.name):
                        continue
                    try:
                        info = folder.stat(item.name)
                    except OSError:
                        continue
                    if _safe(info, self.identity[0]):
                        entries.append((item.name, stat.S_ISDIR(info.st_mode)))
        return sorted(entries, key=lambda e: (not e[1], e[0].casefold())), limited

    def for_git(self):
        # Keep F8's path exception off the editor's shared Project. Tool views
        # still need their own turn-scoped setup grant, even through this panel.
        view = copy(self)
        view._git_panel = True
        return view

    @property
    def _allow_gitignore(self):
        return self._git_setup if self._for_tools else self._git_panel

    def for_tools(self, stage=None, *, git_setup=False):
        # Apply the extra filter during decoding, including command inputs.
        # The normal editor shares the identity and write lock, not this policy.
        view = self.for_handoff(stage, optional=True) if stage else copy(self)
        if not stage or _PACKAGE_TOKEN.search(stage):
            view._queue_path = None
        view._for_tools = True
        view._git_setup = git_setup is True and stage is None
        return view

    def for_handoff(self, stage, *, optional=False):
        """Share the project's identity and write lock, not another stage's exception."""
        if not isinstance(stage, str) or not re.fullmatch(_QUEUE_STAGE, stage):
            raise ProjectError(_UNSAFE)
        # A valid assignment can still be too private for a report exception.
        # Only tool binding is optional; receipt handling must fail closed.
        eligible = _queue_source_name(stage)
        if not eligible and not optional:
            raise ProjectError(_UNSAFE)
        view = copy(self)
        view._queue_path = _QUEUE_STATUS / f'repair-{stage}.md' if eligible else None
        return view

    def _for_receipt(self, stage):
        """Coordinator only. Never bind this view to project tools."""
        view = self.for_handoff(stage)
        view._queue_path = view._queue_path.with_suffix('.md.gate')
        return view

    def relative(self, name):
        # Only Git and foreground setup can use this exact root file. Never
        # make dotfiles valid components, directory roots or search targets.
        if self._allow_gitignore and os.fspath(name) == '.gitignore':
            if self._in_profile(self.root / '.gitignore'):
                raise ProjectError(_UNSAFE)
            return Path('.gitignore')
        path = self._queue_path
        if path is not None and (name == path.as_posix() or name == path):
            if self._in_profile(self.root / path):
                raise ProjectError(_UNSAFE)
            return path
        return _relative(name)

    def read(self, name, *, missing_ok=False, preview=False):
        path = self.relative(name)
        if not path.name or self._in_profile(self.root / path):
            raise ProjectError(_UNSAFE)
        return self._read_document(path, missing_ok, preview=preview and self._for_tools)

    def read_mission(self, *, legacy=False):
        # Only this fixed project document can bypass _relative. Never expose
        # it through Code, search, Git, Review or a renderer-supplied path.
        path = LEGACY_MISSION if legacy else Path(MISSION_FILE)
        if self._in_profile(self.root / path):
            raise ProjectError(_UNSAFE)
        if legacy:
            with self._folder(Path()) as folder:
                try:
                    folder.stat(path.parent.name)
                except FileNotFoundError:
                    return None
        return self._read_document(path, True)

    def _read_document(self, path, missing_ok, *, preview=False):
        with self._folder(path.parent) as folder:
            try:
                original = folder.stat(path.name)
            except FileNotFoundError:
                if missing_ok:
                    return None
                raise MissingFile(_UNAVAILABLE) from None
            if not _safe(original, self.identity[0]):
                raise ProjectError(_UNSAFE)
            if stat.S_ISDIR(original.st_mode):
                raise FolderNotFile(_UNSAFE)
            if original.st_size > MAX_BYTES:
                raise ProjectError(_LIMIT)
            flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0)
            if os.name == 'posix':
                flags |= os.O_NOFOLLOW | os.O_NONBLOCK
            with os.fdopen(os.open(folder.child(path.name), flags, dir_fd=folder.fd), 'rb') as file:
                info = os.fstat(file.fileno())
                if not os.path.samestat(original, info) or not _safe(info, self.identity[0]):
                    raise ProjectError(_UNSAFE)
                raw = file.read(MAX_BYTES + 1)
                # On Windows stat can report creation time as ctime while fstat
                # reports change time. Compare each source with itself, tied by
                # samestat above. Save and reload use the path snapshot.
                version = _version(original)
                if (_version(os.fstat(file.fileno())) != _version(info)
                        or _version(folder.stat(path.name)) != version):
                    raise ProjectError('File changed during read. Try opening it again.')
        source = self._for_tools and source_warnings.is_source(path)
        try:
            return Document(path, *_decode(raw, for_tools=self._for_tools, source=source), version)
        except PrivateText as finding:
            # Only explicit source previews. Recheck the entire replacement,
            # with no second filesystem read and no Document/save authority.
            if not preview:
                raise
            item = source_warnings.preview(path, raw.decode('utf-8-sig').replace('\r\n', '\n'))
            if item is None:
                raise
            try:
                _decode(item.text.encode(), for_tools=True, source=True)
            except ProjectError:
                # A bare field left after masking cannot downgrade the original finding.
                raise finding from None
            return item

    def _unchanged(self, document):
        try:
            current = self.read_mission() if document.path == Path(MISSION_FILE) else self.read(document.path)
            if current == document:
                return
        except ProjectError:
            pass  # A missing, replaced or newly unsafe file is a conflict too.
        raise ProjectError(_CHANGED)

    def save(self, document, text, *, reviewed=False, stopped=None, check_source=None):
        """Replace only a previously loaded, still-matching regular file."""
        self.relative(document.path)
        if reviewed and not review_writes_supported():
            raise ProjectError('Review writes unavailable: cannot verify file permissions here.')
        with self._writes:
            return self._save(document, text, reviewed=reviewed, stopped=stopped, check_source=check_source)

    def _check_publication(self, path, parent, tmp, staged, stopped, *, document=None):
        if document is not None:
            self._unchanged(document)
        # Re-walk the root and match the pinned directory, not just its name.
        with self._folder(path.parent) as current:
            if not os.path.samestat(parent, current.stat('.')):
                raise ProjectError(_CHANGED)
            info = current.stat(tmp)
            if info.st_nlink != 1 or _version(info) != staged:
                raise ProjectError(_CHANGED)
            # A create still requires absence; link without replacement also
            # protects against a new arrival after this check.
            try:
                version = _version(current.stat(path.name))
            except FileNotFoundError:
                version = None
            if version != (document.version if document is not None else None):
                raise ProjectError(_CHANGED)
        _local_stop(stopped)

    def _save(self, document, text, *, reviewed, stopped=None, check_source=None):
        if len(text) > MAX_BYTES:
            raise ProjectError(_LIMIT)
        if '\r' in text:
            raise ProjectError('Use plain lines in the editor, without embedded carriage returns.')
        try:
            raw = text.replace('\n', document.newline).encode(document.encoding)
        except UnicodeEncodeError:
            raise ProjectError('Cannot save this edit as UTF-8.') from None
        source = self._for_tools and source_warnings.is_source(document.path)
        if _decode(raw, for_tools=self._for_tools, source=source)[0] != text:
            raise ProjectError('Cannot preserve the text encoding.')
        self._unchanged(document)
        if text == document.text:
            return document
        path = document.path
        with self._folder(path.parent) as folder, _write_guard(folder):
            parent = folder.stat('.')
            info = folder.stat(path.name)
            if _version(info) != document.version:
                raise ProjectError(_CHANGED)
            if not info.st_mode & stat.S_IWUSR or info.st_mode & 0o7000 or (
                    os.name == 'posix' and info.st_uid != os.geteuid()):
                raise ProjectError('Save requires a writable file you own, without special mode bits.')
            if reviewed:
                fd = os.open(folder.child(path.name), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                             dir_fd=folder.fd)
                try:
                    if _version(os.fstat(fd)) != document.version:
                        raise ProjectError(_CHANGED)
                    _plain_file(fd)
                finally:
                    os.close(fd)
            _check_stopped(stopped)
            with folder.stage(raw, info, reviewed=reviewed) as (tmp, written):
                staged = folder.check_stage(tmp, written, raw, reviewed=reviewed, stopped=stopped)
                if check_source:
                    check_source()
                self._check_publication(path, parent, tmp, staged, stopped, document=document)
                os.replace(folder.child(tmp), folder.child(path.name),
                           src_dir_fd=folder.fd, dst_dir_fd=folder.fd)
            saved = self.read_mission() if path == Path(MISSION_FILE) else self.read(path)
            if not saved or saved.text != text or saved.version[:2] != _identity(written):
                raise ProjectError(_CHANGED)
            return saved

    def save_mission(self, document, text, *, reviewed=False, stopped=None, check_source=None):
        if reviewed and not review_writes_supported():
            raise ProjectError('Review writes unavailable: cannot verify file permissions here.')
        if document is None:
            return self._create(MISSION_FILE, text, reviewed=reviewed, stopped=stopped, check_source=check_source)
        if document.path != Path(MISSION_FILE):
            raise ProjectError(_UNSAFE)
        with self._writes:
            return self._save(document, text, reviewed=reviewed, stopped=stopped, check_source=check_source)

    def create_progress(self, text, *, check_source=None):
        """Publish a complete new backlog without ever replacing an existing path."""
        return self._create(PROGRESS_FILE, text, check_source=check_source)

    def create(self, name, text, *, parent, reviewed=False, stopped=None):
        """Create one file in an existing, previously checked directory. Never overwrite."""
        path = self.relative(name)
        if not path.name or parent is None:
            raise ProjectError(_UNSAFE)
        if reviewed and not review_writes_supported():
            raise ProjectError('Review writes unavailable: cannot verify file permissions here.')
        return self._create(path, text, parent=parent, reviewed=reviewed, stopped=stopped)

    def _create(self, name, text, *, parent=None, reviewed=False, stopped=None, check_source=None):
        path = Path(name)
        if self._in_profile(self.root / path):
            raise ProjectError(_UNSAFE)
        raw = text.encode('utf-8')
        source = self._for_tools and source_warnings.is_source(path)
        if _decode(raw, for_tools=self._for_tools, source=source)[0] != text:
            raise ProjectError('Cannot preserve the text encoding.')
        # Two different filenames can represent the same project backlog. Use
        # the same directory lease as replacements, not just a no-clobber link.
        tracker = path in (Path(MISSION_FILE), Path(PROGRESS_FILE))
        with self._writes, self._folder(path.parent) as folder, (_write_guard(folder) if tracker else nullcontext()):
            pinned = folder.stat('.')
            if parent is not None and not os.path.samestat(parent, pinned):
                raise ProjectError(_CHANGED)
            _check_stopped(stopped)
            with folder.stage(raw, None, reviewed=reviewed, private=reviewed) as (tmp, written):
                staged = folder.check_stage(tmp, written, raw, reviewed=reviewed, stopped=stopped)
                if check_source:
                    check_source()
                self._check_publication(path, pinned, tmp, staged, stopped)
                try:
                    os.link(folder.child(tmp), folder.child(path.name),
                            src_dir_fd=folder.fd, dst_dir_fd=folder.fd, follow_symlinks=False)
                except FileExistsError:
                    raise ProjectError(_CHANGED) from None
                except (OSError, NotImplementedError):
                    raise ProjectError('Cannot create project file. Check permissions and hard-link support.') from None
            saved = self.read_mission() if path == Path(MISSION_FILE) else self.read(path)
            if not saved or saved.text != text or saved.version[:2] != _identity(written):
                raise ProjectError(_CHANGED)
            return saved


def _version(info):
    return (*_identity(info), info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_mode)
