"""One private Agent root per Suite window. Initialize before importing the runtime."""
import json
import os
from pathlib import Path
import re
import stat
import tempfile

from .project import ProjectError
from .runtime import route_defaults, valid_route


_PROFILE = 'DEVTONIC_SUITE_PROFILE'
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
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(text + '\n')
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            os.replace(tmp, path)
        finally:
            stream.close()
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
        if (not isinstance(config, dict) or config.keys() - {'auth', 'model', 'devtonic'}
                or config.get('auth') != {'adopt_external_logins': False}
                or config['auth']['adopt_external_logins'] is not False):
            raise ValueError
        complete = config['devtonic']['complete']
        route = config.get('model', {})
        if (type(complete) is not bool or not isinstance(route, dict)
                or route.keys() - {'default', 'provider', 'base_url'}):
            raise ValueError
        if not route:
            return complete, '', '', ''
        pair = route['provider'], route['default'], route.get('base_url', '')
        _validate(*pair)
        return complete, *pair
    except (KeyError, OSError, TypeError, ValueError, RecursionError):
        raise ProjectError(_UNSAFE) from None


def _store(complete, provider='', model='', endpoint=''):
    config = {'auth': {'adopt_external_logins': False}, 'devtonic': {'complete': complete}}
    if provider or model or endpoint:
        _validate(provider, model, endpoint)
        config['model'] = {'provider': provider, 'default': model}
        if endpoint:
            config['model']['base_url'] = endpoint
    _write(active_home() / 'config.yaml', json.dumps(config, indent=2))


def save(provider='', model='', endpoint=''):
    _, *old = settings()
    _store(True, *(old if (provider, model, endpoint) == ('', '', '') else (provider, model, endpoint)))


def initialize():
    """Select a profile once, for this process only. Never inherit CLI logins or keys."""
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
        _, provider, model, _ = settings()
        route = route_defaults()
        for key in tuple(os.environ):
            if key != _PROFILE and key.upper() not in _KEEP and not key.startswith(('LC_', 'XDG_')):
                del os.environ[key]
        os.environ.update(HERMES_HOME=str(folder), HERMES_DISABLE_LAZY_INSTALLS='1')
        if route[0]:
            provider, model = route
        if provider:
            os.environ.update(DEVTONIC_SUITE_PROVIDER=provider, DEVTONIC_SUITE_MODEL=model)
        return folder
    except (OSError, RuntimeError, ValueError):
        raise ProjectError(_UNSAFE) from None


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
