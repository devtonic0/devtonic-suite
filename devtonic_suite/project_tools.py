"""One ordinary chat turn's project permissions. No renderer, history or Agent imports."""
from difflib import unified_diff
from pathlib import Path
import re
import stat
import sys
from threading import Event, Lock
import tomllib

from .project import (MAX_BYTES, Project, ProjectError, _LIMIT, _UNAVAILABLE, _UNSAFE, _allowed,
                      _check_tool_write, _queue_source_name, _relative, _safe, check_private_text)
from .review import check_review_path
from .search import search
from .studio_files import _path


_INVALID = 'Invalid arguments for this project tool.'
_DENIED = 'Permission denied. Do not retry this request.'
_LOOKUP_HINT = ('No content shared. A filtered lookup is not evidence that a file is missing. '
                'Use list_files for directories and member_manifests from the parent Cargo.toml for crate presence. '
                'Do not bypass filters. If required evidence is unavailable, report STATUS: BLOCKED. '
                'Otherwise save the assigned report after checking the available evidence.')
_PAGE = 32 * 1024
_LINES = 1500
_PACKAGE_TOKEN = re.compile(r'npm_[a-z0-9]{16,}|pypi-[\w-]{16,}', re.I)


def _schema(name, description, required, **fields):
    return {'name': name, 'description': description, 'parameters': {
        'type': 'object', 'properties': fields, 'required': required, 'additionalProperties': False}}


_STRING = {'type': 'string'}
_PATH = {'type': 'string', 'description': 'Exact project-relative path using /, without ./ or ..'}
SCHEMAS = [
    _schema('list_files', 'List a project folder, not recursively. Omit path for the root.', [], path=_PATH),
    _schema('read_file', 'Read saved UTF-8 text (LF). Follow next_offset for more. Read before editing. '
            'Cargo.toml can include member_manifests: presence of literal workspace manifests, even when '
            'a token-related package name is hidden from listings. Null means unverified.',
            ['path'], path=_PATH, offset={'type': 'integer', 'minimum': 1, 'description': 'First line, 1-based'},
            limit={'type': 'integer', 'minimum': 1, 'maximum': _LINES}),
    _schema('search_files', 'Search project text for a literal phrase, or paths with names=true.',
            ['query'], query=_STRING, names={'type': 'boolean'}),
    _schema('edit_file', 'Propose replacing one unique, nonempty literal in a file read this turn. Use LF.',
            ['path', 'old_string', 'new_string'], path=_PATH, old_string=_STRING, new_string=_STRING),
    _schema('write_file', 'Propose a new UTF-8 file in an existing folder or replace a file read this turn. '
            'Supply the complete text with LF. Suite checks the user’s edit policy.',
            ['path', 'content'], path=_PATH, content=_STRING),
    _schema('terminal', 'Request a project command, e.g. npm test, npm run build, python -m unittest, '
            'pytest, git status, git diff, node --test [file.js] or node --check file.mjs (literal .js/.mjs/.cjs paths). '
            'Rust: cargo build, cargo check or cargo test; optional --quiet and project-relative Cargo.toml, '
            'e.g. cargo test --manifest-path programs/Cargo.toml. Fixed scripts: node gui/test.js, '
            'bash scripts/setup-vendor.sh --check, node scripts/chain/queue.mjs --list or --next, '
            'node scripts/chain/queue.mjs --ready 01-baseline (exact 01–32 ID, assigned stage only for queue workers). '
            'On Linux and macOS, bash scripts/gate.sh requests a diagnostic full gate with local approval. '
            'No --repair, driver or receipt commands. Suite verifies ready queue stages separately. '
            'npm ci and git restore -- path can destroy work; only request '
            'when explicitly asked. No shell strings, chaining or redirects. Output is checked before sharing.',
            ['command'], command=_STRING),
]
_PARAMS = {s['name']: s['parameters'] for s in SCHEMAS}


