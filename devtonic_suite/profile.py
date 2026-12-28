"""Local launch metadata and an opt-in pair of public Agent IDs. No Agent import."""
import json
import os
from pathlib import Path
import re
import stat
import sys

from .project import _version
from .runtime import valid_route
from .usage import usage_path


def config_path():
    """Use the same launch profile as Usage, without opening its database."""
    path = usage_path()
    return path.with_name('config.yaml') if path else None


def _linked(info):
    return (stat.S_ISLNK(info.st_mode) or
            getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _regular(info, limit):
    return (not _linked(info) and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            and 0 < info.st_size <= limit)


def _read(path, limit):
    """Pin the directory walk on POSIX. On Windows reject reparse points at each step."""
    if not path.is_absolute() or '..' in path.parts or path.anchor.startswith(('//', '\\\\')):
        raise ValueError
    directory = None
    try:
        flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0)
        if os.name == 'posix':
            flags |= os.O_NOFOLLOW | os.O_NONBLOCK
            for part in path.parent.parts:
                child = os.open(part, flags | os.O_DIRECTORY, dir_fd=directory)
                if directory is not None:
                    os.close(directory)
                directory = child
        else:
            for parent in reversed(path.parents):
                info = parent.lstat()
                if _linked(info) or not stat.S_ISDIR(info.st_mode):
                    raise ValueError
        name = path.name if directory is not None else path
        before = os.stat(name, dir_fd=directory, follow_symlinks=False)
        if not _regular(before, limit):
            raise ValueError
        with os.fdopen(os.open(name, flags, dir_fd=directory), 'rb') as stream:
            opened = os.fstat(stream.fileno())
            if not os.path.samestat(before, opened) or not _regular(opened, limit):
                raise ValueError
            data = stream.read(limit + 1)
            after = os.stat(name, dir_fd=directory, follow_symlinks=False)
            # Compare path and handle versions separately: Windows can report different ctimes.
            if (not _regular(after, limit) or len(data) != before.st_size
                    or _version(before) != _version(after)
                    or _version(opened) != _version(os.fstat(stream.fileno()))):
                raise ValueError
            return data.decode('utf-8-sig'), _version(after)
    finally:
        if directory is not None:
            os.close(directory)


def public_route(provider, model):
    if not isinstance(provider, str) or not isinstance(model, str) or not valid_route(provider, model):
        return None
    return provider, model


def _parse(text, yaml):
    # Compose syntax nodes only. Never construct unrelated values, follow aliases,
    # merge mappings, expand environment references or run tag constructors.
    class RouteLoader(yaml.SafeLoader):
        depth = count = 0

        def compose_node(self, parent, index):
            event = self.peek_event()
            self.count += 1
            if (self.count > 16384 or self.depth >= 32 or event.anchor is not None
                    or event.tag is not None):
                raise ValueError
            self.depth += 1
            node = super().compose_node(parent, index)
            self.depth -= 1
            return node

    def field(node, name):
        if not isinstance(node, yaml.nodes.MappingNode):
            raise ValueError
        result = None
        for key, value in node.value:
            if key.tag != 'tag:yaml.org,2002:str':
                raise ValueError
            if key.value == name:
                if result is not None:
                    raise ValueError
                result = value
        if result is None:
            raise ValueError
        return result

    # Using the loader directly also avoids YAML()'s plugin directory scan.
    loader = RouteLoader(text)
    try:
        model = field(loader.get_single_node(), 'model')
    finally:
        loader.dispose()
    provider, default = field(model, 'provider'), field(model, 'default')
    if provider.tag == default.tag == 'tag:yaml.org,2002:str':
        return public_route(provider.value, default.value)
    return None


def read_route(path):
    """Return only validated IDs and the version of the file that supplied them."""
    if path is None or path != config_path():
        return None
    return _read_pair(path)


def import_route():
    """User-initiated import of two IDs only, never a CLI-selected path or auth data."""
    if sys.platform == 'win32':
        folder = Path(os.getenv('LOCALAPPDATA') or Path.home() / 'AppData/Local') / 'hermes'
    else:
        folder = Path.home() / '.hermes'
    result = _read_pair(folder / 'config.yaml')
    return result[0] if result else None


def _read_pair(path):
    try:
        import ruamel.yaml as yaml  # Already in the Agent's frozen runtime.
    except ImportError:
        return None
    try:
        text, version = _read(path, 256 * 1024)
        pair = _parse(text, yaml)
        return (pair, version) if pair else None
    except (yaml.YAMLError, OSError, ValueError, RecursionError, OverflowError):
        return None


def route_version(path):
    try:
        info = path.lstat()
    except OSError:
        return None
    return _version(info) if _regular(info, 256 * 1024) else None


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def agent_revision(entry_point=None):
    """Only the native launcher's adjacent payload, never argv or a checkout's cwd."""
    root = Path(__file__).parent.parent
    launcher = root / 'launch.py'
    main = entry_point or getattr(sys.modules.get('__main__'), '__file__', None)
    if (not sys.flags.isolated or not root.is_absolute() or not main or Path(main) != launcher
            or Path(sys.prefix) != root / 'python'):
        return None
    try:
        info = launcher.lstat()
        if not stat.S_ISREG(info.st_mode) or _linked(info):
            return None
        text, _ = _read(root / 'build.json', 4096)
        data = json.loads(text, object_pairs_hook=_unique)
        if (isinstance(data, dict) and data.keys() == {'suite', 'agent', 'python', 'target'}
                and all(isinstance(value, str) for value in data.values())
                and re.fullmatch(r'[0-9a-f]{40}', data['agent'])
                and re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+(?:(?:a|b|rc)[0-9]+)?', data['suite'])
                and re.fullmatch(r'3\.14\.[0-9]+(?:\+[0-9]+)?', data['python'])
                and data['target'] in ('linux-x64', 'linux-arm64', 'darwin-x64', 'darwin-arm64', 'win32-x64')):
            return data['agent']
    except (OSError, ValueError, RecursionError):
        pass
    return None
