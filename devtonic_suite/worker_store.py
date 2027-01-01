"""One active chain per verified folder and profile. Never execute a journal entry."""
from contextlib import contextmanager, ExitStack
import os
from pathlib import Path
import re
from secrets import token_hex
import stat
from time import time

from . import worker_steering, worker_tasks, workspace_store as files
from .profile import public_route
from .project import MissingFile, ProjectError, _safe, check_private_text
from .worker_profile import BUSY, profile_access


ACTIVE = ('starting', 'running', 'pausing', 'paused', 'gate', 'stopping')
FINAL = ('done', 'failed', 'stopped', 'interrupted')
RECOVERABLE = ('failed', 'interrupted')
MAX_STAGES = 32
_LIMIT = 2 * 1024 * 1024
_KEEP = 12
_BAD = 'Cannot verify this worker record. Check the project and profile.'
_STALE = 'Worker status changed. Check Workers before trying again.'
# v2 readers require a nonempty label list and reject additional fields. Reserve
# a host-only phase until queue_labels installs the actual assignments. Older
# rows have no such marker; their labels alone cannot identify a queue.
_QUEUE_SELECTION = 'Queue selection'


def queue_unselected(row):
    return row.get('phase') == _QUEUE_SELECTION


def run_id(value):
    return isinstance(value, str) and bool(re.fullmatch('[0-9a-f]{32}', value))


def _queue_presence(project):
    from .project_command import QUEUE_SCRIPT
    script = Path(QUEUE_SCRIPT)
    try:
        with project._folder(script.parent) as folder:
            try:
                info = folder.stat(script.name)
            except FileNotFoundError:
                return 'missing'
            if _safe(info, project.identity[0]) and stat.S_ISREG(info.st_mode):
                return 'present'
    except MissingFile:
        return 'missing'
    except ProjectError:
        pass  # An unverified path must never be described as missing.
    return 'unavailable'


def worker_status(project):
    return worker_status_snapshot(project)[0]


def worker_status_snapshot(project):
    # Use the same lease reconciliation as Workers. Never return journal prose to Chat.
    rows = WorkerStore(project).rows()
    view = {'active_run': rows[0]['id'] if rows and rows[0]['status'] in ACTIVE else None,
            'runs': [dict(id=row['id'], status=row['status'], completed=len(row['results']),
                          total=None if queue_unselected(row) else len(row['labels'])) for row in rows],
            'queue_script': _queue_presence(project)}
    if rows and 'steering' in rows[0]:
        view['runs'][0]['steering'] = {k: v for k, v in rows[0]['steering'].items() if k != 'pr'}
    return view, journal_head(rows)


def valid_request(name, args):
    if name == 'workers.steer':
        return worker_steering.valid(args)
    if name in ('workers.start', 'workers.queue', 'workers.startRecovered') and args.get('workflow') is True:
        args = {k: v for k, v in args.items() if k != 'workflow'}
    if name in ('workers.recover', 'workers.startRecovered'):
        fields = {'id', 'version', 'provider', 'model', 'run', 'revision', 'status'}
        if name == 'workers.startRecovered':
            fields.add('steps')
        return (args.keys() == fields and isinstance(args.get('steps', []), list)
                and run_id(args['run']) and args['status'] in RECOVERABLE
                and all(type(args[k]) is int and 0 <= args[k] < 2**53 for k in ('id', 'version', 'revision'))
                and bool(public_route(args['provider'], args['model'])))
    if name in ('workers.start', 'workers.queue'):
        return (args.keys() == {'id', 'version', 'provider', 'model'} | ({'steps'} if name == 'workers.start' else set())
                and type(args['id']) is int and type(args['version']) is int
                and isinstance(args.get('steps', []), list) and bool(public_route(args['provider'], args['model'])))
    if name == 'workers.stop':
        return args.keys() == {'run'} and run_id(args['run'])
    return (name in ('workers.pause', 'workers.resume') and args.keys() == {'run', 'revision'}
            and run_id(args['run']) and type(args['revision']) is int and 0 <= args['revision'] < 2**53)


def _plain_shape(value, limit):
    return (isinstance(value, str) and len(value) <= limit and bool(value.strip())
            and value.replace('\n', '').replace('\t', '').isprintable())


def _plain(value, limit):
    if not _plain_shape(value, limit):
        return False
    check_private_text(value)
    value.encode('utf-8')
    return True


