"""Private Suite workspace snapshots. Only the native picker supplies a new project.

The small MRU is not the archive: picking an evicted project can recover its
windows. Each window holds an OS lock on a separate, never-replaced inode,
not the JSON file that changes on every save. Closing the handle (including
process death) releases the slot. No PID files, timeouts or chat data in locks.
"""
from contextlib import contextmanager, ExitStack, suppress
from dataclasses import dataclass
import errno
import hashlib
import json
import os
from pathlib import Path
import re
from secrets import token_hex
import stat
import sys
from threading import Lock
from time import monotonic, sleep

from . import home
from .profile import _unique
from .project import (Project, ProjectError, _Folder, _identity, _link, _plain_file,
                      _version, check_private_text, valid_root)


_MAX_RECENT = 20
_MAX_SLOTS = 16
_LIMIT = 4 * 1024 * 1024
_INDEX_LIMIT = 256 * 1024
_INDEX = 'recent.json'
_BAD = 'Cannot use saved workspaces. Check the profile, files and permissions.'
_CHANGED = 'This workspace changed on disk. Reopen it before saving.'
_BUSY = 'That workspace is in use. Close the other window and try again.'
_MISSING = 'Choose a project from the current Recent list.'


def _encode(value, limit):
    raw = bytearray()
    encoder = json.JSONEncoder(ensure_ascii=False, allow_nan=False, separators=(',', ':'))
    for chunk in encoder.iterencode(value):
        if len(chunk) > limit - len(raw):
            raise ProjectError('The workspace is too large to save.')
        raw.extend(chunk.encode('utf-8'))
        if len(raw) > limit:
            raise ProjectError('The workspace is too large to save.')
    return raw


def _decode(raw):
    value = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique)
    if not isinstance(value, dict):
        raise ValueError
    return value


def _private(info, *, directory=False):
    if _link(info) or (not stat.S_ISDIR(info.st_mode) if directory else
                       not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
        raise ProjectError(_BAD)
    if os.name == 'posix' and (info.st_uid != os.geteuid()
                               or stat.S_IMODE(info.st_mode) != (0o700 if directory else 0o600)):
        raise ProjectError(_BAD)
    return info


def _private_dacl(text):
    # SDDL from the OS, never renderer input. Permit only plain grants to the
    # verified owner, owner rights, SYSTEM and local administrators.
    return bool(re.fullmatch(r'O:(?P<owner>S-[0-9-]+|[A-Z]{2})D:[PAIR]*'
                             r'(?:\(A;[A-Z]*;[a-zA-Z0-9]+;;;(?:(?P=owner)|OW|SY|BA)\))+', text))


def _windows_user():
    from ctypes import byref, c_uint32, c_void_p, create_string_buffer, windll

    token = create_string_buffer(256)  # TOKEN_USER begins with the user's SID pointer.
    # GetCurrentProcessToken() pseudo-handle, TokenUser.
    if not windll.advapi32.GetTokenInformation(c_void_p(-4), 1, token, len(token), byref(c_uint32())):
        raise ProjectError(_BAD)
    return c_void_p.from_buffer(token)  # Keeps the token buffer alive.


@contextmanager
def _windows_security(*, directory=False):
    """Set both owner and protected DACL at creation, even for elevated tokens."""
    import ctypes as ct

    class SecurityAttributes(ct.Structure):
        _fields_ = [('length', ct.c_uint32), ('descriptor', ct.c_void_p), ('inherit_handle', ct.c_int)]

    api = ct.windll.advapi32
    sid, descriptor = ct.c_wchar_p(), ct.c_void_p()
    if not api.ConvertSidToStringSidW(_windows_user(), ct.byref(sid)):
        raise ProjectError(_BAD)
    try:
        # A token's default owner can be Administrators rather than TokenUser.
        flags = 'OICI' if directory else ''
        sddl = f'O:{sid.value}D:P(A;{flags};FA;;;{sid.value})'
        if not api.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ct.byref(descriptor), None):
            raise ProjectError(_BAD)
        yield SecurityAttributes(ct.sizeof(SecurityAttributes), descriptor, False)
    finally:
        if descriptor:
            ct.windll.kernel32.LocalFree(descriptor)
        ct.windll.kernel32.LocalFree(sid)


