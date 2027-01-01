"""Native project consent. One instance per window; Allow once never writes a rule."""
from contextlib import contextmanager
import hashlib
import hmac
import json
import os
import re
from secrets import token_hex
from threading import Lock

from . import workspace_store as files
from .profile import public_route
from .project import Project, ProjectError


_KINDS = ('read', 'worker_status', 'edit', 'terminal', 'shell', 'output', 'context')
_BAD = 'Cannot verify tool permissions. Check the project, profile and permission files.'
_LIMIT = 128 * 1024
_HEX = re.compile('[0-9a-f]{64}')


class MissingBirth(ProjectError):
    """A verified project on a filesystem without a stable creation time."""


def _digest(parts):
    return hashlib.sha256(json.dumps(parts, separators=(',', ':')).encode()).hexdigest()


def _grant(provider, model, kind, detail):
    if (type(kind) is not str or kind not in _KINDS or type(provider) is not str
            or type(model) is not str or not public_route(provider, model)):
        return None
    argv = None
    if kind == 'terminal':
        # project_command has already resolved and validated the command. Never
        # interpret the summary, executable basename, shell syntax or a pattern.
        if type(detail) is not str or not 0 < len(detail) <= _LIMIT:
            return None
        try:
            argv = json.loads(detail)
        except (ValueError, RecursionError):
            return None
        if (not isinstance(argv, list) or not argv or not all(
                isinstance(arg, str) and arg.isprintable() and arg != '*' for arg in argv)):
            return None
    elif kind == 'shell':
        # A shell text is never equivalent to a legacy argv grant or a pattern.
        from .workspace_command import valid_script
        if not valid_script(detail):
            return None
        argv = detail
    return _digest([provider, model, kind, argv])


def require_grant(provider, model, kind, detail):
    grant = _grant(provider, model, kind, detail)
    if grant is None:
        raise ProjectError('Choose a valid project tool and model destination.')
    return grant


def _project_id(project):
    identity = files._root(project)  # Reopen the trusted root; includes device, inode and creation time.
    if type(identity[-1]) is not int:
        raise ProjectError(_BAD)
    if identity[-1] == 0:
        return None  # A recycled inode alone cannot identify a consented project.
    return _digest([str(project.root), identity])


class _Store(files.WorkspaceStore):
    """Reuse the private directory walk, stable OS gate, ACL checks and atomic
    publication without reading or writing any workspace catalog or snapshot."""
    def __init__(self):
        super().__init__()
        self._path = self._path.with_name('tool-permissions')

    def _profile(self):
        if str(self._path.parent) != os.environ.get('HERMES_HOME'):
            raise ProjectError(_BAD)
        return super()._profile()