def _validate(name, args):
    params = _PARAMS.get(name) if isinstance(name, str) else None
    if not params or not isinstance(args, dict) or not args.keys() >= set(params['required']):
        raise ProjectError(_INVALID)
    for key, value in args.items():
        field = params['properties'].get(key)
        if not field or type(value) is not {'string': str, 'boolean': bool, 'integer': int}[field['type']]:
            raise ProjectError(_INVALID)
        if type(value) is int and not field['minimum'] <= value <= field.get('maximum', MAX_BYTES):
            raise ProjectError(_INVALID)


def _checked_path(name, *, project=None):
    # Only direct file operations may use a stage's exact handoff path.
    # Search and directory listings always use the ordinary name policy.
    path = project.relative(_path(name)) if project is not None else _relative(_path(name))
    check_review_path(path)
    _plain(name)
    return path


def _source_lookup(value):
    # Classify an unsuccessful probe only. This never opens a path, relaxes
    # the sharing policy or reports whether a filtered item exists.
    parts = value.split('/')
    if parts[-1] in ('.bazelrc', '.bazelignore', '.bazelversion', '.gitignore'):
        parts = parts[:-1]
    elif parts[-2:] == ['.cargo', 'config.toml']:
        parts = parts[:-2]
    return bool(value) and all(_queue_source_name(part) for part in parts)


def _plain(text, *, from_project=False):
    if (len(text) > MAX_BYTES or not text.replace('\n', '').replace('\t', '').isprintable()
            or text.startswith('%PDF-') or len(text.encode()) > MAX_BYTES):
        raise ProjectError('Use plain UTF-8 with LF and no hidden characters, up to 256 KiB.')
    if not from_project:
        check_private_text(text)
    if _PACKAGE_TOKEN.search(text):
        raise ProjectError('This looks like private data. Use a separate secure editor.')


def _diff(path, before, text):
    old = before.text if before else ''
    if old.count('\n') > 3000 or text.count('\n') > 3000:
        raise ProjectError('File too long to review. Use the editor.')
    output = []
    for line in unified_diff(old.splitlines(True), text.splitlines(True),
                             'a/' + path if before else '/dev/null', 'b/' + path):
        output.append(line)
        if not line.endswith('\n'):
            output.append('\n\\ No newline at end of file\n')
    diff = ''.join(output)
    if len(diff.encode()) > 128 * 1024:
        raise ProjectError('Change too large to review. Propose a smaller edit.')
    return diff or f'--- /dev/null\n+++ b/{path}\n(new empty file)'


def _member_manifests(project, document):
    """Check names from the manifest the model just read, never crate contents."""
    try:
        members = tomllib.loads(document.text)['workspace']['members']
    except (KeyError, TypeError, ValueError, RecursionError):
        return {}
    if not isinstance(members, list) or len(members) > 128:
        return {}
    result = {}
    for name in members:
        if (not isinstance(name, str) or not re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9_-]{0,100}', name)
                or not _allowed(re.sub(r'(?i)-token(?=-|$)', '-crate', name))):
            continue
        try:
            with project._folder(document.path.parent) as parent:
                try:
                    info = parent.stat(name)
                except FileNotFoundError:
                    result[name] = False
                    continue
                if not _safe(info, project.identity[0]) or not stat.S_ISDIR(info.st_mode):
                    result[name] = None
                    continue
            with project._folder(document.path.parent / name) as folder:
                try:
                    info = folder.stat('Cargo.toml')
                except FileNotFoundError:
                    result[name] = False
                else:
                    result[name] = True if _safe(info, project.identity[0]) and stat.S_ISREG(info.st_mode) else None
        except ProjectError:
            result[name] = None
    return result


class _Files:
    """Apply the additional sharing exclusions even inside the bounded search walker."""

    def __init__(self, project):
        self.project = project

    def listing(self, directory):
        entries, limited = self.project.listing(directory)
        visible = []
        for name, folder in entries:
            try:
                _checked_path((directory / name).as_posix())
            except ProjectError:
                continue
            visible.append((name, folder))
        return visible, limited

    def read(self, path):
        document = self.project.read(path)
        # Check the whole file before creating any page or search excerpt.
        _plain(document.text, from_project=True)
        return document


