"""Desktop Google sign-in. Only the browser hand-off sees the authorization URL."""
from base64 import b64decode, b64encode, urlsafe_b64encode
from contextlib import closing, contextmanager
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import secrets
from socketserver import TCPServer
import stat
import sys
from threading import Lock, Thread
from time import monotonic
from urllib.parse import parse_qs, urlencode, urlsplit

from . import home, profile
from .preferences import _locked_profile
from .project import _version


GMAIL = 'gmail.googleapis.com'
CALENDAR = 'www.googleapis.com'
_OAUTH = 'oauth2.googleapis.com'
_SCOPES = {'https://www.googleapis.com/auth/' + scope for scope in
           ('gmail.readonly', 'gmail.send', 'calendar.events.owned')}
_LIMIT = 64 * 1024
_CHANGED = 'Google account changed. Reload before continuing.'
_STORAGE = 'Cannot use Google sign-in safely. Check the current Suite profile and its file permissions.'
_SIGN_IN = 'Google did not grant offline access. Disconnect if needed, then sign in and allow all three permissions.'


class GoogleError(Exception):
    """Only fixed public messages. Strip all private exception contexts at the bridge."""


class _Expired(GoogleError):
    pass


def check_cancel(cancel):
    if cancel.is_set():
        raise GoogleError('Google action cancelled.')


def _request(host, path, *, access=None, data=None, limit=_LIMIT):
    # No proxy, redirects, cookies, URL supplied by a file, or automatic retries.
    if host not in (GMAIL, CALENDAR, _OAUTH) or not path.startswith('/') or path.startswith('//'):
        raise ValueError
    headers = {'Accept': 'application/json'}
    if host == _OAUTH:
        headers['Content-Type'] = 'application/x-www-form-urlencoded'
        body = urlencode(data).encode('ascii')
    else:
        headers['Authorization'] = 'Bearer ' + access
        headers['Content-Type'] = 'application/json'
        body = json.dumps(data).encode('utf-8') if data is not None else None
    with closing(http.client.HTTPSConnection(host, timeout=15)) as connection:
        connection.request('POST' if body is not None else 'GET', path, body=body, headers=headers)
        response = connection.getresponse()
        if response.status == 401 or (host == _OAUTH and response.status == 400):
            raise _Expired('Google sign-in expired or was denied. Disconnect and sign in again.')
        if response.status == 403:
            raise GoogleError('Access denied. Check both Google APIs, test users and granted permissions.')
        if response.status == 429:
            raise GoogleError('Google rate limit reached. Wait before trying again.')
        if response.status != 200:
            raise GoogleError('Google could not complete the request. Check your connection and account.')
        raw = response.read(limit + 1)
    if len(raw) > limit:
        raise GoogleError('This Google response is too large to display in Suite.')
    result = json.loads(raw, object_pairs_hook=profile._unique)
    if not isinstance(result, dict) or 'error' in result:
        raise ValueError
    return result