def _windows_mkdir(path):
    import ctypes as ct
    kernel = ct.WinDLL('kernel32', use_last_error=True)
    with _windows_security(directory=True) as attributes:
        if not kernel.CreateDirectoryW(str(path), ct.byref(attributes)):
            raise ct.WinError(ct.get_last_error())


def _windows_acl(fd):
    import msvcrt
    from ctypes import byref, c_void_p, c_wchar_p, windll

    api = windll.advapi32
    user = _windows_user()
    owner, dacl, descriptor, text = c_void_p(), c_void_p(), c_void_p(), c_wchar_p()
    handle = c_void_p(msvcrt.get_osfhandle(fd))
    # SE_FILE_OBJECT; read just OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION.
    if api.GetSecurityInfo(handle, 1, 5, byref(owner), None, byref(dacl), None, byref(descriptor)):
        raise ProjectError(_BAD)
    try:
        if (not owner or not dacl or not api.EqualSid(owner, user)
                or not api.ConvertSecurityDescriptorToStringSecurityDescriptorW(descriptor, 1, 5, byref(text), None)
                or not _private_dacl(text.value)):
            raise ProjectError(_BAD)
    finally:
        if text:
            windll.kernel32.LocalFree(text)
        windll.kernel32.LocalFree(descriptor)


def _check_acl(fd):
    if sys.platform == 'linux':
        _plain_file(fd)  # Includes inherited POSIX ACLs.
    elif sys.platform == 'darwin':
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        libc.acl_get_fd_np.restype = ctypes.c_void_p
        acl = libc.acl_get_fd_np(fd, 0x100)  # ACL_TYPE_EXTENDED
        if acl:
            libc.acl_free(ctypes.c_void_p(acl))
            raise ProjectError(_BAD)
        if ctypes.get_errno() != errno.ENOENT:  # No extended ACL.
            raise ProjectError(_BAD)
    elif os.name == 'nt':
        _windows_acl(fd)
    else:
        raise ProjectError(_BAD)


def _revision(folder, name):
    try:
        return _version(_private(folder.stat(name)))
    except FileNotFoundError:
        return None


def _cleanup(folder, name, created):
    with suppress(FileNotFoundError):
        if created is not None and os.path.samestat(created, folder.stat(name)):
            os.unlink(folder.child(name), dir_fd=folder.fd)


def _open_fd(folder, name, *, writable, new):
    path = folder.child(name)
    flags = os.O_RDWR if writable else os.O_RDONLY
    if os.name != 'nt':
        if new:
            flags |= os.O_CREAT | os.O_EXCL
        return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=folder.fd)

    import _winapi
    import ctypes as ct
    import msvcrt
    access = _winapi.GENERIC_READ | (_winapi.GENERIC_WRITE if writable else 0)
    # Share read/write for competing lockers, never delete/rename. Open the
    # reparse point itself so the handle checks cannot be redirected.
    share, no_follow = 3, 0x00200000
    if new:
        with _windows_security() as attributes:
            handle = _winapi.CreateFile(str(path), access, share, ct.addressof(attributes),
                                        1, no_follow, _winapi.NULL)  # CREATE_NEW
    else:
        handle = _winapi.CreateFile(str(path), access, share, _winapi.NULL,
                                    _winapi.OPEN_EXISTING, no_follow, _winapi.NULL)
    try:
        return msvcrt.open_osfhandle(handle, flags | os.O_BINARY | os.O_NOINHERIT)
    except BaseException:
        _winapi.CloseHandle(handle)
        raise


def _file(folder, name, *, create=False, exclusive=False):
    """Check the actual handle before reading, writing even one byte, or locking."""
    before = _revision(folder, name)
    if exclusive and before is not None:
        raise ProjectError(_CHANGED)
    # Concurrent openat(O_CREAT) can spuriously fail with ENOENT on Darwin.
    # Create exclusively; only a shared lock may reopen a competing winner.
    new = create and before is None
    try:
        fd = _open_fd(folder, name, writable=create, new=new)
    except FileExistsError:
        if not new or exclusive:
            raise
        before = _revision(folder, name)
        if before is None:
            raise ProjectError(_CHANGED) from None
        fd = _open_fd(folder, name, writable=True, new=False)
    opened = None
    try:
        opened = os.fstat(fd)
        _private(opened)
        _check_acl(fd)
        if ((before is not None and before[:2] != _identity(opened))
                or not os.path.samestat(opened, _private(folder.stat(name)))):
            raise ProjectError(_CHANGED)
        return os.fdopen(fd, 'r+b' if create else 'rb')
    except BaseException:
        os.close(fd)
        if exclusive:
            _cleanup(folder, name, opened)
        raise


