"""Signed Suite releases. One checking thread per installed application process."""
from base64 import b64decode, b64encode
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
from hashlib import sha256
import http.client
from itertools import islice
import json
import os
import platform
import re
import secrets
import ssl
import stat
import sys
from threading import Event, Lock, Thread
from time import monotonic, time
from urllib.parse import urlsplit

from . import home
from .profile import _linked, _read, _unique, agent_revision
from .project import _Folder, _version


_KEY = 'MCowBQYDK2VwAyEAKuPlsod3xA885ZyL4qqbo/N6+Vaq7Keiv2N7VtpJQUo='
_REPO = 'devtonic0/devtonic-suite'
_RELEASES = f'https://github.com/{_REPO}/releases'
_FEED = _RELEASES + '/latest/download/update.json'
_FILES = {'linux-x64': 'devtonic-suite_{}_amd64.deb',
          'win32-x64': 'Devtonic-Suite-{}-win32-x64-Setup.exe',
          'darwin-arm64': 'Devtonic-Suite-{}-darwin-arm64.dmg'}
_MAX_FEED = 64 * 1024
_MAX_FILE = 512 * 1024 * 1024
_BLOCK = 256 * 1024
_INTERVAL = 6 * 60 * 60


def _target():
    arch = {'amd64': 'x64', 'x86_64': 'x64', 'arm64': 'arm64', 'aarch64': 'arm64'}
    return f'{sys.platform}-{arch.get(platform.machine().lower())}' if sys.maxsize > 2**32 else None


def _release(value):
    number = r'(0|[1-9][0-9]{0,8})'
    match = re.fullmatch(rf'{number}\.{number}\.{number}(?:a{number})?', value)
    if not match:
        raise ValueError
    major, minor, patch, alpha = match.groups()
    return int(major), int(minor), int(patch), alpha is None, int(alpha or 0)


def _verify(payload, signature):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from cryptography.hazmat.primitives.serialization import load_der_public_key

    key = load_der_public_key(b64decode(_KEY, validate=True))
    if not isinstance(key, Ed25519PublicKey):
        raise ValueError
    key.verify(signature, payload)
    return True


@dataclass(frozen=True)
class _Offer:
    version: str
    name: str
    feed: str
    size: int
    sha256: str


def _decode(value):
    raw = b64decode(value, validate=True)
    if not raw or b64encode(raw).decode() != value:
        raise ValueError
    return raw


def _offer(raw, target, verify):
    envelope = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique)
    if not isinstance(envelope, dict) or envelope.keys() != {'payload', 'signature'}:
        raise ValueError
    payload, signature = _decode(envelope['payload']), _decode(envelope['signature'])
    if len(signature) != 64 or verify(payload, signature) is not True:
        raise ValueError
    data = json.loads(payload.decode('utf-8'), object_pairs_hook=_unique)
    if (not isinstance(data, dict) or data.keys() != {'schema', 'repo', 'version', 'commit', 'assets'}
            or type(data['schema']) is not int or data['schema'] != 1 or data['repo'] != _REPO
            or not re.fullmatch('[0-9a-f]{40}', data['commit'])):
        raise ValueError
    version, assets = data['version'], data['assets']
    _release(version)
    names = {platform: pattern.format(version) for platform, pattern in _FILES.items()}
    if not isinstance(assets, dict) or names[target] not in assets or assets.keys() - set(names.values()):
        raise ValueError
    for asset in assets.values():
        if (not isinstance(asset, dict) or asset.keys() != {'sha256', 'size'}
                or type(asset['size']) is not int or not 0 < asset['size'] <= _MAX_FILE
                or not re.fullmatch('[0-9a-f]{64}', asset['sha256'])):
            raise ValueError
    return _Offer(version, names[target], b64encode(raw).decode(), **assets[names[target]])


