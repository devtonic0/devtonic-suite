"""Private Skills & Tools records. A saved command is text, never permission to run it."""
from hashlib import sha256
import os
import re
from time import time

from . import workspace_store as files
from .project import Project, ProjectError, check_private_text
from .tool_permissions import _digest, _project_id


_DEFAULTS = dict(enabled=False, globalEnabled=False, autoReview=True)
_LENGTH = {'skill': 16000, 'memory': 1000, 'tool': 4096}
_LIMIT = 256 * 1024
_COUNT = 64
_KEY = {'scope', 'kind', 'name'}
_ENTRY = _KEY | {'description', 'content', 'enabled'}
_FIELDS = {'library.read': set(), 'library.configure': {'revision', *_DEFAULTS},
           'library.save': {'revision', *_ENTRY}, 'library.remove': {'revision', *_KEY}}
_BAD = 'Cannot verify Skills & Tools. Check the project, profile and library files.'
_STALE = 'Skills & Tools changed. Copy your edits and reload before saving.'
_FULL = 'Each library can hold up to 64 entries and 256 KiB. Shorten or remove an entry.'
_DENIED = 'Learning is not enabled for this change.'


def valid_request(name, args):
    """Only check the bridge shape here. Return correctable errors from the host."""
    return (type(name) is str and type(args) is dict and args.keys() == _FIELDS.get(name)
            and all(type(v) is (bool if k in _DEFAULTS else str) for k, v in args.items()))


def _key(row):
    if (row['scope'] not in ('project', 'global') or type(row['kind']) is not str or row['kind'] not in _LENGTH
            or type(row['name']) is not str or not re.fullmatch('[a-z0-9][a-z0-9_-]{0,63}', row['name'])):
        raise ProjectError('Choose a scope, kind and 1–64 character lowercase name starting with a letter or digit.')
    return row['kind'], row['name']


def _validate(row, scope):
    if (not isinstance(row, dict) or row.keys() != _ENTRY | {'origin', 'updated'} or row['scope'] != scope
            or type(row['enabled']) is not bool or row['origin'] not in ('user', 'agent', 'review')
            or row['origin'] != 'user' and not row['enabled'] or row['origin'] == 'review' and scope != 'project'
            or type(row['updated']) is not int or not 0 <= row['updated'] < 2**53):
        raise ProjectError(_BAD)
    kind, name = _key(row)
    description, content = row['description'], row['content']
    if (type(description) is not str or len(description) > 160 or not description.strip()
            or not description.isprintable()):
        raise ProjectError('Enter a single-line description of up to 160 characters.')
    if (type(content) is not str or len(content) > _LENGTH[kind] or not content.strip()
            or not content.replace('\n', '').replace('\t', '').isprintable() or content.startswith('%PDF-')):
        raise ProjectError(f'Enter plain text of up to {_LENGTH[kind]:,} characters without hidden characters.')
    check_private_text('\n'.join((name, description, content)), for_tools=True)
    if kind == 'tool':
        from . import workspace_command
        if not workspace_command.valid_script(content) or workspace_command._PRIVATE.search(content):
            raise ProjectError('Enter a valid terminal command without private files (one line on Windows).')


class _Store(files.WorkspaceStore):
    """Use a separate profile gate. Never open a workspace catalog or a project file."""
    def __init__(self, project):
        super().__init__()
        self._path = self._path.with_name('learning')
        self.project = project
        self.id = _project_id(project)
        if not self.id:
            raise ProjectError('Skills & Tools requires a project folder with a stable creation time.')

    def _profile(self):
        if str(self._path.parent) != os.environ.get('HERMES_HOME') or _project_id(self.project) != self.id:
            raise ProjectError(_BAD)
        return super()._profile()