class _Record:
    """One locked transaction. Nothing read from disk is cached across calls."""
    def __init__(self, store, folder, project):
        self.project = project
        self.id = _project_id(project)
        if self.id is None:
            # Only initial identification can signal this. Loss of identity
            # during record.check is always a failed transaction.
            raise MissingBirth(_BAD)
        self.scope = _digest([str(store._path.parent), store._scope, store._gate, self.id])
        self.name = self.id + '.json'
        self.key_name = self.id + '.key'
        self.key, self.key_version = files._read(folder, self.key_name, 128)
        if self.key is not None and not re.fullmatch(rb'\{"key":"[0-9a-f]{64}"\}', self.key):
            raise ProjectError(_BAD)
        raw, self.version = files._read(folder, self.name, _LIMIT)
        self.grants = []
        if raw is not None:
            grants = files._decode(raw).get('grants')
            if (self.key is None or not isinstance(grants, list) or not grants
                    or not all(isinstance(g, str) and _HEX.fullmatch(g) for g in grants)
                    or grants != sorted(set(grants))):
                raise ProjectError(_BAD)
            self.grants = grants
            # Compare the whole canonical envelope, not just the supplied tag:
            # unknown fields, duplicate keys and coercions must not survive.
            if not hmac.compare_digest(raw, files._encode(self._value(), _LIMIT)):
                raise ProjectError(_BAD)

    def _value(self):
        # A copied or modified grant file isn't an approval. The independent
        # private key is retired on clear; like all local state it trusts the OS user.
        # Bind the immutable key file's device, inode, size and write time too.
        binding = _digest([self.scope, self.key_version[:4]])
        body = {'version': 1, 'scope': binding, 'grants': self.grants}
        tag = hmac.new(self.key, files._encode(body, _LIMIT), 'sha256').hexdigest()
        return dict(body, tag=tag)

    def check(self, folder):
        # Also called by _publish immediately before replacement and after read-back.
        if (_project_id(self.project) != self.id or files._revision(folder, self.key_name) != self.key_version):
            raise ProjectError(_BAD)

    def remember(self, store, folder, grant):
        if grant in self.grants:
            return
        if self.key is None:
            secret = {'key': token_hex(32)}
            self.key_version = store._publish(folder, self.key_name, secret, None, 128)
            self.key = files._encode(secret, 128)
        self.grants = sorted([*self.grants, grant])
        self.version = store._publish(folder, self.name, self._value(), self.version, _LIMIT, window=self)

    def clear(self, store, folder):
        # Revoke the entire project in a single unlink, then retire its key.
        # An interrupted first save or clear can leave a key, never an approval.
        for name, version in ((self.name, self.version), (self.key_name, self.key_version)):
            if version is not None:
                store._check()
                self.check(folder)
                if files._revision(folder, name) != version:
                    raise ProjectError(_BAD)
                os.unlink(folder.child(name), dir_fd=folder.fd)
        self.version = self.key_version = None


class ToolPermissions:
    def __init__(self):
        self._store = _Store()
        self._toggle = Lock()
        self._generation = 0
        self._full = None

    @contextmanager
    def _access(self, project):
        try:
            with self._store._access() as folder:
                record = _Record(self._store, folder, project)
                yield record, folder
                record.check(folder)
                self._store._check()
                if files._revision(folder, record.name) != record.version:
                    raise ProjectError(_BAD)
        except (ValueError, OSError, RuntimeError) as exc:
            self.set_full_access(None, False)
            if isinstance(exc, MissingBirth):
                raise
            raise ProjectError(_BAD) from None

    def check_once(self, project: Project) -> None:
        """Validate without consulting an automatic approval or creating a rule."""
        try:
            with self._access(project):
                pass
        except MissingBirth:
            pass

    def allows(self, project: Project, provider: str, model: str, kind: str, detail='') -> bool:
        grant = _grant(provider, model, kind, detail)
        if grant is None:
            return False
        with self._access(project) as (record, _):
            saved = grant in record.grants
        return saved or self._full == record.scope

    def remember(self, project: Project, provider: str, model: str, kind: str, detail='') -> None:
        grant = require_grant(provider, model, kind, detail)
        with self._access(project) as (record, folder):
            record.remember(self._store, folder, grant)

    def clear(self, project: Project) -> None:
        with self._access(project) as (record, folder):
            record.clear(self._store, folder)

    def count(self, project: Project) -> int:
        with self._access(project) as (record, _):
            return len(record.grants)

    def full_access(self, project: Project | None) -> bool:
        if project is None:
            return False
        with self._access(project) as (record, _):
            scope = record.scope
        return self._full == scope

    def set_full_access(self, project: Project | None, enabled: bool) -> None:
        if type(enabled) is not bool:
            raise ProjectError(_BAD)
        # A disable never waits for disk I/O or an OS lock. Nor can a delayed
        # enable restore the previous window's permission after a switch.
        with self._toggle:
            self._full = None
            self._generation += 1
            generation = self._generation
        if enabled:
            with self._access(project) as (record, _):
                scope = record.scope
            with self._toggle:
                if self._generation == generation:
                    self._full = scope