def valid_steps_shape(steps):
    return (isinstance(steps, list) and 1 <= len(steps) <= MAX_STAGES
            and all(_plain_shape(s, 4000) for s in steps) and sum(len(s.encode()) for s in steps) <= 100_000)


def check_step_content(steps):
    for step in steps:
        check_private_text(step)


def steps_for(steps):
    if not valid_steps_shape(steps):
        raise ProjectError('Use 1–32 plain text stages, up to 4,000 characters each and 100 KB total.')
    check_step_content(steps)
    return [s.strip() for s in steps]


def stage_labels(steps):
    return [s.split('\n', 1)[0][:100] for s in steps]


def _validate(rows):
    if not isinstance(rows, list) or len(rows) > _KEEP:
        raise ProjectError(_BAD)
    seen = set()
    for i, row in enumerate(rows):
        if (not isinstance(row, dict) or row.keys() - {'tasks', 'directions'} != {'id', 'revision', 'status', 'started', 'ended',
                'provider', 'model', 'labels', 'results', 'phase', 'files', 'detail'}
                or not run_id(row['id']) or row['id'] in seen
                or not public_route(row['provider'], row['model']) or row['status'] not in ACTIVE + FINAL
                or i and row['status'] in ACTIVE or (row['status'] in FINAL) != bool(row['ended'])
                or not all(type(row[k]) is int and 0 <= row[k] < 2**53 for k in ('started', 'ended', 'revision'))
                or not isinstance(row['labels'], list) or not 1 <= len(row['labels']) <= MAX_STAGES
                or not all(_plain(label, 100) for label in row['labels'])
                or not isinstance(row['results'], list) or len(row['results']) > len(row['labels'])
                or (row['status'] == 'done') != (len(row['results']) == len(row['labels']))
                or not all(_plain(result, 4000) for result in row['results'])
                or not isinstance(row['files'], list) or len(row['files']) > 32
                or not all(_plain(path, 256) for path in row['files'])
                or row['phase'] != '' and not _plain(row['phase'], 160)
                or queue_unselected(row) and (len(row['labels']) != 1 or row['results'] or 'tasks' in row
                                              or row['status'] in ('pausing', 'paused', 'gate'))
                or row['detail'] != '' and not _plain(row['detail'], 4000)
                or 'tasks' in row and not worker_tasks.valid(row)
                or 'directions' in row and (queue_unselected(row) or not worker_steering.valid_state(row))):
            raise ProjectError(_BAD)
        seen.add(row['id'])
    if worker_tasks.history_size(rows) > worker_tasks.HISTORY_BYTES:
        raise ProjectError(_BAD)


def _finish(row, state, detail=''):
    # Keep host notices separate from completed handoffs, which pass verbatim
    # to the next stage. Never let a later empty detail erase a notice.
    if row['detail']:
        detail = '\n'.join(filter(None, (row['detail'], detail)))
        if len(detail) > 4000:
            detail = detail[:3999] + '…'
    row.update(status=state, detail=detail, ended=int(time()), phase=_QUEUE_SELECTION if queue_unselected(row) else '')
    worker_steering.retire(row)


def _expire_start(row):
    if not 0 <= time() - row['started'] < 60:
        _finish(row, 'interrupted', 'The worker never confirmed startup. Check before retrying.')


def _journal(raw, key):
    data = files._decode(raw) if raw is not None else {'project': key, 'runs': []}
    if data.keys() != {'project', 'runs'} or data['project'] != key or not isinstance(data['runs'], list):
        raise ProjectError(_BAD)
    return data


def _save_journal(area, folder, name, data, revision, raw, *, cancel=None):
    encoded = files._encode(data, _LIMIT * 2)
    if encoded == raw:
        return raw
    rows = data['runs']
    # Never drop the live run to make space for an older report.
    while len(rows) > 1 and (len(encoded) > _LIMIT or worker_tasks.history_size(rows) > worker_tasks.HISTORY_BYTES):
        rows.pop()
        encoded = files._encode(data, _LIMIT * 2)
    _validate(rows)
    area._publish(folder, name, data, revision, _LIMIT, before_replace=cancel)
    return bytes(encoded)