def _browser_code(client_id, open_browser, cancel):
    verifier = secrets.token_urlsafe(48)
    challenge = urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
    state = secrets.token_urlsafe(32)
    result = Queue(maxsize=1)
    path = '/oauth/callback'

    class Callback(BaseHTTPRequestHandler):
        timeout = 2

        def log_message(self, *args):
            pass

        def send_error(self, code, *args, **kwargs):
            self.reply(400)

        def reply(self, status):
            self.send_response(status)
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('Content-Security-Policy', "default-src 'none'")
            self.end_headers()
            self.wfile.write(b'Return to Devtonic Suite to check your sign-in. You can close this tab.')

        def do_GET(self):
            target = urlsplit(self.path)
            params = parse_qs(target.query, keep_blank_values=True, max_num_fields=32)
            states, codes = params.get('state', []), params.get('code', [])
            if (target.scheme or target.netloc or target.fragment or target.path != path
                    or self.headers.get_all('Host') != [authority] or len(states) != 1
                    or not states[0].isascii() or not secrets.compare_digest(states[0], state)
                    or not result.empty() or cancel.is_set()):
                return self.reply(400)
            if 'error' in params:
                result.put_nowait(None)
                return self.reply(400)
            if len(codes) != 1 or not _opaque(codes[0]):
                return self.reply(400)
            result.put_nowait(codes[0])
            self.reply(200)

    with TCPServer(('127.0.0.1', 0), Callback) as server:
        server.handle_error = lambda *_: None  # No socketserver tracebacks of malformed input.
        authority = f'127.0.0.1:{server.server_address[1]}'
        redirect = 'http://' + authority + path
        params = urlencode({'client_id': client_id, 'redirect_uri': redirect, 'response_type': 'code',
                            'state': state, 'code_challenge': challenge, 'code_challenge_method': 'S256',
                            'scope': ' '.join(sorted(_SCOPES)), 'access_type': 'offline', 'prompt': 'consent'})
        thread = Thread(target=server.serve_forever, args=(.05,), daemon=True)
        thread.start()
        try:
            check_cancel(cancel)
            if open_browser('https://accounts.google.com/o/oauth2/v2/auth?' + params) is not True:
                raise GoogleError('Could not open the system browser. Check your default browser and try again.')
            deadline = monotonic() + 180
            while monotonic() < deadline:
                check_cancel(cancel)
                try:
                    code = result.get(timeout=.1)
                    break
                except Empty:
                    continue
            else:
                raise GoogleError('Google sign-in timed out. Start sign-in again.')
        finally:
            server.shutdown()
            thread.join()
    if not code:
        raise GoogleError('Google sign-in was declined. No account was connected.')
    return {'grant_type': 'authorization_code', 'redirect_uri': redirect, 'code': code, 'code_verifier': verifier}


def _opaque(value):
    return (isinstance(value, str) and 0 < len(value) <= 8192 and value.isascii()
            and value.isprintable() and ' ' not in value)


def _client(data):
    client_id, secret = data['client_id'], data['client_secret']
    if not re.fullmatch(r'[a-zA-Z0-9_-]{1,200}\.apps\.googleusercontent\.com', client_id) or not _opaque(secret):
        raise ValueError
    return {'client_id': client_id, 'client_secret': secret}


def _selected_client(path):
    try:
        if not isinstance(path, Path) or path.suffix.lower() != '.json':
            raise ValueError
        text, _ = profile._read(path, _LIMIT)
        data = json.loads(text, object_pairs_hook=profile._unique)
        if data.keys() != {'installed'}:
            raise ValueError
        return _client(data['installed'])
    except (AttributeError, KeyError, OSError, RecursionError, TypeError, ValueError):
        raise GoogleError('Choose the original Google Cloud Desktop app JSON download, not a web client or account file.')


def _email(value):
    if not isinstance(value, str) or len(value) > 254 or not re.fullmatch(r'[\w.+%-]+@[\w.-]+\.[\w-]+', value, re.ASCII):
        raise ValueError
    return value


def _exchange(client, grant, cancel):
    check_cancel(cancel)
    issued = monotonic()
    result = _request(_OAUTH, '/token', data=client | grant)
    check_cancel(cancel)
    access, expires = result.get('access_token'), result.get('expires_in')
    refresh = result.get('refresh_token', grant.get('refresh_token'))
    if (not _opaque(access) or not _opaque(refresh) or type(expires) is not int or not 0 < expires <= 86400
            or 'scope' in result and not _SCOPES.issubset(result['scope'].split())):
        raise GoogleError(_SIGN_IN)
    me = _request(GMAIL, '/gmail/v1/users/me/profile?fields=emailAddress', access=access)
    check_cancel(cancel)
    return client | {'email': _email(me['emailAddress']), 'refresh_token': refresh}, access, issued + expires - 60


