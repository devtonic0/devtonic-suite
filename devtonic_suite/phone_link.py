"""One outbound phone transport per Suite window and workspace epoch.

Keep the invitation private. Someone with a copy and a recording of the pairing
exchange can recover the session key. Only the native owner may display it.
"""
from collections.abc import Callable
from contextlib import contextmanager
from ipaddress import ip_address
import json
import logging
import re
import secrets
import ssl
from threading import Event, Lock, Thread
from time import monotonic, time
from urllib.parse import urlsplit


_MAX_FRAME = 524288
_MAX_IDS = 4096
_SKEW = 60
_FAILURE = 'Could not complete that action. Check the desktop.'
_PRIVATE_STAGES = 'Worker not started. Remove private data from the stages and try again.'
# Fixed v1 error, also understood by older companions that only display the message.
_NO_QUEUE = 'Queue not started. This project has no scripts/chain/queue.mjs. Use custom stages or recover in desktop Chat.'
WORKER_CONTROLS = {'workerStop': 'stop', 'workerPause': 'pause', 'workerResume': 'resume'}


def _valid_origin(origin, allow_loopback):
    # urlsplit alone strips whitespace, accepts empty delimiters and even
    # ignores some text following a bracketed IPv6 literal. Require a round trip.
    if not isinstance(origin, str) or not origin.isascii() or len(origin) > 270:
        return False
    try:
        parts = urlsplit(origin)
        host, port = parts.hostname, parts.port
    except ValueError:
        return False
    if not host or port == 0 or '%' in host:
        return False
    if parts.scheme == 'ws':
        return allow_loopback and port is not None and origin == f'ws://127.0.0.1:{port}'
    if not origin.startswith('wss://'):
        return False
    try:
        literal = ip_address(host)
    except ValueError:
        # Avoid numeric shorthand and octal / hexadecimal IPv4 interpretations
        # that differ between desktop DNS and mobile URL parsers.
        if (len(host) > 253 or re.fullmatch(r'(?:[0-9]+|0x[0-9a-f]*)', host.split('.')[-1])
                or not all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label)
                           for label in host.split('.'))):
            return False
    else:
        if literal.version == 6:
            host = f'[{host}]'
    return origin.lower() == 'wss://' + host + (f':{port}' if port else '')


def _connect(url):
    # Optional in a source checkout or wheel. Don't issue a QR if either
    # dependency is missing. The synchronous client does not follow redirects.
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: F401
    from websockets.sync.client import connect

    logger = logging.Logger('phone-link')
    logger.disabled = True  # Even DEBUG-level protocol logs would include the room.
    context = None
    if url.startswith('wss:'):
        # Certificate and hostname verification, without SSLKEYLOGFILE output.
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        try:
            import certifi  # The standalone Suite ships this CA bundle for updates.
        except ImportError:
            context.load_default_certs()
        else:
            context.load_verify_locations(cafile=certifi.where())
    ws = connect(url, ssl=context, proxy=None, logger=logger, compression=None,
                 open_timeout=5, close_timeout=1, ping_interval=10, ping_timeout=5,
                 max_size=_MAX_FRAME, max_queue=4)
    # The sync client removes the TCP timeout after its handshake. Bound
    # sendall too, allowing time for keepalives on an otherwise idle link.
    ws.socket.settimeout(20)
    return ws


def _valid_action(name, args):
    # Dispatch and inter-window callers must still enforce both checks.
    return _valid_action_shape(name, args) and _allowed_content(name, args)


def _valid_action_shape(name, args):
    if not isinstance(name, str) or not isinstance(args, dict):
        return False
    if 'window' in args:
        if name == 'unlink' or not isinstance(args['window'], str) or not re.fullmatch('[0-9a-f]{32}', args['window']):
            return False
        args = args.copy()
        del args['window']
    if name in ('state', 'unlink'):
        return not args
    if name not in ('send', 'work', 'new', 'stop', 'select', 'workerStart', 'workerQueue') and name not in WORKER_CONTROLS:
        return False
    numbers = {'id', 'version', 'target'} if name == 'select' else {'id', 'version'}
    extra = {'text'} if name in ('send', 'work') else set()
    if name == 'workerStart':
        extra = {'steps'}
    if name in WORKER_CONTROLS:
        if not isinstance(args.get('run'), str) or not re.fullmatch('[0-9a-f]{32}', args['run']):
            return False
        extra = {'run'}
        if name != 'workerStop':
            numbers.add('revision')
    if args.keys() != numbers | extra:
        return False
    if not all(type(args[k]) is int and 0 <= args[k] < 2**53 for k in numbers):
        return False
    if name == 'workerStart':
        from .worker_store import valid_steps_shape
        return valid_steps_shape(args['steps'])
    if name in ('send', 'work'):
        text = args['text']
        if not isinstance(text, str) or len(text) > 8000 or not text.strip() or '\0' in text:
            return False
        try:
            text.encode('utf-8')
        except UnicodeError:
            return False
    return True