def _read(folder, name, limit):
    before = _revision(folder, name)
    if before is None:
        return None, None
    if not 0 < before[2] <= limit:
        raise ProjectError(_BAD)
    with _file(folder, name) as stream:
        opened = _version(os.fstat(stream.fileno()))
        raw = stream.read(limit + 1)
        if (opened[:2] != before[:2] or len(raw) != before[2]
                or _version(os.fstat(stream.fileno())) != opened or _revision(folder, name) != before):
            raise ProjectError(_CHANGED)
    return raw, before


def _lock(folder, name, *, wait=False):
    """Bound the wait for a short catalog transaction. Never wait for a window."""
    lock = _file(folder, name, create=True)
    deadline = monotonic() + 2
    try:
        if os.fstat(lock.fileno()).st_size:
            raise ProjectError(_BAD)
        while True:
            try:
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return lock
            except OSError as error:
                if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, errno.EDEADLK):
                    break
                if not wait:
                    lock.close()
                    return None
                if monotonic() >= deadline:
                    raise ProjectError(_BUSY) from None
                sleep(.01)
        raise ProjectError(_BAD)
    except BaseException:
        lock.close()
        raise


def _check_lock(folder, name, lock):
    if not os.path.samestat(_private(os.fstat(lock.fileno())), _private(folder.stat(name))):
        raise ProjectError(_CHANGED)


def _birth(folder):
    """An inode can be recycled immediately. Unlike ctime, creation survives edits."""
    if sys.platform == 'linux':
        # Python's Linux stat_result doesn't expose birth time. Ask statx on
        # the pinned descriptor (linux/stat.h: mask at 0, stx_btime at 0x50).
        import ctypes
        import struct
        statx = getattr(ctypes.CDLL(None), 'statx', None)
        data = ctypes.create_string_buffer(256)
        if statx and statx(folder.fd, b'', 0x1000, 0x800, data) == 0:  # AT_EMPTY_PATH, STATX_BTIME
            if struct.unpack_from('=I', data)[0] & 0x800:
                seconds, nanos = struct.unpack_from('=qI', data, 0x50)
                return seconds * 1_000_000_000 + nanos
        return 0  # Filesystems without birth time still require Project.identity.
    info = os.fstat(folder.fd) if folder.fd is not None else folder.path.lstat()
    if hasattr(info, 'st_birthtime_ns'):
        return info.st_birthtime_ns
    if hasattr(info, 'st_birthtime'):
        return int(info.st_birthtime * 1_000_000_000)
    return info.st_ctime_ns if os.name == 'nt' else 0  # Older Python on Windows.


def _root(project):
    if not isinstance(project, Project) or Project(project.root).identity != project.identity:
        raise ProjectError(_CHANGED)
    with project._folder(Path()) as folder:
        return [*project.identity, _birth(folder)]


def _lookup(entries, id):
    for entry in entries:
        if isinstance(id, str) and entry['id'] == id:
            return entry
    raise ProjectError(_MISSING)


def _take_entry(entries, path, identity, opaque_id=None):
    """Extract a row for promotion. An active lease can outlive its MRU row."""
    for i, entry in enumerate(entries):
        if entry['path'] == path and entry['identity'] == identity:
            return entries.pop(i)
    return {'path': path, 'identity': identity, 'id': opaque_id or token_hex(16), 'locks': []}


def _numbers(value, count):
    return isinstance(value, list) and len(value) == count and all(type(n) is int for n in value)