def _connect(host, timeout):
    # The standalone interpreter need not have an OS trust store. No proxy,
    # cookie jar, credential lookup or forwarding headers on any hop.
    import certifi
    return http.client.HTTPSConnection(host, timeout=timeout, context=ssl.create_default_context(cafile=certifi.where()))


def _destination(url, original):
    if (not url or len(url) > 8192 or not url.isascii() or not url.isprintable()
            or any(c in url for c in (' ', '#', '\\'))):
        raise ValueError
    parsed = urlsplit(url)
    if parsed.scheme != 'https' or not parsed.path.startswith('/') or parsed.path.startswith('//'):
        raise ValueError
    if parsed.netloc == 'github.com':
        # Only latest -> the tagged feed may change the GitHub path.
        if parsed.path != urlsplit(original).path:
            match = re.fullmatch(rf'/{_REPO}/releases/download/v([^/]+)/update\.json', parsed.path)
            if original != _FEED or not match:
                raise ValueError
            _release(match[1])
    elif parsed.netloc not in ('release-assets.githubusercontent.com', 'objects.githubusercontent.com'):
        raise ValueError
    return parsed.netloc, parsed.path + ('?' + parsed.query if parsed.query else '')


def _get(url, limit, connect, clock, active):
    original = url
    deadline = clock() + (60 if url == _FEED else 1800)
    for _ in range(5):
        if not active():
            raise InterruptedError
        host, path = _destination(url, original)
        if clock() >= deadline:
            raise TimeoutError
        with closing(connect(host, timeout=15)) as connection:
            connection.request('GET', path)
            with closing(connection.getresponse()) as response:
                if response.status in (301, 302, 303, 307, 308):
                    url = response.getheader('Location')
                    if url.startswith('/') and not url.startswith('//'):
                        url = 'https://' + host + url
                    continue
                if response.status >= 500 or response.status == 429:
                    raise ConnectionError
                length = response.getheader('Content-Length')
                transfer = response.getheader('Transfer-Encoding')
                if (response.status != 200 or response.getheader('Content-Encoding') not in (None, 'identity')
                        or transfer not in (None, 'chunked') or (transfer and length is not None)
                        or length is not None and (not re.fullmatch('[0-9]{1,10}', length) or int(length) > limit)):
                    raise ValueError
                total = 0
                while True:
                    if not active():
                        raise InterruptedError
                    chunk = response.read1(min(_BLOCK, limit - total + 1))
                    total += len(chunk)
                    if total > limit or clock() >= deadline:
                        raise ValueError
                    if not chunk:
                        if length is not None and int(length) != total:
                            raise ValueError
                        return
                    yield chunk
    raise ValueError


@contextmanager
def _folder(path):
    """Keep cache I/O relative to a pinned directory, even during a slow download."""
    fd = None
    try:
        if os.name == 'posix':
            for part in path.parts:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                if fd is not None:
                    os.close(fd)
                fd = child
        else:
            for parent in reversed((path, *path.parents)):
                home._check(parent, directory=True)
        yield _Folder(path, fd)
    finally:
        if fd is not None:
            os.close(fd)


