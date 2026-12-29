"""Keep profile-wide changes from invalidating a running worker in another window."""
from contextlib import contextmanager, ExitStack
import errno
import os

from . import workspace_store as files
from .project import ProjectError


BUSY = 'Finish or stop the active worker chain in this profile before changing settings.'


def _lock(stream, changing):
    if os.name != 'nt':
        import fcntl
        mode = fcntl.LOCK_EX if changing else fcntl.LOCK_SH
        fcntl.flock(stream, mode | fcntl.LOCK_NB)
        return
    # As with the Windows installer lease, a reader holds one byte and an
    # exclusive writer needs the entire range. Closing releases either lock.
    import msvcrt
    slots = 256
    for slot in range(1 if changing else slots):
        stream.seek(slot)
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, slots if changing else 1)
            return
        except OSError as error:
            if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
    raise BlockingIOError


@contextmanager
def profile_access(*, changing=False):
    """Share across chains, exclude saves. Never hold the catalog lock during a turn or sign-in."""
    area = files.WorkspaceStore()
    area._path = area._path.with_name('workers')
    with ExitStack() as held:
        with area._access() as folder:
            lock = held.enter_context(files._file(folder, 'profile.lock', create=True))
            try:
                _lock(lock, changing)
            except OSError:
                raise ProjectError(BUSY if changing else 'Profile settings are being changed. Try again.') from None
            files._check_lock(folder, 'profile.lock', lock)
            if changing:
                # A launcher can exit before its child acquires a shared lock.
                # Check durable reservations while we still hold the catalog.
                from .worker_store import check_reservations
                check_reservations(area, folder)
        yield
