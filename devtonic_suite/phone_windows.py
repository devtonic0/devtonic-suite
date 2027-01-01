"""Route a linked phone to other *open* windows of the same local profile.

There is no listening port or general Studio RPC. Each window owns a short-lived
mailbox in the profile's private area. Only the already authenticated desktop
writes requests, never the WebView. A live OS lease, not a file's existence or a
PID, authorizes one delivery. Closing the source link drops its pending lease.
As with saved links, processes running as the same OS user are trusted.
"""
from contextlib import contextmanager, suppress
import os
import re
from secrets import token_hex
from threading import Event, Thread
from time import monotonic, monotonic_ns

from . import workspace_store as files
from .phone_actions import _text
from .phone_link import _valid_action
from .project import ProjectError
from .worker_queue import MissingQueueSelector


_LIMIT = 420_000
_STALE = 'This window is no longer available. Refresh the workspace list.'
_BUSY = 'Workspace busy. Check its status before trying again.'
_WORK = ('workerStart', 'workerQueue', 'work')


def _id(value):
    return isinstance(value, str) and re.fullmatch('[a-f0-9]{32}', value) is not None


def _held(folder, name):
    if files._revision(folder, name) is None:
        return False
    lock = files._lock(folder, name)
    if lock is None:
        return True
    lock.close()
    return False


def _remove(folder, name):
    if files._revision(folder, name) is not None:
        os.unlink(folder.child(name), dir_fd=folder.fd)


def _clear_mailbox(folder, target):
    # Leave the receiver's wake-up file until last so it can finish an interrupted cleanup.
    _remove(folder, target + '.out')
    _remove(folder, target + '.in')


def _message(folder, path, cipher):
    raw, revision = files._read(folder, path, _LIMIT)
    if raw is None:
        return None, None
    from cryptography.fernet import InvalidToken
    try:
        return files._decode(cipher.decrypt(files._decode(raw)['sealed'].encode('ascii'))), revision
    except (InvalidToken, KeyError, AttributeError, UnicodeError):
        raise ValueError(_STALE) from None


def _seal(cipher, data):
    return {'sealed': cipher.encrypt(bytes(files._encode(data, 300_000))).decode('ascii')}


class WindowRequest:
    """A single targeted handoff. Check again *after* any slow preflight."""
    def __init__(self, bus, request, revision):
        self.bus = bus
        self.work = request['work'] is True
        # Per delivery, never a cached capability of the receiving window.
        self.worker_titles = request.get('workerTitles') is True
        self.channel = request['channel']
        self.source = request['source']
        self.call = request['call']
        self.expires = request['expires']
        self.revision = revision

    def _retire_if_stale(self, folder):
        if (monotonic_ns() < self.expires and _held(folder, self.source + '.lock')
                and _held(folder, self.call + '.call')):
            return False
        # The mailbox gate binds the reply to this exact request revision.
        if files._revision(folder, self.bus.id + '.in') == self.revision:
            _clear_mailbox(folder, self.bus.id)
        return True

    @contextmanager
    def admission(self, current):
        # The workspace worker can release the saved slot before the GUI sees
        # the new epoch. Don't hold its catalog lock across a mutation or save.
        with self.bus.record._access():
            pass
        with self.delivery(current):
            yield

    @contextmanager
    def delivery(self, current):
        with self.bus.area._access() as folder:
            if (self.bus.done.is_set() or not current()
                    or files._revision(folder, self.bus.id + '.in') != self.revision
                    or self._retire_if_stale(folder)):
                raise ValueError(_STALE)
            yield folder