def _file_info(folder, name):
    info = folder.stat(name)
    if (_linked(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or os.name == 'posix' and (info.st_uid != os.getuid() or info.st_mode & 0o077)):
        raise ValueError
    return info


def _prune(cache, target, current):
    # Never delete a newer offer or another window's active staging file.
    prefix, suffix = _FILES[target].split('{}')
    cutoff = time() - 24 * 60 * 60
    with _folder(cache) as folder, os.scandir(folder.fd if folder.fd is not None else cache) as entries:
        for entry in islice(entries, 256):
            name = entry.name
            with suppress(ValueError, OSError):
                if name.startswith(prefix) and name.endswith(suffix):
                    if _release(name[len(prefix):-len(suffix)]) > _release(current):
                        continue
                elif not re.fullmatch(r'\.download-[0-9a-f]{32}', name) or folder.stat(name).st_mtime > cutoff:
                    continue
                _file_info(folder, name)
                os.unlink(folder.child(name), dir_fd=folder.fd)


def _cached(folder, offer):
    try:
        info = _file_info(folder, offer.name)
    except FileNotFoundError:
        return False
    if info.st_size != offer.size:
        return False
    flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    digest = sha256()
    with os.fdopen(os.open(folder.child(offer.name), flags, dir_fd=folder.fd), 'rb') as file:
        opened = os.fstat(file.fileno())
        if not os.path.samestat(info, opened):
            raise ValueError
        remaining = offer.size
        while chunk := file.read(min(remaining + 1, _BLOCK)):
            remaining -= len(chunk)
            if remaining < 0:
                raise ValueError
            digest.update(chunk)
        return (not remaining and digest.hexdigest() == offer.sha256
                and _version(opened) == _version(os.fstat(file.fileno()))
                and _version(info) == _version(_file_info(folder, offer.name)))


def _download(folder, offer, chunks, progress):
    # Concurrent profiles may fetch the same asset. Only our unique partial
    # file is ever cleaned up; publish one complete, verified file atomically.
    tmp = '.download-' + secrets.token_hex(16)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0)
    fd = os.open(folder.child(tmp), flags, 0o600, dir_fd=folder.fd)
    created = os.fstat(fd)
    try:
        with os.fdopen(fd, 'wb') as file:
            digest = sha256()
            total = 0
            for chunk in chunks:
                total += len(chunk)
                progress(total)
                file.write(chunk)
                digest.update(chunk)
            if total != offer.size or digest.hexdigest() != offer.sha256:
                raise ValueError
            file.flush()
            os.fsync(file.fileno())
        progress(total)
        if not os.path.samestat(created, _file_info(folder, tmp)):
            raise ValueError
        os.replace(folder.child(tmp), folder.child(offer.name), src_dir_fd=folder.fd, dst_dir_fd=folder.fd)
    finally:
        with suppress(FileNotFoundError):
            if os.path.samestat(created, folder.stat(tmp)):
                os.unlink(folder.child(tmp), dir_fd=folder.fd)


