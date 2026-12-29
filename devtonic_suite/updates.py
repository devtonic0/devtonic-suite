"""Signed Suite releases. One checking thread per installed application process."""
from base64 import b64decode, b64encode
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
from hashlib import sha256
import http.client
import json
import os
import platform
import re
import secrets
import ssl
import stat
import sys
from threading import Event, Lock, Thread
from time import monotonic, sleep, time
from urllib.parse import urlsplit

from . import home
from .profile import _linked, _read, _unique, agent_revision
from .project import ProjectError, _Folder, _version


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
_PENDING = 'pending.json'


class _MissingFeed(Exception):
    """GitHub has no latest signed feed. This is not proof of currency."""


class _MissingInstaller(Exception):
    """A signed offer named an installer that the release no longer serves."""


_TRANSIENT = (ConnectionError, TimeoutError, http.client.HTTPException, _MissingFeed)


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
    if len(signature) != 64:
        raise ValueError
    try:
        verified = verify(payload, signature)
    except Exception as error:
        # Ed25519 raises on a bad signature. A corrupt cache record is invalid
        # input, not a permanent veto on a fresh, independently verified feed.
        raise ValueError from error
    if verified is not True:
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
                if response.status == 404:
                    if original == _FEED:
                        raise _MissingFeed
                    raise _MissingInstaller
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
                    if total > limit:
                        raise ValueError
                    if clock() >= deadline:
                        raise TimeoutError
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


@contextmanager
def _state(cache, *, wait=True):
    """Serialize short metadata changes, never a network read or asset hash."""
    with _folder(cache) as folder:
        name = '.lock'
        with suppress(FileNotFoundError):
            _file_info(folder, name)
        flags = os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
        with os.fdopen(os.open(folder.child(name), flags, 0o600, dir_fd=folder.fd), 'r+b', buffering=0) as lock:
            if not os.path.samestat(os.fstat(lock.fileno()), _file_info(folder, name)):
                raise ValueError
            if os.name == 'nt':
                import msvcrt
                deadline = monotonic() + 1
                while True:
                    try:
                        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        if not wait or monotonic() >= deadline:
                            raise
                        sleep(.01)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
            yield folder


def _revision(folder):
    try:
        return _version(_file_info(folder, _PENDING))
    except FileNotFoundError:
        return None


def _record(folder):
    revision = _revision(folder)
    if revision is None:
        return {}
    raw, actual = _read(folder.path / _PENDING, 2 * _MAX_FEED)
    data = json.loads(raw, object_pairs_hook=_unique)
    if (actual != revision or not isinstance(data, dict) or data.keys() != {'phase', 'feed', 'preference'}
            or data['phase'] not in ('ready', 'checking', 'attempted', 'invalid') or not isinstance(data['feed'], str)):
        raise ValueError
    return data


def _save(folder, phase, preference, offer=None):
    data = dict(phase=phase, preference=preference, feed=offer.feed if offer else '')
    with folder.stage(json.dumps(data).encode(), None) as (tmp, created):
        if not os.path.samestat(created, _file_info(folder, tmp)):
            raise ValueError
        _revision(folder)  # Refuse links, including at the destination.
        os.replace(folder.child(tmp), folder.child(_PENDING), src_dir_fd=folder.fd, dst_dir_fd=folder.fd)


def _saved_offer(data, target, verify):
    raw = _decode(data['feed'])
    if len(raw) > _MAX_FEED:
        raise ValueError
    return _offer(raw, target, verify)