def check_reservations(area, folder):
    """Under exclusive profile and catalog locks, only unclaimed launches can still start."""
    with os.scandir(folder.fd if folder.fd is not None else folder.path) as entries:
        names = [entry.name for entry in entries if re.fullmatch(r'v2-[0-9a-f]{32}\.json', entry.name.lower())]
    for name in names:
        raw, revision = files._read(folder, name, _LIMIT)
        data = _journal(raw, name.lower().removesuffix('.json'))
        rows = data['runs']
        if not rows or rows[0].get('status') != 'starting':
            continue
        _validate(rows)
        _expire_start(rows[0])
        if rows[0]['status'] == 'starting':
            raise ProjectError(BUSY)
        # Retire before allowing a write, even if the clock later rolls back.
        rows[0]['revision'] += 1
        _save_journal(area, folder, name, data, revision, raw)


def _control_state(row):
    # A handoff can stay 'running'. Activity and edited files never change the target.
    return (row['status'], len(row['results']), tuple(row['labels']), queue_unselected(row),
            row.get('directions', {}).get('serial'))


def journal_head(rows):
    # An empty journal is a specific snapshot, not an unchecked reservation.
    if not rows:
        return ()
    row = rows[0]
    return row['id'], row['revision'], row['status']


class WorkerStore(worker_steering.Steering, files.WorkspaceStore):
    """Serialize transitions separately from the child-held OS liveness lease."""
    def __init__(self, project):
        super().__init__()
        self._path = self._path.with_name('workers')
        self.project = project
        self.identity = files._root(project)
        if not self.identity[-1]:
            raise ProjectError('Worker chains require a stable project folder identity.')
        self._lease = None
        self._validated = None

    def _check(self):
        super()._check()
        if str(self._path.parent) != os.environ.get('HERMES_HOME') or files._root(self.project) != self.identity:
            raise ProjectError(_BAD)

    @contextmanager
    def _transaction(self, *, start=False, cancel=None):
        with self._access() as folder:
            # _key includes the private profile scope. _check verifies the chosen
            # path separately; two spellings of one folder must also share a lease.
            key = 'v2-' + self._key({'path': '', 'identity': self.identity})
            name, lock = key + '.json', key + '.lock'
            raw, revision = files._read(folder, name, _LIMIT)
            if raw is None or start:
                # Pre-release filenames hashed the path. An older chain under
                # another spelling cannot be ruled out by probing this path alone.
                with os.scandir(folder.fd if folder.fd is not None else folder.path) as entries:
                    if any(re.fullmatch(r'[0-9a-f]{32}\.json', entry.name) for entry in entries):
                        raise ProjectError('Finish any older chains and archive this profile’s legacy worker records first.')
            data = _journal(raw, key)
            rows = data['runs']
            # Re-read under the private file and lease checks on every poll. Skip
            # repeated text scans only for identical bytes, never on mtime alone.
            if raw != self._validated:
                _validate(rows)
                self._validated = raw
            row = rows[0] if rows and rows[0]['status'] in ACTIVE else None
            before = _control_state(row) if row else None
            if self._lease:
                files._check_lock(folder, lock, self._lease)
            elif row:
                if row['status'] == 'starting':
                    _expire_start(row)
                else:
                    probe = files._lock(folder, lock)
                    if probe:
                        probe.close()
                        _finish(row, 'interrupted', 'Worker exited without a report. Check changes before retrying.')
            yield rows, folder, lock
            self._check()
            if row and _control_state(row) != before:
                row['revision'] += 1
                for i, stage in enumerate(row.get('tasks', ())):
                    if stage and not worker_tasks.can_report(row, i):
                        stage['live'] = False
            if raw is None and not start:
                return
            self._validated = _save_journal(self, folder, name, data, revision, raw, cancel=cancel)

    def rows(self):
        with self._transaction() as (rows, _, __):
            pass  # Project only after closing the transaction; never persist the public view.
        return [worker_steering.project_row(row) for row in rows]

    def reserve(self, provider, model, steps, *, check=None, expected_head=None, expected_report=None):
        labels = ['Read the project queue'] if steps is None else stage_labels(steps_for(steps))
        phase = _QUEUE_SELECTION if steps is None else ''
        # Hand off from the final consent check to the durable starting row.
        with profile_access():
            if check is not None:
                check()
            with self._transaction(start=True) as (rows, _, __):
                # Recovery also depends on the exact handoffs, not just the control revision.
                if (expected_head is not None and journal_head(rows) != expected_head
                        or expected_report is not None and (not rows or rows[0] != expected_report)):
                    raise ProjectError(_STALE)
                if rows and rows[0]['status'] in ACTIVE:
                    raise ProjectError('A worker chain is already active in this project. Open Workers.')
                run = token_hex(16)
                rows.insert(0, dict(id=run, revision=0, status='starting', started=int(time()), ended=0,
                                    provider=provider, model=model, labels=labels, results=[], phase=phase, files=[], detail=''))
                del rows[_KEEP:]
                return run

    @contextmanager
    def claim(self, run):
        with ExitStack() as held:
            held.enter_context(profile_access())
            with self._transaction() as (rows, folder, lock):
                if not rows or rows[0]['id'] != run or rows[0]['status'] != 'starting':
                    raise ProjectError(_STALE)
                lease = files._lock(folder, lock)
                if not lease:
                    raise ProjectError(_STALE)
                held.enter_context(lease)
                rows[0]['status'] = 'running'
            self._lease = lease
            try:
                yield
            finally:
                self._lease = None

    @contextmanager
    def _active(self, run, *, stage=False, cancel=None):
        with self._transaction(cancel=cancel) as (rows, _, __):
            if (not rows or rows[0]['id'] != run or rows[0]['status'] not in ACTIVE
                    or stage and queue_unselected(rows[0])):
                raise ProjectError(_STALE)
            yield rows[0]

    def control(self, run, action, revision=None):
        with self._active(run) as row:
            if action != 'stop' and (type(revision) is not int or revision != row['revision']):
                raise ProjectError(_STALE)
            status = row['status']
            if action == 'stop' and status == 'starting':
                _finish(row, 'stopped')
            elif action == 'stop' and status != 'stopping':
                row['status'] = 'stopping'
            elif action == 'pause' and status == 'running' and len(row['results']) + 1 < len(row['labels']):
                row['status'] = 'pausing'
            elif action == 'resume' and status in ('pausing', 'paused', 'gate'):
                row['status'] = 'running'
                row['phase'] = ''
            else:
                raise ProjectError(_STALE)

    def queue_labels(self, run, labels):
        with self._active(run) as row:
            if not self._lease or row['status'] != 'running' or row['results'] or row.get('tasks'):
                raise ProjectError(_STALE)
            row.update(labels=[s[:100] for s in labels], phase='')

    def wait_for_gate(self, run, *, reason='Full gate not run. Verify externally and recheck, or stop and restart the saved queue.'):
        with self._active(run, stage=True) as row:
            if not self._lease or row['status'] not in ('running', 'pausing'):
                raise ProjectError(_STALE)
            pause = row['status'] == 'pausing'
            row.update(status='gate', phase=reason)
            return pause

    def progress(self, run, phase, paths):
        with self._active(run) as row:
            # Activity can neither mark nor resolve a queue reservation.
            if not queue_unselected(row) and phase != _QUEUE_SELECTION:
                row['phase'] = phase
            row['files'] = list(dict.fromkeys([*row['files'], *paths]))[:32]
            return row['status']

    def record_tasks(self, run, index, tasks, *, live):
        with self._active(run, stage=True) as row:
            if row['status'] == 'stopping':
                return  # A late reply must not replace the last observed checklist.
            if not self._lease or type(index) is not int or not worker_tasks.can_report(row, index):
                raise ProjectError(_STALE)
            # Labels, not results, include the active or failed stage. An older
            # report without this optional field is still a complete record.
            stages = row.setdefault('tasks', [None] * len(row['labels']))
            if stages[index] and not stages[index]['live']:
                raise ProjectError(_STALE)  # Resuming a gate never reopens the Agent turn.
            stages[index] = worker_tasks.snapshot(tasks, live=live)

    def complete_step(self, run, result, *, pause=False):
        with self._active(run, stage=True) as row:
            if row['status'] == 'stopping':
                _finish(row, 'stopped')
            elif not self._lease or row['status'] not in ('running', 'pausing'):
                raise ProjectError(_STALE)
            else:
                worker_steering.advance(row)
                row['results'].append(result)
                row['phase'] = ''
                if len(row['results']) == len(row['labels']):
                    _finish(row, 'done')
                elif pause or row['status'] == 'pausing':
                    row['status'] = 'paused'
            return row['status']

    def fail(self, run, detail):
        with self._active(run) as row:
            if row['status'] == 'stopping':
                _finish(row, 'stopped')
            else:
                _finish(row, 'failed', detail)