def _catalog(folder, scope):
    raw, revision = _read(folder, _INDEX, _INDEX_LIMIT)
    if raw is None:
        return [], None
    data = _decode(raw)
    if (data.keys() != {'version', 'scope', 'recent'} or type(data['version']) is not int or data['version'] != 1
            or not _numbers(data['scope'], len(scope)) or data['scope'] != scope
            or not isinstance(data['recent'], list) or len(data['recent']) > _MAX_RECENT):
        raise ProjectError(_BAD)
    ids, roots = set(), set()
    marked = False
    for entry in data['recent']:
        if (not isinstance(entry, dict) or entry.keys() - {'resume'} != {'id', 'path', 'identity', 'locks'}
                or not isinstance(entry['id'], str) or not re.fullmatch('[0-9a-f]{32}', entry['id'])
                or entry['id'] in ids or not isinstance(entry['path'], str) or not entry['path'].isprintable()
                or not _numbers(entry['identity'], 3) or not isinstance(entry['locks'], list)
                or not 1 <= len(entry['locks']) <= _MAX_SLOTS or not all(_numbers(v, 2) for v in entry['locks'])):
            raise ProjectError(_BAD)
        # Older catalogs have no marker. Only one known window can be last.
        if 'resume' in entry:
            if marked or type(entry['resume']) is not int or not 1 <= entry['resume'] <= len(entry['locks']):
                raise ProjectError(_BAD)
            marked = True
        ids.add(entry['id'])
        path = Path(entry['path'])
        key = (entry['path'], *entry['identity'])
        if key in roots or str(path) != entry['path'] or not valid_root(path, Path.home()):
            raise ProjectError(_BAD)
        roots.add(key)
        check_private_text(entry['path'])
    return data['recent'], revision


@dataclass
class _Window:
    project: Project
    identity: list
    opaque_id: str
    key: str
    slot: int
    lease: object
    revision: tuple | None

    @property
    def name(self):
        return f'{self.key}.{self.slot}'

    def check(self, folder):
        _check_lock(folder, self.name + '.lock', self.lease)
        if _root(self.project) != self.identity:
            raise ProjectError(_CHANGED)