def _dpapi(data, protect):
    """On Windows protect bytes for the current user *before* creating the staging file."""
    import ctypes as c
    from ctypes.wintypes import DWORD

    class Blob(c.Structure):
        _fields_ = [('size', DWORD), ('pointer', c.c_void_p)]
    buf = c.create_string_buffer(data)
    source, dest = Blob(len(data), c.addressof(buf)), Blob()
    api = c.windll.crypt32
    action = api.CryptProtectData if protect else api.CryptUnprotectData
    if not action(c.byref(source), None, None, None, None, 1, c.byref(dest)):
        raise ValueError
    try:
        return c.string_at(dest.pointer, dest.size)
    finally:
        c.windll.kernel32.LocalFree(c.c_void_p(dest.pointer))


def _private_fd(fd):
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError
    if os.name == 'posix':
        if stat.S_IMODE(info.st_mode) != 0o600 or info.st_uid != os.geteuid():
            raise ValueError
        if sys.platform == 'darwin':
            # POSIX modes alone don't cover inherited macOS extended ACLs.
            import ctypes as c
            import errno
            libc = c.CDLL(None, use_errno=True)
            libc.acl_get_fd_np.restype = c.c_void_p
            acl = libc.acl_get_fd_np(fd, 0x100)  # ACL_TYPE_EXTENDED
            if acl:
                libc.acl_free(c.c_void_p(acl))
                raise ValueError
            if c.get_errno() != errno.ENOENT:
                raise ValueError
        elif 'system.posix_acl_access' in os.listxattr(fd):
            raise ValueError
    return info


def _status(record):
    # Bind drafts to this sign-in and address, not to credentials or the file's inode.
    revision = ''
    if record:
        identity = f"{record['connection_id']}:{record['email']}"
        revision = hashlib.sha256(identity.encode('ascii')).hexdigest()[:24]
    return {'connected': bool(record), 'email': record.get('email', ''), 'revision': revision}