class WindowBus:
    """One registration per open saved workspace, retired on every project change."""
    def __init__(self, record, receive):
        from cryptography.fernet import Fernet
        record.check_identity()
        self.record = record
        self.receive = receive
        self.id = token_hex(16)
        self.done = Event()
        self.area = files.WorkspaceStore()
        self.area._path = self.area._path.with_name('phone-windows')
        self.clients = {}
        self.row = dict(id=self.id, project=_text(record.window.project.root.name, 128), slot=record.window.slot)
        key = Fernet.generate_key()
        self.cipher = Fernet(key)
        with self.area._access() as folder:
            self._list(folder)  # Also retire records left by a process that died.
            self.lease = files._lock(folder, self.id + '.lock')
            if not self.lease:
                raise ProjectError(_BUSY)
            try:
                self.area._publish(folder, self.id + '.live', dict(self.row, key=key.decode('ascii')), None, 2048)
            except Exception:
                self.lease.close()
                raise
        Thread(target=self._serve, name='phone-window', daemon=True).start()

    def close(self):
        if self.done.is_set():
            return
        self.done.set()
        self.lease.close()
        with suppress(OSError, ValueError):
            with self.area._access() as folder:
                self._discard(folder, self.id)

    @staticmethod
    def _discard(folder, target):
        _clear_mailbox(folder, target)
        _remove(folder, target + '.live')
        _remove(folder, target + '.lock')

    def _list(self, folder):
        rows = []
        for name in os.listdir(folder.fd if folder.fd is not None else folder.path):
            if not _id(name[:-5]):
                continue
            target = name[:-5]
            if name.endswith('.call') or name.endswith('.lock'):
                if not _held(folder, name):
                    _remove(folder, name)
                continue
            if not name.endswith('.live'):
                continue
            if not _held(folder, target + '.lock'):
                self._discard(folder, target)
                continue
            raw, _ = files._read(folder, name, 2048)
            entry = files._decode(raw)
            if (entry.get('id') == target and isinstance(entry.get('project'), str)
                    and type(entry.get('slot')) is int and entry['slot'] > 0):
                rows.append(dict(id=target, project=_text(entry['project'], 128), slot=entry['slot']))
        return rows

    def windows(self):
        if self.done.is_set():
            raise ValueError(_STALE)
        with self.record._access():
            pass  # Revalidate the anchor's actual workspace, not just its profile.
        with self.area._access() as folder:
            rows = self._list(folder)
        if self.row not in rows:
            raise ValueError(_STALE)
        rows.remove(self.row)
        return [self.row, *sorted(rows, key=lambda r: (r['project'].casefold(), r['slot'], r['id']))[:31]]

    def forward(self, link, current, target, name, args):
        from cryptography.fernet import Fernet
        if (link.windows is not True or not _id(target) or target == self.id or name == 'unlink'
                or not _valid_action(name, args) or 'window' in args or name in _WORK and link.work is not True):
            raise ValueError(_STALE)
        deadline = monotonic() + 7
        call = token_hex(16)
        lease = revision = None
        try:
            with link.admission(current), self.area._access() as folder:
                if self.done.is_set() or not _held(folder, target + '.lock'):
                    raise ValueError(_STALE)
                raw, _ = files._read(folder, target + '.live', 2048)
                cipher = Fernet(files._decode(raw)['key'].encode('ascii'))
                previous, _ = _message(folder, target + '.in', cipher)
                if previous and _id(previous.get('call')) and _held(folder, previous['call'] + '.call'):
                    raise ValueError(_BUSY)
                _clear_mailbox(folder, target)
                lease = files._lock(folder, call + '.call')
                if not lease:
                    raise ValueError(_BUSY)
                link.window_lease = lease
                request = dict(source=self.id, target=target, channel=link.window_channel, call=call,
                               name=name, args=args, work=link.work is True, workerTitles=link.worker_titles is True,
                               expires=int(deadline * 1_000_000_000))
                revision = self.area._publish(folder, target + '.in', _seal(cipher, request), None, _LIMIT)
            while monotonic() < deadline and not self.done.wait(.04):
                if lease.closed or not current():
                    raise ValueError(_STALE)
                if (self.area._path / (target + '.out')).exists():
                    with self.area._access() as folder:
                        reply, _ = _message(folder, target + '.out', cipher)
                    if not reply or reply.get('call') != call:
                        raise ValueError(_BUSY)
                    if name == 'workerQueue' and reply.get('data') == 'missing_queue':
                        raise MissingQueueSelector()
                    if not isinstance(reply.get('data'), dict):
                        raise ValueError(_BUSY)
                    return reply['data']
            raise ValueError(_BUSY)
        finally:
            if lease:
                lease.close()
                with suppress(OSError, ValueError):
                    with self.area._access() as folder:
                        if revision and files._revision(folder, target + '.in') == revision:
                            _clear_mailbox(folder, target)
                        _remove(folder, call + '.call')

    def _serve(self):
        incoming = self.id + '.in'
        last = None
        while not self.done.wait(.12):
            try:
                if not (self.area._path / incoming).exists():
                    continue
                with self.area._access() as folder:
                    # Recheck the sender even after delivery, without rereading the payload.
                    if last and files._revision(folder, incoming) == last.revision:
                        last._retire_if_stale(folder)
                        continue
                    item, revision = _message(folder, incoming, self.cipher)
                    if (not item or item.get('target') != self.id or not _id(item.get('source'))
                            or not _id(item.get('channel')) or not _id(item.get('call'))
                            or type(item.get('expires')) is not int or type(item.get('work')) is not bool):
                        continue
                    permit = WindowRequest(self, item, revision)
                    if permit._retire_if_stale(folder) or (last and last.call == permit.call):
                        continue
                last = permit
                name, args = item['name'], item['args']
                if (not _valid_action(name, args) or name == 'unlink' or 'window' in args
                        or name in _WORK and not item['work']):
                    continue
                try:
                    with permit.admission(lambda: True):
                        pass
                    data = self.receive(permit, name, args)
                except MissingQueueSelector:
                    data = 'missing_queue' if name == 'workerQueue' else None
                except Exception:
                    data = None  # Never forward local diagnostics or arbitrary exception text.
                with permit.delivery(lambda: True) as folder:
                    payload = _seal(self.cipher, dict(call=permit.call, data=data))
                    self.area._publish(folder, self.id + '.out', payload, None, _LIMIT)
            except (KeyError, ValueError, OSError, TypeError, RecursionError):
                continue  # Closing, cancellation or a replaced profile invalidates the request.
