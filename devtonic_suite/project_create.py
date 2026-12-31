"""Reserve one new project folder below an explicitly selected native directory."""
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
import os
from pathlib import Path
import secrets
import stat
import sys
from threading import Event, Lock

from .project import MISSION_FILE, Project, ProjectError, _Folder, _allowed, _identity, _link, _safe, valid_root


_INVALID = 'Choose a trusted local parent folder, not a system, private or linked folder.'
_CHANGED = 'The selected folder changed. Choose the parent folder again.'


def _valid_name(name):
    # Validate the raw component, before Path can collapse a dot or trailing separator.
    return (isinstance(name, str) and len(name) <= 255 and _allowed(name)
            and len(name.encode('utf-8')) <= 255)


def valid_args(args):
    return isinstance(args, dict) and args.keys() == {'name'} and _valid_name(args['name'])


class SwitchGuard:
    """Order GUI edits against the worker's final decision, never against disk I/O."""
    def __init__(self):
        self.cancelled = Event()
        self._lock = Lock()
        self._committed = False

    def cancel(self):
        with self._lock:
            if self._committed:
                return False
            self.cancelled.set()
            return True

    def check(self, *, commit=False):
        with self._lock:
            if self.cancelled.is_set():
                raise ProjectError('The workspace changed. Please try again.')
            if commit:
                self._committed = True


@dataclass(frozen=True)
class Destination:
    root: Path
    parent_id: tuple
    guard: SwitchGuard = field(compare=False, repr=False)

    def check_parent(self):
        if select(self.root.parent, self.root.name, guard=self.guard) != self:
            raise ProjectError(_CHANGED)


def select(parent, name, *, guard=None):
    """Bind the picker's selection before queueing. Never list or open home as a project."""
    if not _valid_name(name):
        raise ProjectError('Enter a single, non-private folder name.')
    root, home = parent / name, Path.home()
    if not parent.name or not valid_root(root, home) or (parent != home and not valid_root(parent, home)):
        raise ProjectError(_INVALID)
    # Match Project's launch exclusions even when the new path doesn't exist yet.
    for key in ('HERMES_HOME', 'DEVTONIC_SUITE_EXCLUDE'):
        excluded = os.getenv(key)
        if excluded and (root / MISSION_FILE).is_relative_to(os.path.abspath(excluded)):
            raise ProjectError(_INVALID)
    try:
        for path in reversed((parent, *parent.parents)):
            info = path.lstat()
            if _link(info) or not stat.S_ISDIR(info.st_mode):
                raise ProjectError(_INVALID)
        if not _safe(info, info.st_dev) or not info.st_ino:
            raise ProjectError(_INVALID)
        return Destination(root, _identity(info), guard or SwitchGuard())
    except OSError:
        raise ProjectError(_INVALID) from None


@contextmanager
def _parent(target):
    path = target.root.parent
    fd = None
    try:
        if os.name == 'posix':
            for part in path.parts:
                new = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                if fd is not None:
                    os.close(fd)
                fd = new
            if _identity(os.fstat(fd)) != target.parent_id:
                raise ProjectError(_CHANGED)
        # Windows has no directory fd: repeat the full reparse/identity check.
        target.check_parent()
        yield _Folder(path, fd)
    except OSError:
        raise ProjectError('Could not create the project. Check folder permissions and try again.') from None
    finally:
        if fd is not None:
            os.close(fd)


def _windows_stage(path):
    import _winapi
    import msvcrt
    from .workspace_store import _windows_mkdir

    _windows_mkdir(path)  # Protected owner-only DACL, including on older Python versions.
    # Share delete so our rename can proceed. Open the directory itself, not a reparse target.
    share, directory, no_follow = 7, 0x02000000, 0x00200000
    handle = _winapi.CreateFile(str(path), _winapi.GENERIC_READ, share, _winapi.NULL,
                                _winapi.OPEN_EXISTING, directory | no_follow, _winapi.NULL)
    try:
        return msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_NOINHERIT)
    except BaseException:
        _winapi.CloseHandle(handle)
        raise


@contextmanager
def _stage(target, parent, name):
    target.guard.check()
    if os.name == 'nt':
        fd = _windows_stage(parent.child(name))
    else:
        os.mkdir(name, 0o700, dir_fd=parent.fd)
        fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent.fd)
    try:
        yield fd, os.fstat(fd)
    finally:
        os.close(fd)


def _publish(parent, stage, name):
    """Never use POSIX rename: it can silently replace an empty directory."""
    if os.name == 'nt':
        os.rename(parent.child(stage), parent.child(name))
        return
    try:
        import ctypes as c
        libc = c.CDLL(None, use_errno=True)
        if sys.platform == 'linux':
            rename, flag = libc.renameat2, 1  # RENAME_NOREPLACE
        elif sys.platform == 'darwin':
            rename, flag = libc.renameatx_np, 4  # RENAME_EXCL
        else:
            raise NotImplementedError
    except (AttributeError, ImportError, NotImplementedError, OSError):
        raise ProjectError('Cannot create a folder without replacement on this system.') from None
    rename.argtypes = [c.c_int, c.c_char_p, c.c_int, c.c_char_p, c.c_uint]
    rename.restype = c.c_int
    if rename(parent.fd, os.fsencode(stage), parent.fd, os.fsencode(name), flag):
        error = c.get_errno()
        raise OSError(error, os.strerror(error))


@contextmanager
def new_folder(target):
    """Pin a private directory before its requested name is ever visible."""
    name = '.suite-' + secrets.token_hex(16)
    with _parent(target) as parent, _stage(target, parent, name) as (fd, created):
        # Inherited setgid controls group inheritance, not group access. Keep
        # that bit stable while still requiring owner-only rwx at every check.
        mode = 0o700 | (created.st_mode & stat.S_ISGID)

        def check_name():
            if os.name == 'nt':
                from .workspace_store import _windows_acl
                _windows_acl(fd)
            current = parent.stat(name)
            if (not created.st_ino or not os.path.samestat(created, current)
                    or not stat.S_ISDIR(current.st_mode) or not _safe(current, target.parent_id[0])
                    or os.name == 'posix' and (current.st_uid != os.geteuid() or stat.S_IMODE(current.st_mode) != mode)):
                raise ProjectError(_CHANGED)

        def check(*, empty=False, commit=False):
            if empty:
                target.check_parent()
                check_name()
                if os.listdir(fd if parent.fd is not None else parent.child(name)):
                    raise ProjectError(_CHANGED)
            # A directory listing can block; recheck the name after it returns.
            target.check_parent()
            check_name()
            target.guard.check(commit=commit)

        try:
            check(empty=True)
            try:
                _publish(parent, name, target.root.name)
            except FileExistsError:
                raise ProjectError('A file or folder with that name already exists. Choose a new name.') from None
            name = target.root.name
            check(empty=True)
            project = Project(target.root)
            if project.identity != _identity(created):
                raise ProjectError(_CHANGED)
            with project._folder(Path()):
                yield project, check
        except Exception:
            # Never recurse, remove a config, or clean up a replacement directory.
            with suppress(OSError, ProjectError):
                if parent.fd is None:
                    target.check_parent()
                check_name()
                os.rmdir(parent.child(name), dir_fd=parent.fd)
            raise