class WorkspaceStore:
    """One open slot per store. Close before reusing it for another project."""
    def __init__(self):
        self._path = home.active_home() / 'workspaces'
        self._scope = None
        self._gate = None
        self._window = None
        self._mutex = Lock()

    @property
    def slot(self) -> int | None:
        window = self._window
        return window.slot if window else None

    def close(self):
        with self._mutex:
            if self._window:
                window, self._window = self._window, None
                window.lease.close()

    def _profile(self):
        if self._path.parent != home.active_home():
            raise ProjectError(_CHANGED)
        root = home._root()
        for parent in reversed(self._path.parents):
            info = home._check(parent, directory=True)
            if parent.is_relative_to(root):
                _private(info, directory=True)
        home.check_current()
        return _identity(info)

    def _check(self):
        profile = self._profile()
        area = _identity(_private(self._path.lstat(), directory=True))
        gate = _identity(_private((self._path / 'recent.lock').lstat()))
        if self._scope != [*profile, *area] or self._gate != gate:
            raise ProjectError(_CHANGED)

    @contextmanager
    def _access(self):
        """Serialize catalog edits across processes and pin the directory on POSIX."""
        with self._mutex:
            fd = None
            try:
                profile = self._profile()
                if os.name == 'posix':
                    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
                    for part in self._path.parent.parts:
                        new = os.open(part, flags, dir_fd=fd)
                        if fd is not None:
                            os.close(fd)
                        fd = new
                    if _identity(os.fstat(fd)) != profile:
                        raise ProjectError(_CHANGED)
                if self._scope is None:
                    with suppress(FileExistsError):
                        if os.name == 'nt':
                            _windows_mkdir(self._path)
                        else:
                            os.mkdir(self._path.name, 0o700, dir_fd=fd)
                if fd is not None:
                    new = os.open(self._path.name, flags, dir_fd=fd)
                    os.close(fd)
                    fd = new
                area = _private(os.fstat(fd) if fd is not None else self._path.lstat(), directory=True)
                scope = [*profile, *_identity(area)]
                if self._scope is not None and self._scope != scope:
                    raise ProjectError(_CHANGED)
                self._scope = scope
                folder = _Folder(self._path, fd)
                with _lock(folder, 'recent.lock', wait=True) as gate:
                    self._gate = _identity(_private(os.fstat(gate.fileno())))
                    self._check()
                    yield folder
                return
            except ProjectError:
                raise
            except (OSError, ValueError, TypeError, RecursionError, OverflowError, ImportError, AttributeError):
                pass
            finally:
                if fd is not None:
                    os.close(fd)
            # contextmanager can restore the exception thrown into yield.
            # Keep filesystem diagnostics out of even a formatted traceback.
            raise ProjectError(_BAD) from None

    def _publish(self, folder, name, value, revision, limit, window=None, *, before_replace=None):
        raw = _encode(value, limit)
        if _decode(raw) != value:  # Never silently coerce tuples or non-string keys.
            raise ProjectError(_BAD)
        tmp = '.suite-' + token_hex(16)
        created = None
        try:
            with _file(folder, tmp, create=True, exclusive=True) as stream:
                created = os.fstat(stream.fileno())
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            staged, version = _read(folder, tmp, limit)
            self._check()
            if window:
                window.check(folder)
            if (staged != raw or version[:2] != _identity(created) or _revision(folder, tmp) != version
                    or _revision(folder, name) != revision):
                raise ProjectError(_CHANGED)
            if before_replace:
                before_replace()  # Local cancellation only; never re-enter the catalog lock.
            os.replace(folder.child(tmp), folder.child(name), src_dir_fd=folder.fd, dst_dir_fd=folder.fd)
            saved, actual = _read(folder, name, limit)
            self._check()
            if window:
                window.check(folder)
            if saved != raw or actual[:2] != _identity(created):
                raise ProjectError(_CHANGED)
            return actual
        finally:
            _cleanup(folder, tmp, created)

    def _update(self, folder, entries, revision, window=None):
        data = {'version': 1, 'scope': self._scope, 'recent': entries[:_MAX_RECENT]}
        self._publish(folder, _INDEX, data, revision, _INDEX_LIMIT, window)

    def _key(self, entry):
        # Stable after MRU eviction; never use an incoming ID or path as a filename.
        identity = [self._scope, entry['path'], entry['identity']]
        return hashlib.sha256(_encode(identity, _INDEX_LIMIT)).hexdigest()[:32]

    def recent(self) -> list[dict]:
        with self._access() as folder:
            entries, _ = _catalog(folder, self._scope)
            self._check()
            return [{'id': entry['id'], 'name': Path(entry['path']).name, 'path': entry['path'],
                     'slots': list(range(1, len(entry['locks']) + 1))} for entry in entries]

    def _window_entry(self, folder, entries, window, *, saving=False):
        # Another window can re-add this exact project under a new ID after
        # eviction. Only a save may recreate a row that's still missing.
        entry = _take_entry(entries, str(window.project.root), window.identity, window.opaque_id)
        if not saving and not entry['locks']:
            raise ProjectError(_MISSING)
        if (any(e['id'] == window.opaque_id for e in entries) or self._verify_slots(folder, entry) != window.key
                or window.slot > len(entry['locks'])):
            raise ProjectError(_CHANGED)
        window.check(folder)
        self._check()
        window.opaque_id = entry['id']
        return entry

    def window_key(self) -> str:
        """Only forward the current ID for the verified lease, never a path match."""
        with self._access() as folder:
            window = self._window
            if not window:
                raise ProjectError(_MISSING)
            entries, _ = _catalog(folder, self._scope)
            return self._window_entry(folder, entries, window)['id']

    def resolve(self, id: str) -> Project:
        with self._access() as folder:
            entries, _ = _catalog(folder, self._scope)
            return self._project(folder, _lookup(entries, id))

    def reopen(self, key: str | None = None) -> tuple[Project, dict] | None:
        """Select and claim from one catalog revision. A keyed launch is a new window."""
        with self._access() as folder:
            if self._window:
                raise ProjectError(_BUSY)
            entries, revision = _catalog(folder, self._scope)
            resume = key in (None, '')
            if not resume:
                entry = _lookup(entries, key)
            elif entries:
                entry = next((e for e in entries if 'resume' in e), entries[0])
            else:
                self._check()
                return None
            project = self._project(folder, entry)
            entries.remove(entry)
            return project, self._open(folder, project, entry, entries, revision, None, resume)

    def _project(self, folder, entry):
        self._verify_slots(folder, entry)
        project = Project(entry['path'])
        if _root(project) != entry['identity']:
            raise ProjectError(_CHANGED)
        self._check()
        return project

    def _verify_slots(self, folder, entry):
        # Even a well-formed MRU row must point to the original slot files.
        # Compute their names from the profile, chosen path and root identity.
        key = self._key(entry)
        locks = entry['locks']
        # Recover the same contiguous slots after a project rolls off the MRU.
        for n in range(1, _MAX_SLOTS + 1):
            lock = _revision(folder, f'{key}.{n}.lock')
            if n <= len(locks):
                if not lock or list(lock[:2]) != locks[n - 1]:
                    raise ProjectError(_CHANGED)
            elif lock:
                locks.append(list(lock[:2]))
            else:
                break
        return key

    def _claim(self, folder, entry, slot, resume):
        key = self._verify_slots(folder, entry)
        locks = entry['locks']
        numbers = list(range(1, min(len(locks) + 1, _MAX_SLOTS) + 1))
        # Startup prefers the last save, but only lock contention permits
        # fallback. An explicit numbered open must never change slots.
        if resume and slot is None and 'resume' in entry:
            numbers.remove(entry['resume'])
            numbers.insert(0, entry['resume'])
        for n in numbers:
            if slot is not None and n != slot:
                continue
            lease = _lock(folder, f'{key}.{n}.lock')
            if lease:
                if n > len(locks):
                    locks.append(list(_identity(os.fstat(lease.fileno()))))
                return key, n, lease
        raise ProjectError(_BUSY)

    def open(self, project: Project, slot: int | None = None, *, resume=False) -> dict:
        with self._access() as folder:
            if self._window or (slot is not None and (type(slot) is not int or not 1 <= slot <= _MAX_SLOTS)):
                raise ProjectError(_BUSY)
            identity = _root(project)
            path = str(project.root)
            check_private_text(path)
            entries, revision = _catalog(folder, self._scope)
            entry = _take_entry(entries, path, identity)
            return self._open(folder, project, entry, entries, revision, slot, resume)

    def _open(self, folder, project, entry, entries, revision, slot, resume):
        key, number, lease = self._claim(folder, entry, slot, resume)
        try:
            window = _Window(project, entry['identity'], entry['id'], key, number, lease, None)
            raw, window.revision = _read(folder, window.name + '.json', _LIMIT)
            snapshot = {}
            if raw is not None:
                data = _decode(raw)
                if (data.keys() != {'window', 'snapshot'} or data['window'] != window.name
                        or not isinstance(data['snapshot'], dict)):
                    raise ProjectError(_BAD)
                _encode(data, _LIMIT)  # Reject non-finite numbers and unpaired surrogates on disk too.
                snapshot = data['snapshot']
            self._update(folder, [entry, *entries], revision, window)
            self._window = window
            return snapshot
        except BaseException:
            lease.close()
            raise

    def save(self, snapshot: dict):
        with self._access() as folder:
            window = self._window
            if not window or not isinstance(snapshot, dict):
                raise ProjectError(_BAD)
            entries, revision = _catalog(folder, self._scope)
            entry = self._window_entry(folder, entries, window, saving=True)
            value = {'window': window.name, 'snapshot': snapshot}
            window.revision = self._publish(folder, window.name + '.json', value, window.revision, _LIMIT, window)
            # Publish the hint only after snapshot read-back, under the same
            # catalog lock. Forgetting or evicting that row drops it too.
            if entry.get('resume') != window.slot:
                for row in entries:
                    row.pop('resume', None)
                entry['resume'] = window.slot
                self._update(folder, [entry, *entries], revision, window)

    def forget(self, id: str):
        """Only target this profile's known files. No project access is needed."""
        with self._access() as folder:
            entries, revision = _catalog(folder, self._scope)
            entry = _lookup(entries, id)
            key = self._verify_slots(folder, entry)
            files = {}
            with ExitStack() as leases:
                for n, identity in enumerate(entry['locks'], 1):
                    name = f'{key}.{n}'
                    lock = name + '.lock'
                    version = _revision(folder, lock)
                    if not version or list(version[:2]) != identity:
                        raise ProjectError(_CHANGED)
                    lease = _lock(folder, lock)
                    if not lease:
                        raise ProjectError(_BUSY)
                    leases.enter_context(lease)
                    files[lock] = version
                    for suffix in ('.json', '.phone', '.phone-key'):
                        files[name + suffix] = _revision(folder, name + suffix)
                # A failed catalog commit must leave all snapshots intact.
                entries.remove(entry)
                self._update(folder, entries, revision)
            # The catalog lock still prevents any new claim. Windows requires
            # closing the slot handles before removing their files.
            self._check()
            for name, version in reversed(files.items()):
                if version is not None:
                    if _revision(folder, name) != version:
                        raise ProjectError(_CHANGED)
                    os.unlink(folder.child(name), dir_fd=folder.fd)