def _allowed_content(name, args):
    if name == 'workerStart':
        from .worker_store import check_step_content
        try:
            check_step_content(args['steps'])
        except ValueError:
            return False
    return True


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _invalid(_):
    raise ValueError


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


def _decode(frame, key, room):
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if (not isinstance(frame, str) or not 56 < len(frame) <= _MAX_FRAME
            or len(frame) % 2 or not re.fullmatch('[0-9a-f]+', frame)):
        return None
    raw = bytes.fromhex(frame)
    try:
        plain = AESGCM(key).decrypt(raw[:12], raw[12:], f'devtonic:1:{room}:phone'.encode())
        body = json.loads(plain.decode('utf-8'), object_pairs_hook=_unique,
                          parse_constant=_invalid, parse_float=_invalid)
    except (InvalidTag, ValueError, RecursionError):
        return None
    if (isinstance(body, dict) and type(body.get('at')) is int
            and isinstance(body.get('id'), str) and re.fullmatch('[0-9a-f]{32}', body['id'])):
        return body
    return None


def _encode(body, key, room):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    plain = _json(body).encode('utf-8')
    if 2 * (len(plain) + 28) > _MAX_FRAME:
        raise ValueError
    nonce = secrets.token_bytes(12)
    return (nonce + AESGCM(key).encrypt(nonce, plain, f'devtonic:1:{room}:desktop'.encode())).hex()


