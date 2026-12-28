"""Hand verified upgrades to installed OS helpers after the last Suite window closes."""
import hashlib
import os
from pathlib import Path
import subprocess
import sys

from . import home
from .project import ProjectError


class _Lease:
    def __init__(self):
        self.file = None
        self.slot = None

    def join(self):
        lock = Path.home() / '.devtonic' / 'windows.lock'
        home._check(lock.parent, directory=True)
        try:
            home._check(lock)
        except FileNotFoundError:
            lock.touch(mode=0o600, exist_ok=False)
        home._check(lock)
        self.file = lock.open('r+b', buffering=0)
        if not os.path.samestat(lock.lstat(), os.fstat(self.file.fileno())):
            raise OSError('Window lease changed')
        if os.name == 'nt':
            # msvcrt only offers exclusive byte ranges. Each process holds one
            # byte; the last to quit can claim the entire range without waiting.
            import msvcrt
            for slot in range(256):
                self.file.seek(slot)
                try:
                    msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError:
                    continue
                self.slot = slot
                return
            raise OSError('No available window lease')
        import fcntl
        fcntl.flock(self.file, fcntl.LOCK_SH | fcntl.LOCK_NB)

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
        lease.join()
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