class Updater:
    def __init__(self, root=None, *, connect=_connect, verify=_verify, clock=monotonic):
        self.root = root
        self._connect, self._verify, self._clock = connect, verify, clock
        self._lock, self._wake = Lock(), Event()
        self._job = self._ready = None
        self._stopped = self.supported = self._enabled = False
        self._current = ''
        self._show('unsupported', 'Updates require an installed build of Devtonic Suite.')
        if root is None or not agent_revision(root / 'launch.py'):
            return
        try:
            build = json.loads(_read(root / 'build.json', 4096)[0], object_pairs_hook=_unique)
            self._target = build['target']
            if self._target not in _FILES or self._target != _target():
                return
            _release(build['suite'])
            self._current = build['suite']
            self._cache = home._root() / 'updates'
        except (KeyError, TypeError, ValueError, OSError, RecursionError):
            return
        self.supported = True
        self._refresh('init')

    def _show(self, phase, message, version='', progress=0):
        # Publish whole snapshots. GUI polling never waits for file or network I/O.
        self._status = dict(current=self._current, enabled=self._enabled, phase=phase,
                            message=message, version=version, progress=progress)

    def _preference(self, action=None):
        for parent in reversed(self._cache.parents):
            home._check(parent, directory=True)
        home._private(self._cache, create=True)
        path = self._cache / 'automatic'
        if action in ('enable', 'disable'):
            home._write(path, 'on' if action == 'enable' else 'off')
        try:
            value = _read(path, 8)[0].strip()
        except FileNotFoundError:
            return True
        if value not in ('on', 'off'):
            raise ValueError
        return value == 'on'

    def _refresh(self, action=None):
        # Serialized with control requests. A changed shared preference also
        # invalidates the job token held by another profile's in-flight check.
        try:
            enabled = self._preference(action)
        except (OSError, ValueError):
            self._enabled = False
            self._job = self._ready = None
            self._show('error', 'Could not access update settings.')
            return
        changed = enabled != self._enabled
        if changed or action in ('disable', 'init'):
            self._enabled = enabled
            self._job = self._ready = None
            self._show('idle', 'Automatic updates are on.' if enabled else 'Automatic updates are off.')
        if self._job is None and (action == 'check' or enabled and action != 'init'
                                  and (changed or action in ('enable', 'auto'))):
            self._job = object()
            self._show('checking', 'Checking for updates…')
            self._wake.set()

    def action(self, action):
        if self.supported and action in ('check', 'enable', 'disable'):
            with self._lock:
                if not self._stopped:
                    self._refresh(action)
        return self._status.copy()

    def start(self):
        if self.supported:
            self._thread = Thread(target=self._run, name='suite-updates', daemon=True)
            self._thread.start()

    def _run(self):
        if self._status['phase'] != 'error':
            with suppress(OSError, ValueError):
                _prune(self._cache, self._target, self._current)
        due = self._clock()
        while True:
            with self._lock:
                if self._stopped:
                    return
                now = self._clock()
                self._refresh('auto' if now >= due else None)
                if now >= due:
                    due = now + _INTERVAL
                job = self._job
                self._wake.clear()
            if job is None:
                self._wake.wait(min(10, due - now))  # Notice preferences changed by other windows.
                continue
            try:
                offer = self._check(job)
            except Exception as error:
                with self._lock:
                    if self._job is job:
                        self._job = None
                        if self._ready and isinstance(error, (ConnectionError, TimeoutError, http.client.HTTPException)):
                            self._show('ready', 'Ready to install on quit.', self._ready.version, 100)
                        else:
                            self._ready = None
                            self._show('error', 'Could not check or verify the update. Try again later.')
                continue
            with self._lock:
                self._refresh()
                if self._job is not job:
                    continue
                self._job, self._ready = None, offer
                if offer is None:
                    self._show('current', 'Devtonic Suite is up to date.')
                else:
                    message = 'Ready to install on quit.' if self._enabled else 'Enable automatic updates to install on quit.'
                    self._show('ready', message, offer.version, 100)

    def _check(self, job):
        def active():
            return self._job is job

        raw = b''.join(_get(_FEED, _MAX_FEED, self._connect, self._clock, active))
        offer = _offer(raw, self._target, self._verify)
        with self._lock:
            if self._job is job and self._ready != offer:
                self._ready = None
        if _release(offer.version) < _release(self._current):
            raise ValueError
        if offer.version == self._current:
            return None
        refresh = self._clock()

        def progress(total):
            nonlocal refresh
            with self._lock:
                if self._clock() >= refresh:
                    self._refresh()
                    refresh = self._clock() + 1
                if self._job is not job:
                    raise InterruptedError
                self._show('downloading', 'Downloading update…', offer.version, min(99, total * 100 // offer.size))

        progress(0)
        with _folder(self._cache) as folder:
            if not _cached(folder, offer):
                url = f'{_RELEASES}/download/v{offer.version}/{offer.name}'
                with closing(_get(url, offer.size, self._connect, self._clock, active)) as chunks:
                    _download(folder, offer, chunks, progress)
        return offer

    def stop(self):
        with self._lock:
            self._stopped = True
            self._job = None
            self._wake.set()

    def finish(self, lease, handoff=None):
        """Only after an ordinary MainLoop return. Never wait for a download."""
        self.stop()
        offer, self._ready = self._ready, None
        if lease is None or not self._enabled or not offer:
            return
        try:
            if not self._preference():
                return
            with _folder(self._cache) as folder:
                if not _cached(folder, offer) or not self._preference():
                    return
            if handoff is None:
                from .update_install import handoff
            handoff(self.root, self._cache / offer.name, offer.sha256, offer.version, lease,
                    self._current, offer.feed)
        except Exception:
            pass  # Neither cache failures nor OS handoff failures may prevent exit.