class PhoneLink:
    """Single-use. Callbacks run serially on a worker, never under the status lock.

    The host must also recheck this link's identity and workspace epoch when
    queued work reaches its owner. Only explicit ValueError messages are public,
    and never from a worker start (the exception could contain stage text).
    ``transport(url)`` and ``allow_loopback`` are for trusted test code only.
    """

    def __init__(self, origin: str, confirm: Callable[[str], bool], dispatch: Callable[[str, dict], object],
                 *, clock=time, transport=_connect, allow_loopback=False):
        if not _valid_origin(origin, allow_loopback):
            raise ValueError('Use a secure relay origin: wss://host[:port]')
        self._room = secrets.token_hex(16)
        self._url = f'{origin}/v1/{self._room}'
        self._confirm, self._dispatch = confirm, dispatch
        self._clock, self._transport = clock, transport
        self._lock = Lock()
        self._done = Event()
        self._started = False
        self._status = 'connecting'
        self._socket = None
        self._expires = 0
        self._deadline = 0
        self._key = None
        self._seen = {}
        self._last_request = 0
        self._record = None
        self._notice = None
        self._notice_sent = Event()
        # Set only by the native code-comparison sheet, never by the remote peer.
        self.controls = self.work = self.windows = False
        self._title_grant = None  # Session only; never persisted with the pairing.
        self.window_channel = secrets.token_hex(16)
        self.window_lease = None

    @classmethod
    def restore(cls, record, dispatch, **options):
        saved = record.load()
        if saved is None:
            return None
        url, key = saved
        origin, _, room = url.rpartition('/v1/')
        if not re.fullmatch('[0-9a-f]{32}', room) or not isinstance(key, bytes) or len(key) != 32:
            raise ValueError('Invalid saved phone link.')
        link = cls(origin, lambda _: False, dispatch, **options)
        link._room, link._url, link._key = room, url, key
        link._record = record
        link.controls = getattr(record, 'controls', False) is True
        link.work = getattr(record, 'work', False) is True
        link.windows = getattr(record, 'windows', False) is True
        link._status = 'reconnecting'
        return link

    def remember(self, record):
        # Never save an invitation or an unacknowledged key. The first state
        # reply waits at the desktop until the native panel commits the link.
        with self._lock:
            if self._status != 'linked' or not self._active() or self._record is not None:
                raise ValueError('Phone link not confirmed.')
            record.work, record.windows = self.work, self.windows
            record.save(self._url, self._key)
            self._record = record
            self.controls = True

    @property
    def worker_titles(self):
        return self.controls is True and self._title_grant is not None

    def set_worker_titles(self, enabled):
        with self._lock:
            if (self.controls is not True or self._status not in ('linked', 'reconnecting')
                    or not self._active() or type(enabled) is not bool):
                raise ValueError('Phone link ended.')
            self._title_grant = object() if enabled else None

    def start(self):
        with self._lock:
            if self._started or self._done.is_set():
                return
            self._started = True
        Thread(target=self._watch, name='phone-revoke', daemon=True).start()
        Thread(target=self._run, name='phone-link', daemon=True).start()

    def status(self) -> str:
        with self._lock:
            self._active()
            return self._status

    def invitation(self) -> str:
        with self._lock:
            if not self._active() or self._status != 'waiting':
                return ''
            return _json(dict(v=1, url=self._url, secret=self._key.hex(), expires=self._expires))

    def _forget(self):
        if self._record is not None:
            try:
                self._record.clear()
            except Exception:
                self._finish('unavailable')
                raise ValueError('Could not remove the saved phone link.') from None
            self._record = None

    def close(self, *, unlink=False):
        """Closing a workspace stops access. Only an explicit unlink forgets it."""
        with self._lock:
            # Invalidate a request still queued in a different desktop process.
            if self.window_lease is not None:
                self.window_lease.close()
            if unlink:
                self._forget()
                if self._status == 'linked':
                    try:
                        notice = dict(type='unlinked', id=secrets.token_hex(16), at=int(self._clock()))
                        self._notice = _encode(notice, self._key, self._room)
                    except Exception:
                        # Losing the notification must not leave a live session.
                        self._notice = None
            self._finish('closed')

    @contextmanager
    def admission(self, current):
        """Order the final local mutation against close, not slow preflight or saving."""
        with self._lock:
            if self._status != 'linked' or not self._active() or not current():
                raise ValueError('Phone link ended.')
            yield

    # _finish and _active are called with _lock held. No socket or GUI waits.
    def _finish(self, status):
        self._status = status
        self._title_grant = None
        self._key = None
        self._expires = 0
        self._seen.clear()
        self._done.set()

    def _active(self):
        if self._expires and (self._clock() >= self._expires or monotonic() >= self._deadline):
            self._finish('expired')
        return not self._done.is_set()

    def _watch(self):
        # A synchronous native confirmation or dispatch may still be waiting
        # on the GUI. Expire the invitation and close the socket independently.
        while not self._done.wait(None if self.status() == 'linked' else .25):
            pass
        with self._lock:
            ws, notice = self._socket, self._notice
        if ws is not None:
            if notice:
                try:
                    ws.send(notice)  # Best effort only; local revocation already succeeded.
                except Exception:
                    pass
                finally:
                    self._notice_sent.set()
            try:
                ws.close()
            except Exception:
                pass

    def _run(self):
        delay = .5
        while not self._done.is_set():
            try:
                with self._transport(self._url) as ws:
                    with self._lock:
                        if not self._active():
                            return
                        self._socket = ws
                        if self._key is None:
                            self._key = secrets.token_bytes(32)
                            self._expires = int(self._clock()) + 120
                            self._deadline = monotonic() + 120
                        self._status = 'waiting' if self._expires else 'linked'
                    delay = .5
                    while not self._done.is_set():
                        try:
                            frame = ws.recv(timeout=1)
                        except TimeoutError:
                            continue
                        self._receive(ws, frame)
                    # Exiting the transport context also closes the socket. Give
                    # the watchdog its send attempt first, off the GUI thread.
                    if self._notice is not None:
                        self._notice_sent.wait(timeout=1)
            except ImportError:
                with self._lock:
                    if self._active():
                        self._finish('unavailable' if self._record else 'offline')
                return
            except Exception:
                # Never log transport details, URLs, frames or exception text.
                pass
            with self._lock:
                self._socket = None
                if not self._active():
                    return
                if self._status == 'confirming':
                    # Even an ambiguous failure sending the key is terminal.
                    self._finish('closed')
                    return
                self._status = 'reconnecting' if self._key and not self._expires else 'offline'
            self._done.wait(delay)
            delay = min(8, delay * 2)

    def _receive(self, ws, frame):
        with self._lock:
            if not self._active():
                return
            body = _decode(frame, self._key, self._room)
            now = int(self._clock())
            if not body or abs(now - body['at']) > _SKEW:
                return
            if self._status == 'waiting':
                if (body.keys() != {'type', 'at', 'id', 'code'} or body['type'] != 'pair'
                        or not isinstance(body['code'], str) or not re.fullmatch('[0-9]{6}', body['code'])):
                    return
                self._status = 'confirming'
            elif (self._status not in ('confirming', 'linked')
                  or body.keys() != {'type', 'at', 'id', 'name', 'args'}
                  or body['type'] != 'request' or not _valid_action_shape(body['name'], body['args'])
                  or self._status == 'confirming' and body['name'] not in ('state', 'unlink')
                  or not self._admit(body['id'], now)):
                return
            elif self._status == 'confirming' and body['name'] == 'state':
                # The relay may have dropped the key handoff after the phone
                # left. Only a request under the new key completes pairing.
                self._expires = 0
                self._status = 'linked'
        if self._done.is_set():
            return
        if body['type'] == 'pair':
            self._pair(ws, body)
        else:
            self._request(ws, body)

    def _admit(self, request_id, now):
        # A clock rollback must not make a previously evicted frame fresh again.
        if now < self._last_request:
            return False
        self._last_request = now
        # A request 60 seconds ahead of us remains fresh for another 120s.
        # Keep the inclusive boundary, even across reconnects and failed writes.
        while self._seen:
            oldest = next(iter(self._seen))
            if self._seen[oldest] >= now - 2 * _SKEW:
                break
            del self._seen[oldest]
        if request_id in self._seen or len(self._seen) >= _MAX_IDS:
            return False
        self._seen[request_id] = now
        return True

    def _pair(self, ws, body):
        if self._confirm(body['code']) is not True:
            self.close()
            return
        with self._lock:
            if not self._active():
                return
            key = secrets.token_bytes(32)
            reply = dict(type='linked', at=int(self._clock()), id=body['id'], key=key.hex())
            frame = _encode(reply, self._key, self._room)
            self._key = key
        if not self._done.is_set():
            ws.send(frame)

    def _request(self, ws, body):
        grant = self._title_grant
        unlink = body['name'] == 'unlink'
        if unlink:
            # Never acknowledge revocation before deleting the durable copy.
            with self._lock:
                if not self._active():
                    return
                self._forget()
            payload = {'data': True}
        elif not _allowed_content(body['name'], body['args']):
            # The authenticated request ID is spent, but no work was dispatched.
            payload = {'error': _PRIVATE_STAGES, 'rejected': True}
        else:
            try:
                payload = {'data': self._dispatch(body['name'], body['args'])}
            except Exception as exc:
                from .worker_queue import MissingQueueSelector
                if body['name'] == 'workerQueue':
                    public = _NO_QUEUE if type(exc) is MissingQueueSelector else ''
                else:
                    public = str(exc) if type(exc) is ValueError and body['name'] != 'workerStart' else ''
                payload = {'error': public or _FAILURE}
        try:
            with self._lock:
                if not self._active():
                    return
                reply = dict(type='reply', at=int(self._clock()), id=body['id'])
                # The local worker or a different window may have been queued
                # while sharing was revoked. Recheck at final frame admission.
                data = payload.get('data')
                if isinstance(data, dict) and (not self.worker_titles or grant is not self._title_grant):
                    if 'workerTitles' in data:
                        data['workerTitles'] = False
                    for worker in data.get('workers') or ():
                        worker.pop('title', None)
                        worker.pop('stageTitle', None)
                        if 'checklist' in worker:
                            worker['checklist'].pop('current', None)
                try:
                    frame = _encode({**reply, **payload}, self._key, self._room)
                except (ValueError, TypeError, RecursionError, OverflowError):
                    frame = _encode({**reply, 'error': _FAILURE}, self._key, self._room)
            if not self._done.is_set():
                ws.send(frame)
        finally:
            if unlink:
                self.close()
