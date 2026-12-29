"""One private Agent root per Suite window. Initialize before importing the runtime."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import stat
import tempfile

from .project import ProjectError
from .runtime import route_defaults, valid_route


_PROFILE = 'DEVTONIC_SUITE_PROFILE'
_WINDOW = 'DEVTONIC_SUITE_WINDOW'
_EXCLUDE = 'DEVTONIC_SUITE_EXCLUDE'
_MANAGED = Path('/etc/hermes') if os.name == 'posix' else None
_bound = None
_UNSAFE = 'Cannot use this Devtonic profile. Check ~/.devtonic and its permissions.'
# Do not try to enumerate every provider's credentials, endpoints and profile overrides.
# Keep only the OS, GUI, certificate and locale settings required by the desktop process.
_KEEP = frozenset('''HOME USERPROFILE HOMEDRIVE HOMEPATH USER LOGNAME USERNAME PATH PATHEXT
    SYSTEMROOT WINDIR COMSPEC SYSTEMDRIVE PROGRAMDATA PROGRAMFILES PROGRAMFILES(X86) PROGRAMW6432
    COMMONPROGRAMFILES COMMONPROGRAMFILES(X86) COMPUTERNAME PROCESSOR_ARCHITECTURE NUMBER_OF_PROCESSORS
    APPDATA LOCALAPPDATA TMP TEMP TMPDIR LANG LANGUAGE TZ TZDIR DISPLAY WAYLAND_DISPLAY XAUTHORITY
    DBUS_SESSION_BUS_ADDRESS DESKTOP_SESSION GTK_USE_PORTAL GTK_THEME GDK_BACKEND GTK_IM_MODULE
    XMODIFIERS AT_SPI_BUS_ADDRESS LD_LIBRARY_PATH SSL_CERT_FILE SSL_CERT_DIR REQUESTS_CA_BUNDLE
    __CF_USER_TEXT_ENCODING __CFBUNDLEIDENTIFIER DEVTONIC_SUITE_CLASSIC'''.split())


def _name(value):
    if (not isinstance(value, str) or not re.fullmatch('[a-z][a-z0-9_-]{0,31}', value)
            or re.fullmatch('con|prn|aux|nul|com[0-9]|lpt[0-9]', value)):
        raise ProjectError('Use a short profile name starting with a lowercase letter.')
    return value


def current_profile():
    return _name(os.environ.get(_PROFILE, 'default'))


def _root():
    user = Path.home()
    if (not user.is_absolute() or not user.name or '..' in user.parts
            or user.anchor.startswith(('//', '\\\\')) or not str(user).isprintable()):
        raise ProjectError(_UNSAFE)
    return user / '.devtonic'


def active_home():
    name = current_profile()
    # The Agent deliberately falls back to root auth for paths ending in profiles/<name>.
    return _root() if name == 'default' else _root() / 'accounts' / name


def _check(path, *, directory=False):
    info = path.lstat()
    if (getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or (not stat.S_ISDIR(info.st_mode) if directory else
                not stat.S_ISREG(info.st_mode) or info.st_nlink != 1)):
        raise ProjectError(_UNSAFE)
    if os.name == 'posix' and path.is_relative_to(_root()) and info.st_uid != os.getuid():
        raise ProjectError(_UNSAFE)
    return info


def _private(path, *, create=False):
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    _check(path, directory=True)
    if os.name == 'posix' and path.stat().st_mode & 0o077:
        path.chmod(0o700)


def _write(path, text):
    _check(path.parent, directory=True)
    try:
        _check(path)
    except FileNotFoundError:
        pass
    stream = tempfile.NamedTemporaryFile('w', encoding='utf-8', newline='\n', dir=path.parent, delete=False)
    tmp = Path(stream.name)
    try:
        with stream:
            stream.write(text + '\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _validate(provider, model, endpoint):
    if not all(isinstance(v, str) for v in (provider, model, endpoint)) or not valid_route(provider, model):
        raise ProjectError('Choose a provider and enter a public model ID.')
    if provider == 'custom':
        local = re.fullmatch(r'http://(?:localhost|127\.0\.0\.1|\[::1\]):([1-9][0-9]{0,4})/v1', endpoint)
        if not local or int(local[1]) > 65535:
            raise ProjectError('Use a local server URL such as http://127.0.0.1:11434/v1.')
    elif endpoint:
        raise ProjectError('Only local models accept a server address.')


def settings():
    """Read the Suite-owned JSON subset of YAML. Never guess defaults from another profile."""
    from .profile import _read, _unique
    try:
        text, _ = _read(active_home() / 'config.yaml', 16384)
        config = json.loads(text, object_pairs_hook=_unique)
        if (not isinstance(config, dict) or config.keys() - {'auth', 'model', 'devtonic', 'providers'}
                or config.get('auth') != {'adopt_external_logins': False}
                or config['auth']['adopt_external_logins'] is not False):
            raise ValueError
        complete = config['devtonic']['complete']
        route = config.get('model', {})
        if (type(complete) is not bool or not isinstance(route, dict)
                or route.keys() - {'default', 'provider'} or config['devtonic'].keys() != {'complete'}):
            raise ValueError
        endpoint = ''
        if 'providers' in config:
            endpoint = config['providers']['suite-local']['base_url']
            if config['providers'] != {'suite-local': {'base_url': endpoint}}:
                raise ValueError
            _validate('custom', 'local', endpoint)
        if not route:
            return complete, '', '', endpoint
        provider, model = route['provider'], route['default']
        _validate(provider, model, endpoint if provider == 'custom' else '')
        return complete, provider, model, endpoint
    except (KeyError, OSError, TypeError, ValueError, RecursionError):
        raise ProjectError(_UNSAFE) from None


def _store(complete, provider='', model='', endpoint=''):
    global _bound
    config = {'auth': {'adopt_external_logins': False}, 'devtonic': {'complete': complete}}
    if provider or model:
        config['model'] = {'provider': provider, 'default': model}
    if endpoint:
        # A top-level model.base_url can disable the OpenRouter credential pool
        # even for an explicitly selected cloud chat. Bind only this local route.
        config['providers'] = {'suite-local': {'base_url': endpoint}}
    _write(active_home() / 'config.yaml', json.dumps(config, indent=2))
    _bound = revision()


def revision():
    from .profile import route_version
    folder = active_home()
    return folder, route_version(folder / 'config.yaml')


def check_current():
    if _bound != revision() or _bound[1] is None:
        raise ProjectError('This profile changed in another window. Reopen Suite before sending.')


def check_runtime():
    """Refuse non-Suite overrides before Agent imports, including plugin discovery."""
    check_current()
    folder = active_home()
    if str(folder) != os.environ.get('HERMES_HOME'):
        raise ProjectError(_UNSAFE)
    for path in (_MANAGED, folder / 'plugins', folder / '.env'):
        if path is None:
            continue
        try:
            path.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            raise ProjectError(_UNSAFE) from None
        raise ProjectError('External Agent settings detected. Use a separate Devtonic profile.')


def connection_changed():
    # Publish a new config file identity even when only the login changed.
    check_current()
    _store(*settings())


def save(provider='', model='', endpoint=''):
    check_current()
    _, previous, default, local = settings()
    if (provider, model, endpoint) == ('', '', ''):
        _store(True, previous, default, local)
    else:
        _validate(provider, model, endpoint)
        _store(True, provider, model, endpoint or local)


def initialize():
    """Select a profile once, for this process only. Never inherit CLI logins or keys."""
    global _bound
    from .profile import _read
    try:
        root = _root()
        for parent in reversed(root.parents):
            _check(parent, directory=True)
        _private(root, create=True)
        if _PROFILE not in os.environ:
            try:
                name = _read(root / 'active', 64)[0].rstrip('\r\n')
            except FileNotFoundError:
                name = 'default'
            os.environ[_PROFILE] = _name(name)
        folder = active_home()
        if folder != root:
            _private(root / 'accounts')
            _private(folder)
        for file in ('auth.json', 'auth.lock', '.env', 'state.db', 'state.db-wal', 'state.db-shm'):
            try:
                _check(folder / file)
            except FileNotFoundError:
                pass
        try:
            _check(folder / 'config.yaml')
        except FileNotFoundError:
            _store(False)
        _bound = revision()
        _, provider, model, _ = settings()
        check_current()
        route = route_defaults()
        inherited = os.environ.get('HERMES_HOME', '').strip()
        if inherited and inherited != str(folder):
            os.environ[_EXCLUDE] = os.path.abspath(os.path.expanduser(inherited))
        for key in tuple(os.environ):
            if (key not in (_PROFILE, _EXCLUDE, _WINDOW, 'DEVTONIC_SUITE_WORKSPACE')
                    and key.upper() not in _KEEP and not key.startswith(('LC_', 'XDG_'))):
                del os.environ[key]
        os.environ.update(HERMES_HOME=str(folder), HERMES_DISABLE_LAZY_INSTALLS='1')
        if route[0]:
            provider, model = route
        if provider:
            os.environ.update(DEVTONIC_SUITE_PROVIDER=provider, DEVTONIC_SUITE_MODEL=model)
        return folder
    except (OSError, RuntimeError, ValueError):
        raise ProjectError(_UNSAFE) from None


@contextmanager
def startup_signal():
    """The child acknowledges a loaded workspace, not just a successful spawn."""
    with tempfile.TemporaryDirectory(prefix='.launch-', dir=_root()) as directory:
        path = Path(directory)
        yield path.name, (path / 'ready').is_file


def notify_started():
    name = os.environ.pop(_WINDOW, '')
    if not re.fullmatch(r'\.launch-[a-z0-9_]{8}', name):
        return
    directory = _root() / name
    try:
        _check(directory, directory=True)
        (directory / 'ready').touch(mode=0o600, exist_ok=False)
    except (OSError, ProjectError):
        pass  # A timed-out parent may already have removed its private directory.


def profiles():
    result = ['default']
    folder = _root() / 'accounts'
    try:
        _check(folder, directory=True)
        for item in sorted(folder.iterdir()):
            try:
                if _name(item.name) != 'default':
                    _check(item, directory=True)
                    result.append(item.name)
            except (OSError, ProjectError):
                continue
    except (OSError, ProjectError):
        pass
    return result


def open_profile(name, create, launch):
    """Start a separate process. Never rebind credentials underneath an active session."""
    if _name(name) == current_profile() or type(create) is not bool:
        raise ProjectError('Choose a different Devtonic profile.')
    root = _root()
    try:
        _check(root, directory=True)
        if create:
            if name == 'default':
                raise ProjectError('That profile already exists.')
            _private(root / 'accounts', create=True)
            (root / 'accounts' / name).mkdir(mode=0o700)
        elif name not in profiles():
            raise ProjectError('Profile not found. Choose an existing profile.')
        if not launch(name):
            raise ProjectError('Could not open a new Suite window.')
        _write(root / 'active', name)
    except FileExistsError:
        raise ProjectError('That profile already exists.') from None
    except OSError:
        raise ProjectError(_UNSAFE) from None
