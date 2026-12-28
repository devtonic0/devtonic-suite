"""Hand verified upgrades to installed OS helpers after the last Suite window closes."""
import hashlib
import os
from pathlib import Path
import subprocess
import sys

from . import home
from .project import ProjectError


class _Bundle:
    """A directory descriptor can be inherited by the installer but not read as a file."""
    def __init__(self, root):
        self.fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)

    def fileno(self):
        return self.fd

    def close(self):
        os.close(self.fd)


class _Lease:
    def __init__(self):
        self.file = None
        self.slot = None

    def join(self, root):
        if os.name != 'nt':
            # The same /opt directory or Mac bundle can be in use by several
            # OS accounts. Never replace it based on one user's profile lock.
            import fcntl
            self.file = _Bundle(root)
            fcntl.flock(self.file, fcntl.LOCK_SH | fcntl.LOCK_NB)
            if not os.path.samestat(root.lstat(), os.fstat(self.file.fileno())):
                raise OSError('Installation changed')
            return
        # Windows Setup installs per user. Hold one byte per window so the
        # final window can claim the complete range without blocking shutdown.
        import msvcrt
        lock = Path.home() / '.devtonic' / 'windows.lock'
        home._check(lock.parent, directory=True)
        try:
            home._check(lock)
        except FileNotFoundError:
            try:
                lock.touch(mode=0o600, exist_ok=False)
            except FileExistsError:
                pass  # Another window won first launch. Check its file below.
        home._check(lock)
        self.file = lock.open('r+b', buffering=0)
        if not os.path.samestat(lock.lstat(), os.fstat(self.file.fileno())):
            raise OSError('Window lease changed')
        for slot in range(256):
            self.file.seek(slot)
            try:
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                continue
            self.slot = slot
            return
        raise OSError('No available window lease')

    def last(self):
        if self.file is None:
            return False
        try:
            if os.name == 'nt':
                import msvcrt
                self.file.seek(self.slot)
                msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1)
                self.file.seek(0)
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 256)
            else:
                import fcntl
                fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def close(self):
        if self.file is not None:
            self.file.close()
            self.file = None


def register(root):
    """Keep new windows out of an in-progress installation."""
    lease = _Lease()
    try:
        lease.join(root)
    except (ProjectError, OSError):
        lease.close()
    return lease


def command(platform, root, file, digest, current, feed):
    args = [str(os.getpid()), str(file), digest, current]
    if platform == 'linux':
        args.append(feed)
    if platform == 'win32':
        windows = Path(os.environ.get('SYSTEMROOT', 'C:\\Windows'))
        return [str(windows / 'System32/WindowsPowerShell/v1.0/powershell.exe'),
                '-NoLogo', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'RemoteSigned',
                '-File', str(root / 'install-update.ps1'), *args]
    return ['/bin/sh', str(root / 'install-update.sh'), *args]


def handoff(root, file, sha256, version, lease, current='', feed=''):
    """Never accept a path or command from the renderer. Leave failed updates for a later check."""
    if not lease or not lease.last():
        return False
    try:
        if not file.is_absolute() or not root.is_absolute():
            return False
        home._check(file)
        with file.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != sha256:
                return False
        if sys.platform == 'linux' and root != Path('/opt/devtonic-suite'):
            return False
        # Keep the flock on stdin for the lifetime of the shell. The Mac helper
        # reserves fd 3 for the old bundle, which could otherwise drop our lease.
        options = {'start_new_session': True, 'stdin': lease.file}
        if os.name == 'nt':
            options = {'stdin': subprocess.DEVNULL,
                       'creationflags': subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
        env = {k: v for k, v in os.environ.items() if k.upper() in home._KEEP and k != 'LD_LIBRARY_PATH'}
        subprocess.Popen(command(sys.platform, root, file, sha256, current, feed), cwd=file.parent,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         env=env, close_fds=True, **options)
        return True
    except (ProjectError, OSError, ValueError):
        return False