def _prune(cache, target, current, verify, offer=None):
    # Keep the two newest downloads and the active offer (which can be older
    # than an orphan). A downloader never publishes a partial under its final name.
    prefix, suffix = _FILES[target].split('{}')
    cutoff = time() - 24 * 60 * 60
    with _state(cache) as folder, os.scandir(folder.fd if folder.fd is not None else cache) as entries:
        data = _record(folder)
        if data.get('feed') and (not offer or offer.feed != data['feed']):
            offer = _saved_offer(data, target, verify)
        newest = []
        for entry in entries:
            name = entry.name
            with suppress(ValueError, OSError):
                if name.startswith(prefix) and name.endswith(suffix):
                    version = _release(name[len(prefix):-len(suffix)])
                    _file_info(folder, name)
                    if version > _release(current):
                        if offer and name == offer.name:
                            continue
                        newest.append((version, name))
                        newest.sort()
                        if len(newest) <= 2:
                            continue
                        _, name = newest.pop(0)
                elif not re.fullmatch(r'\.(download|suite)-[0-9a-f]{32}', name) or folder.stat(name).st_mtime > cutoff:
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


def _download(folder, offer, chunks, progress, publish):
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
        publish(tmp, created)
    finally:
        with suppress(FileNotFoundError):
            if os.path.samestat(created, folder.stat(tmp)):
                os.unlink(folder.child(tmp), dir_fd=folder.fd)


class _Attempted(InterruptedError):
    """The last window tried to install but the installed version did not advance."""


@dataclass
class _Job:
    manual: bool
    preference: list | None
    revision: tuple | None = None


