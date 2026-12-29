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
        self._ranges = []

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
                # Never unlock our own slot. A failed Restart leaves this
                # editor running and still visible to every other window.
                for start, length in ((0, self.slot), (self.slot + 1, 255 - self.slot)):
                    if length:
                        self.file.seek(start)
                        msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, length)
                        self._ranges.append((start, length))
            else:
                import fcntl
                # flock upgrades can drop LOCK_SH even on failure. Serialize
                # conversions across accounts on this installation's module
                # so another upgrader cannot slip in before we rejoin.
                with open(__file__, 'rb') as gate:
                    fcntl.flock(gate, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    try:
                        fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except OSError:
                        fcntl.flock(self.file, fcntl.LOCK_SH)
                        return False
            return True
        except OSError:
            if self._ranges:
                self.restore()
            return False

    def restore(self):
        """Undo an exclusive reservation if a live window cannot hand off."""
        if os.name == 'nt':
            import msvcrt
            while self._ranges:
                start, length = self._ranges[-1]
                self.file.seek(start)
                msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, length)
                self._ranges.pop()
        else:
            import fcntl
            with open(__file__, 'rb') as gate:
                fcntl.flock(gate, fcntl.LOCK_EX)
                fcntl.flock(self.file, fcntl.LOCK_SH)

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


def command(platform, root, file, digest, current, feed, *, restart_version=None):
    args = [str(os.getpid()), str(file), digest, current]
    if platform == 'linux':
        args.append(feed)
    if restart_version:
        args.append(restart_version)
    if platform == 'win32':
        windows = Path(os.environ.get('SYSTEMROOT', 'C:\\Windows'))
        return [str(windows / 'System32/WindowsPowerShell/v1.0/powershell.exe'),
                '-NoLogo', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'RemoteSigned',
                '-File', str(root / 'install-update.ps1'), *args]
    return ['/bin/sh', str(root / 'install-update.sh'), *args]


def handoff(root, file, sha256, version, lease, current='', feed='', *, restart=False, claim=None):
    """Never accept a path or command from the renderer. Leave failed updates for a later check."""
    if not lease or not lease.last():
        if restart:
            raise ProjectError('Close all other Suite windows and try Restart again.')
        return False
    started = False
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
        if restart:
            lock = Path.home() / '.devtonic' / 'windows.lock' if os.name == 'nt' else root
            if not os.path.samestat(lock.lstat(), os.fstat(lease.file.fileno())):
                return False
            home._check(root / ('install-update.ps1' if os.name == 'nt' else 'install-update.sh'))
            env['DEVTONIC_SUITE_PROFILE'] = home.current_profile()
            # Preserve the exclusion, not the runtime or its credentials. This
            # path may be a non-hidden directory inside a remembered project.
            if home._EXCLUDE in os.environ:
                env[home._EXCLUDE] = os.environ[home._EXCLUDE]
            if sys.platform == 'linux' and 'XDG_RUNTIME_DIR' in os.environ:
                env['XDG_RUNTIME_DIR'] = os.environ['XDG_RUNTIME_DIR']
        args = command(sys.platform, root, file, sha256, current, feed, restart_version=version if restart else None)
        # Record a single attempted installation under the final lease, even
        # if the OS subsequently refuses to start the helper.
        if claim is not None and not claim():
            return False
        subprocess.Popen(args, cwd=file.parent,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         env=env, close_fds=True, **options)
        started = True
        return True
    except (ProjectError, OSError, ValueError):
        return False
    finally:
        if restart and not started:
            try:
                lease.restore()
            except OSError:
                raise ProjectError('Could not release the update lock. Save your work and reopen Suite.') from None