class _Record:
    """One scope in one locked transaction. Only the project has settings."""
    def __init__(self, store, folder, scope):
        self.name = (store.id if scope == 'project' else 'global') + '.json'
        self.binding = _digest([str(store._path.parent), store._scope, store._gate, self.name])
        self.settings = _DEFAULTS.copy() if scope == 'project' else {}
        self.entries = {}
        self.raw, self.version = files._read(folder, self.name, _LIMIT)
        if self.raw is None:
            return
        data = files._decode(self.raw)
        rows = data.get('entries')
        if not isinstance(rows, list) or len(rows) > _COUNT:
            raise ProjectError(_BAD)
        for field in self.settings:
            if type(data.get(field)) is not bool:
                raise ProjectError(_BAD)
            self.settings[field] = data[field]
        for row in rows:
            _validate(row, scope)
            self.entries[row['kind'], row['name']] = row
        # Reconstruct the whole envelope: reject duplicate IDs, unknown fields,
        # unsupported versions and damaged or misfiled records. Trust the OS user.
        if self.raw != files._encode(self.value(), _LIMIT):
            raise ProjectError(_BAD)

    def value(self):
        body = dict(version=1, **self.settings, entries=list(self.entries.values()))
        return dict(body, digest=_digest([self.binding, body]))


def _revision(records):
    return _digest([(r.binding, r.version, sha256(r.raw or b'').hexdigest()) for r in records.values()])


def _change(records, name, args, origin):
    local = records['project']
    if name == 'library.configure':
        local.settings.update(args)  # Preserve the envelope's field order, not the caller's.
        return local
    key = _key(args)
    scope = args['scope']
    record = records[scope]
    previous = record.entries.get(key)
    if name == 'library.remove':
        if previous is None:
            raise ProjectError(_STALE)
        del record.entries[key]
    else:
        # A desktop decision permits one agent edit, not a transfer of ownership.
        user_maintained = previous is not None and previous['origin'] == 'user'
        if origin != 'user' and (
                not local.settings['enabled'] or not args['enabled'] or previous is not None and not previous['enabled']
                or origin == 'review' and (user_maintained or not local.settings['autoReview'])
                or scope == 'global' and (origin != 'agent' or not local.settings['globalEnabled'])):
            raise ProjectError(_DENIED)
        row = dict(args, origin='user' if user_maintained else origin, updated=int(time()))
        _validate(row, scope)
        if previous is None and len(record.entries) >= _COUNT:
            raise ProjectError(_FULL)
        record.entries[key] = row
    return record


class _Publication:
    def __init__(self, store, records, check):
        self.store, self.records, self.callback = store, records, check

    def check(self, folder):
        # _publish calls again after read-back. Do not cancel a committed write
        # or compare the new file with the old one at that point.
        if self.records is None:
            return
        if self.callback is not None:
            self.callback()
        # Stop can wait on the worker journal. Revalidate both inputs afterwards.
        for record in self.records.values():
            if files._read(folder, record.name, _LIMIT) != (record.raw, record.version):
                raise ProjectError(_STALE)
        self.store._check()
        self.records = None


class Library:
    def __init__(self, project: Project):
        try:
            self._store = _Store(project)
        except ProjectError:
            raise
        except Exception:
            raise ProjectError(_BAD) from None

    def read(self) -> dict:
        return self.apply('library.read', {})

    def apply(self, name, args, *, origin='user', check=None) -> dict:
        """The profile's learning gate is held through read-back. Never re-enter it from check."""
        if type(args) is dict:
            args = args.copy()
        if not valid_request(name, args):
            raise ProjectError('Check the Skills & Tools request.')
        if (type(origin) is not str or origin not in ('user', 'agent', 'review')
                or origin != 'user' and name != 'library.save'):
            raise ProjectError(_DENIED)
        store = self._store
        try:
            with store._access() as folder:
                records = {s: _Record(store, folder, s) for s in ('project', 'global')}
                if name != 'library.read':
                    if args.pop('revision') != _revision(records):
                        raise ProjectError(_STALE)
                    target = _change(records, name, args, origin)
                    value = target.value()
                    try:
                        raw = files._encode(value, _LIMIT)
                    except ProjectError:
                        raise ProjectError(_FULL) from None
                    guard = _Publication(store, records, check)
                    if check is not None:
                        check()
                    target.version = store._publish(folder, target.name, value, target.version, _LIMIT, window=guard)
                    target.raw = raw
                if any(files._revision(folder, r.name) != r.version for r in records.values()):
                    raise ProjectError(_STALE)
                store._check()
                return dict(records['project'].settings, revision=_revision(records),
                            entries=[row for r in records.values() for row in r.entries.values()])
        except ProjectError:
            raise
        except Exception:
            raise ProjectError(_BAD) from None