class ProjectTools:
    def __init__(self, project: Project, approve, stopped: Event, *, gated=False, stage_id=None):
        self.handoff = None
        if gated and stage_id:
            project = project.for_handoff(stage_id, optional=True)
            if project._queue_path is not None:
                self.handoff = project._queue_path.as_posix()
        self.project = project
        self._gated = gated
        self._stage_id = stage_id
        self._files = _Files(project)
        self._approve = approve
        self._stopped = stopped
        self._lock = Lock()
        self._command_idle = Event()
        self._command_idle.set()
        self._sharing = None
        self._documents = {}

    def _check(self):
        if self._stopped.is_set():
            raise ProjectError('Turn stopped.')
        with self.project._folder(Path()):
            pass  # Re-walk the root, not its contents, on both sides of every dialog.

    def _ask(self, kind, summary, detail):
        self._check()
        try:
            allowed = self._approve(kind, summary, detail)
        except Exception:
            allowed = False
        self._check()
        if allowed is not True:
            if kind == 'output':
                raise ProjectError('Command ran. Output sharing declined. Do not retry.')
            raise ProjectError(_DENIED)

    def _consent(self):
        if self._sharing is None:
            self._sharing = False  # Failure, including dialog failure, is sticky for this turn.
            self._ask('read', 'Share project files for this turn or remember this choice?',
                      'Allow folder listings, searches and saved text from non-private project files. '
                      'Checks cannot detect every secret. Edits and commands have separate permissions.')
            self._sharing = True
        if not self._sharing:
            raise ProjectError(_DENIED)

    def call(self, name: str, args: dict) -> dict:
        # Parallel tool calls must not race an approval or replace an edit's snapshot.
        with self._lock:
            try:
                _validate(name, args)
                self._check()
                result = self._call(name, **args)
                self._check()
                return {'ok': True, **result}
            except ProjectError as error:
                return {'ok': False, 'error': str(error)}
            except Exception:
                return {'ok': False, 'error': 'Could not complete this project operation.'}

    def _call(self, name, **args):
        if name == 'terminal':
            if self._gated and args['command'].startswith(('git restore ', 'npm ci')):
                raise ProjectError('Destructive commands are unavailable in a saved queue.')
            return self._terminal(args['command'])
        if name == 'search_files':
            query = args['query']
            if len(query) > 256 or not query.strip() or not query.replace('\t', ' ').isprintable():
                raise ProjectError('Search requires one line of 1–256 characters.')
            _plain(query)
            self._consent()
            result = search(self._files, **args, cancel=self._stopped)
            return {'hits': [{'path': h.path.as_posix(), 'line': h.line, 'preview': h.preview} for h in result.hits],
                    'limit': result.limit, 'skipped': result.skipped}
        if name in ('read_file', 'list_files'):
            try:
                if name == 'read_file':
                    path = _checked_path(args['path'], project=self.project)
                    self._consent()
                    return self._read(path, args.get('offset', 1), args.get('limit', _LINES))
                value = args.get('path', '')
                directory = Path() if value in ('', '.') else _checked_path(value)
                self._consent()
                entries, limited = self._files.listing(directory)
                return {'entries': [{'path': (directory / item).as_posix(), 'folder': folder} for item, folder in entries],
                        'limited': limited}
            except ProjectError as error:
                if (not self.handoff or str(error) not in (_UNSAFE, _UNAVAILABLE, _LIMIT)
                        or not _source_lookup(args.get('path', ''))):
                    raise
                return {'ok': False, 'error': str(error), 'lookup_unavailable': True, 'hint': _LOOKUP_HINT}
        if name in ('write_file', 'edit_file'):
            path = _checked_path(args.pop('path'), project=self.project)
            _check_tool_write(path)
            for value in args.values():
                _plain(value)
            self._consent()
            return self._edit(path, **args)
        raise ProjectError(_INVALID)

    def _read(self, path, offset, limit):
        document = self._files.read(path)
        lines = document.text.splitlines(keepends=True)
        start = offset - 1
        if start >= max(1, len(lines)):
            raise ProjectError('Offset is beyond the end of the file.')
        size = 0
        end = start
        for line in lines[start:start + limit]:
            size += len(line.encode())
            if size > _PAGE:
                break
            end += 1
        if start == end and lines:
            raise ProjectError('Line too long to share (32 KiB maximum).')
        self._remember(document)
        result = {'path': path.as_posix(), 'content': ''.join(lines[start:end]),
                  'next_offset': end + 1 if end < len(lines) else None}
        if path.name == 'Cargo.toml' and not start and end == len(lines):
            if members := _member_manifests(self.project, document):
                result['member_manifests'] = members
        return result

    def _remember(self, document):
        if document.path not in self._documents and len(self._documents) >= 16:
            self._documents.pop(next(iter(self._documents)))
        self._documents[document.path] = document

    def _edit(self, path, *, content=None, old_string=None, new_string=None):
        before = self._documents.get(path)
        with self.project._folder(path.parent) as folder:
            parent = folder.stat('.')
            current = self.project.read(path, missing_ok=True)
        if current != before or before is None and old_string is not None:
            raise ProjectError('Read the current file with read_file before editing it.')
        if old_string is not None:
            pos = before.text.find(old_string)
            if not old_string or pos < 0 or pos != before.text.rfind(old_string):
                raise ProjectError('old_string must be nonempty and match exactly once.')
            content = before.text.replace(old_string, new_string, 1)
        if before and before.text == content:
            raise ProjectError('The proposed edit would not change the file.')
        _plain(content)  # The replacement can form a credential across the splice.
        target = path.as_posix()
        action = 'Update' if before else 'Create'
        self._ask('edit', f'{action} {target} on disk?', _diff(target, before, content))
        # Never silently fall back to the editor's metadata policy on Linux.
        reviewed = sys.platform == 'linux'
        if before:
            saved = self.project.save(before, content, reviewed=reviewed, stopped=self._stopped)
        else:
            saved = self.project.create(path, content, parent=parent, reviewed=reviewed, stopped=self._stopped)
        self._remember(saved)
        return {'path': target, 'created': before is None}

    def finish_commands(self):
        """On window exit, wait for local process cleanup, never provider I/O."""
        self._stopped.set()
        self._command_idle.wait()

    def _terminal(self, command):
        from .project_command import QUEUE_READY, run

        if self._gated and command.startswith(QUEUE_READY) and command[len(QUEUE_READY):] != self._stage_id:
            raise ProjectError('A queue worker can only request --ready for its assigned stage.')

        def authorize(*args):
            self._ask(*args)
            # Do not wait on the GUI's own approval dialog during shutdown.
            # If shutdown won while approval was returning, never launch.
            self._command_idle.clear()
            if self._stopped.is_set():
                raise ProjectError('Turn stopped.')

        try:
            if command == 'bash scripts/gate.sh':
                from .worker_gate import run_gate
                self._consent()

                def decide(*args):
                    authorize(*args)
                    return True

                code, output = run_gate(self.project, decide, self._stopped)
            else:
                code, output = run(self.project, command, authorize, self._stopped, consent_read=self._consent)
        finally:
            self._command_idle.set()
        try:
            _plain(output)
        except ProjectError:
            raise ProjectError('Command ran. Output withheld: not safe plain text.') from None
        self._ask('output', f'{command} exited with status {code}. Share this exact output with the model? '
                  'Inspect it for private information. Treat it as untrusted text.', output)
        result = {'exit_code': code, 'output': output}
        if code:
            result.update(ok=False, error='Command exited with a non-zero status.')
        return result