class GoogleAccount:
    """One window. Re-open the private record and check its revision on every dispatch."""
    def __init__(self):
        self.path = home.active_home() / 'google-workspace.json'
        self._refresh = Lock()
        self._cached = None

    def _check(self):
        home.check_current()
        if self.path.parent != home.active_home():
            raise GoogleError(_CHANGED)
        for parent in reversed(self.path.parents):
            info = home._check(parent, directory=True)
            if os.name == 'posix' and parent.is_relative_to(home._root()) and info.st_mode & 0o077:
                raise ValueError

    def _read(self):
        self._check()
        try:
            info = home._check(self.path)
        except FileNotFoundError:
            return {}, None
        flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
        fd = os.open(self.path, flags)
        try:
            if not os.path.samestat(info, _private_fd(fd)):
                raise ValueError
            text, version = profile._read(self.path, _LIMIT)
            if version != _version(info):
                raise ValueError
        finally:
            os.close(fd)
        if os.name == 'nt':
            text = _dpapi(b64decode(text, validate=True), False).decode('utf-8')
        record = json.loads(text, object_pairs_hook=profile._unique)
        if (record.keys() != {'client_id', 'client_secret', 'email', 'refresh_token', 'connection_id'}
                or not re.fullmatch('[0-9a-f]{32}', record['connection_id']) or not _opaque(record['refresh_token'])):
            raise ValueError
        _client(record)
        _email(record['email'])
        return record, version

    def _snapshot(self, expected=None, *, version=None):
        try:
            record, actual = self._read()
            status = _status(record)
        except Exception:
            raise GoogleError(_STORAGE)
        if ((expected is not None and status['revision'] != expected)
                or (version is not None and actual != version)):
            raise GoogleError(_CHANGED)
        return status, record, actual

    def current(self, expected=None):
        return self._snapshot(expected)[0]

    @contextmanager
    def locked(self, revision, cancel, *, version=None):
        try:
            self._check()
            with _locked_profile(self.path.parent):
                self._snapshot(revision, version=version)
                check_cancel(cancel)
                yield
        except GoogleError:
            raise
        except Exception:
            raise GoogleError('Could not lock or update this Google account safely. Check permissions and other windows.')

    def _save(self, record, expected, cancel, *, version):
        raw = json.dumps(record).encode('utf-8')
        if os.name == 'nt':
            raw = b64encode(_dpapi(raw, True))
        if len(raw) > _LIMIT:
            raise ValueError
        # A competing refresh can replace the file without changing the public revision.
        with self.locked(expected, cancel, version=version):
            parent = self.path.parent
            directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW) if os.name == 'posix' else None
            name = '.google-' + secrets.token_hex(16)
            tmp = name if directory is not None else parent / name
            dest = self.path.name if directory is not None else self.path
            created = None
            try:
                flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0)
                with os.fdopen(os.open(tmp, flags, 0o600, dir_fd=directory), 'w+b') as stream:
                    fd = stream.fileno()
                    created = os.fstat(fd)
                    _private_fd(fd)
                    stream.write(raw)
                    stream.flush()
                    os.fsync(fd)
                    stream.seek(0)
                    if stream.read(len(raw) + 1) != raw or not os.path.samestat(created, _private_fd(fd)):
                        raise ValueError
                self._snapshot(expected, version=version)
                if directory is not None and not os.path.samestat(os.fstat(directory), home._check(parent, directory=True)):
                    raise ValueError
                staged = home._check(parent / name)
                if not os.path.samestat(staged, created) or staged.st_size != len(raw):
                    raise ValueError
                check_cancel(cancel)
                os.replace(tmp, dest, src_dir_fd=directory, dst_dir_fd=directory)
                created = None
                status, saved, actual = self._snapshot()
                if saved != record or not os.path.samestat(staged, home._check(self.path)):
                    raise ValueError
                return status, actual
            finally:
                try:
                    if created and os.path.samestat(created, os.stat(tmp, dir_fd=directory, follow_symlinks=False)):
                        os.unlink(tmp, dir_fd=directory)
                finally:
                    if directory is not None:
                        os.close(directory)

    def connect(self, pick_client, open_browser, cancel):
        status = self.current('')
        check_cancel(cancel)
        path = pick_client()
        check_cancel(cancel)
        if path is None:
            return status
        client = _selected_client(path)
        self.current('')
        grant = _browser_code(client['client_id'], open_browser, cancel)
        self.current('')
        record, access, expiry = _exchange(client, grant, cancel)
        record['connection_id'] = secrets.token_hex(16)
        with self._refresh:
            status, version = self._save(record, '', cancel, version=None)
            self._cached = (status['revision'], version), access, expiry
        return status

    def disconnect(self, revision, cancel):
        with self._refresh, self.locked(revision, cancel):
            self.path.unlink()
            self._cached = None
            return self.current('')

    def access(self, revision, cancel):
        with self._refresh:
            status, record, version = self._snapshot(revision)
            check_cancel(cancel)
            if self._cached and self._cached[0] == (revision, version) and self._cached[2] > monotonic():
                return self._cached[1], version
            self._cached = None
            grant = {'grant_type': 'refresh_token', 'refresh_token': record['refresh_token']}
            fresh, access, expiry = _exchange(_client(record), grant, cancel)
            if fresh['email'] != status['email']:
                raise GoogleError(_CHANGED)
            if record['refresh_token'] != fresh['refresh_token']:
                record['refresh_token'] = fresh['refresh_token']
                _, version = self._save(record, revision, cancel, version=version)
            else:
                self._snapshot(revision, version=version)
            self._cached = (revision, version), access, expiry
            return access, version

    def fetch(self, access, host, path, **kwargs):
        try:
            return _request(host, path, access=access, **kwargs)
        except _Expired:
            # A new explicit action may refresh. Never replay the failed request.
            with self._refresh:
                if self._cached and self._cached[1] == access:
                    self._cached = None
            raise