class Updater:
    def __init__(self, root=None, *, connect=_connect, verify=_verify, clock=monotonic):
        self.root = root
        self._connect, self._verify, self._clock = connect, verify, clock
        self._lock, self._wake = Lock(), Event()
        self._job = self._setting = None
        self._restarting = False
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

    def _preference(self):
        for parent in reversed(self._cache.parents):
            home._check(parent, directory=True)
        home._private(self._cache, create=True)
        path = self._cache / 'automatic'
        try:
            text, revision = _read(path, 8)
        except FileNotFoundError:
            return True, None
        if text.strip() not in ('on', 'off'):
            raise ValueError
        return text.strip() == 'on', list(revision)

    def _refresh(self, action=None):
        # Serialized with control requests. A changed shared preference also
        # invalidates the job token held by another profile's in-flight check.
        try:
            enabled, setting = self._preference()
            if action in ('enable', 'disable'):
                with _state(self._cache):
                    home._write(self._cache / 'automatic', 'on' if action == 'enable' else 'off')
                    enabled, setting = self._preference()
        except (OSError, ValueError):
            self._enabled = False
            self._job = None
            self._show('error', 'Could not access update settings.')
            return
        changed = (enabled, setting) != (self._enabled, self._setting)
        if changed or action in ('disable', 'init'):
            self._enabled, self._setting = enabled, setting
            self._job = None
            self._show('idle', 'Automatic updates are on.' if enabled else 'Automatic updates are off.')
        if self._job is None and (action == 'check' or enabled and action != 'init'
                                  and (changed or action in ('enable', 'auto'))):
            self._job = _Job(action == 'check', setting)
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
            with suppress(Exception):
                _prune(self._cache, self._target, self._current, self._verify)
        due = self._clock()
        while True:
            with self._lock:
                if self._stopped:
                    return
                self._wake.clear()
                now = self._clock()
                self._refresh('auto' if now >= due else None)
                if now >= due:
                    due = now + _INTERVAL
                job = self._job
            if job is None:
                self._wake.wait(min(10, due - now))  # Notice preferences changed by other windows.
                continue
            try:
                offer = self._check(job)
            except Exception as error:
                offer = None
                try:
                    if isinstance(error, _TRANSIENT):
                        offer = self._pending()
                    elif not isinstance(error, InterruptedError):
                        self._invalidate(job)
                except Exception as local_error:
                    error = local_error
                with self._lock:
                    if self._job is job:
                        self._job = None
                        if offer:
                            self._show('ready', 'Ready to install on quit.', offer.version, 100)
                        elif isinstance(error, _Attempted):
                            self._show('error', 'The last update did not finish. Choose Check now to retry.')
                        elif isinstance(error, _MissingFeed):
                            self._show('unpublished', 'No signed Suite update feed is available on GitHub yet.')
                        elif isinstance(error, _MissingInstaller):
                            self._show('error', 'GitHub could not find the installer for this platform. Check again later.')
                        elif isinstance(error, _TRANSIENT):
                            self._show('error', 'Could not reach GitHub. Check your connection and try again.')
                        elif isinstance(error, ssl.SSLError):
                            self._show('error', 'Could not verify the secure connection to GitHub.')
                        elif isinstance(error, OSError) and not isinstance(error, InterruptedError):
                            self._show('error', 'Could not access the update cache. Check free space and permissions.')
                        else:
                            self._show('error', 'Could not verify the signed Suite release or installer. Nothing was installed.')
                continue
            with self._lock:
                self._refresh()
                if self._job is not job:
                    continue
                self._job = None
                if offer is None:
                    self._show('current', 'Devtonic Suite is up to date.')
                else:
                    message = 'Ready to install on quit.' if self._enabled else 'Enable automatic updates to install on quit.'
                    self._show('ready', message, offer.version, 100)

    def _invalidate(self, job):
        # A late bad response must not clear a newer window's verified result.
        with _state(self._cache) as folder:
            if (self._job is job and _revision(folder) == job.revision
                    and _record(folder).get('phase') != 'attempted'):
                _save(folder, 'invalid', job.preference)

    def _prepare(self, job, offer):
        with _state(self._cache) as folder:
            if self._job is not job or self._preference()[1] != job.preference:
                raise InterruptedError
            try:
                data = _record(folder)
            except (ValueError, RecursionError):
                _revision(folder)  # A fresh signed check can repair corrupt, but never linked, metadata.
                data = {}
            same = data.get('feed') == offer.feed
            previous = offer if same else None
            if data.get('feed') and not same:
                try:
                    previous = _saved_offer(data, self._target, self._verify)
                except (ValueError, TypeError, KeyError):
                    previous = None
                if previous and _release(previous.version) > _release(offer.version):
                    raise InterruptedError
            if previous and previous.version == offer.version and data['phase'] == 'attempted' and not job.manual:
                raise _Attempted
            if not same and _revision(folder) != job.revision and not data.get('feed'):
                raise InterruptedError
            if not same or data['preference'] != job.preference:
                _save(folder, 'checking', job.preference, offer)
            job.revision = _revision(folder)

    def _check(self, job):
        def active():
            return self._job is job

        with _folder(self._cache) as folder:
            job.revision = _revision(folder)
        try:
            raw = b''.join(_get(_FEED, _MAX_FEED, self._connect, self._clock, active))
        except (InterruptedError, ssl.SSLError):
            raise
        except OSError as error:
            # DNS and unreachable networks can raise plain OSError. Do not
            # classify local file errors or trust failures as disconnections.
            raise ConnectionError from error
        offer = _offer(raw, self._target, self._verify)
        if _release(offer.version) < _release(self._current):
            raise ValueError
        if offer.version == self._current:
            self._invalidate(job)
            return None
        self._prepare(job, offer)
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

        def publish(tmp=None, created=None):
            with _state(self._cache) as folder:
                enabled, setting = self._preference()
                if not active() or setting != job.preference:
                    raise InterruptedError
                if job.revision != _revision(folder):
                    if _record(folder) == dict(phase='ready', preference=setting, feed=offer.feed):
                        return  # The other window finished first.
                    raise InterruptedError
                if tmp:
                    if not os.path.samestat(created, _file_info(folder, tmp)):
                        raise ValueError
                    os.replace(folder.child(tmp), folder.child(offer.name), src_dir_fd=folder.fd, dst_dir_fd=folder.fd)
                if enabled:
                    _save(folder, 'ready', setting, offer)

        progress(0)
        with _folder(self._cache) as folder:
            if _cached(folder, offer):
                publish()
            else:
                url = f'{_RELEASES}/download/v{offer.version}/{offer.name}'
                with closing(self._installer(url, offer.size, active)) as chunks:
                    _download(folder, offer, chunks, progress, publish)
        with suppress(Exception):
            _prune(self._cache, self._target, self._current, self._verify, offer)
        return offer

    def _installer(self, url, size, active):
        # Only transport errors are connection failures, not local file I/O.
        try:
            yield from _get(url, size, self._connect, self._clock, active)
        except (InterruptedError, ssl.SSLError):
            raise
        except OSError as error:
            raise ConnectionError from error

    def stop(self):
        with self._lock:
            self._stopped = True
            self._job = None
            self._wake.set()

    def _pending(self):
        enabled, setting = self._preference()
        if not enabled:
            return None
        with _folder(self._cache) as folder:
            data = _record(folder)
            if data.get('phase') == 'attempted':
                previous = _saved_offer(data, self._target, self._verify)
                if _release(previous.version) > _release(self._current):
                    raise _Attempted
            if data.get('phase') != 'ready' or data['preference'] != setting:
                return None
            offer = _saved_offer(data, self._target, self._verify)
            if _release(offer.version) > _release(self._current) and _cached(folder, offer):
                return offer

    def _candidate(self):
        offer = self._pending()
        if not offer or not agent_revision(self.root / 'launch.py'):
            return None
        build = json.loads(_read(self.root / 'build.json', 4096)[0], object_pairs_hook=_unique)
        if build['suite'] == self._current and build['target'] == self._target == _target():
            return offer

    def _claim(self, offer, *, attempt=True, restart=False):
        with _state(self._cache, wait=False) as folder:
            enabled, setting = self._preference()
            if not enabled or (restart and setting != self._setting):
                return False
            if _record(folder) != dict(phase='ready', preference=setting, feed=offer.feed):
                return False
            if _file_info(folder, offer.name).st_size != offer.size:
                return False
            if attempt:
                _save(folder, 'attempted', setting, offer)
            return True

    def prepare_restart(self, lease, version):
        """Called off the GUI thread. Only a successful handoff authorizes close."""
        from .update_install import handoff

        changed = 'This update is no longer ready. Choose Check now to retry.'
        with self._lock:
            status = self._status
            if (self._stopped or not self.supported or not self._enabled or self._job is not None
                    or status['phase'] != 'ready' or not status['enabled']
                    or type(version) is not str or version != status['version']):
                raise ProjectError(changed)

        # Hash outside the control lock. A local check or preference change
        # replaces the snapshot, even if the version looks the same afterward.
        try:
            offer = self._candidate()
        except Exception:
            offer = None
        with self._lock:
            if self._stopped or self._status is not status:
                raise ProjectError(changed)
            if not offer or offer.version != version:
                self._show('error', changed)
                raise ProjectError(changed)
            try:
                started = handoff(self.root, self._cache / offer.name, offer.sha256, offer.version, lease,
                                  self._current, offer.feed, restart=True,
                                  claim=lambda: self._claim(offer, restart=True))
                if started is True:
                    self._restarting = self._stopped = True
                    self._wake.set()
                    return True
            except ProjectError:
                raise  # Another window: leave this offer ready and the updater running.
            except Exception:
                pass  # Never expose a private path or OS diagnostic to the UI.
            message = 'Could not start the update. Choose Check now to retry.'
            self._show('error', message)
            raise ProjectError(message)

    def finish(self, lease, handoff=None):
        """Only after an ordinary MainLoop return. Never wait for a download."""
        self.stop()
        if self._restarting or lease is None or not self.supported:
            return
        try:
            offer = self._candidate()
            if not offer:
                return

            # The OS handoff owns the single lease upgrade. Record the attempt
            # only once it succeeds, before even a failed helper spawn can retry.
            if handoff is None:
                from .update_install import handoff
                handoff(self.root, self._cache / offer.name, offer.sha256, offer.version, lease,
                        self._current, offer.feed, claim=lambda: self._claim(offer))
            elif self._claim(offer, attempt=False) and handoff(self.root, self._cache / offer.name, offer.sha256,
                                                             offer.version, lease, self._current, offer.feed) is True:
                self._claim(offer)
        except Exception:
            pass  # Neither cache failures nor OS handoff failures may prevent exit.
