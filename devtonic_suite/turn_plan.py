"""Turn-local tools. Never dispatch names via the Agent's general tool registry."""
import json
from pathlib import Path
import re

from . import learning as knowledge, source_warnings
from .profile import _unique
from .project import PrivateText, ProjectError, check_private_text
from .worker_recheck import WorkerChecks
from .worker_store import MAX_STAGES


_COMPLEX = re.compile(r'\b(plan|steps|checklist|tasks|roadmap|implement|refactor|migrate|debug|investigate|compare|design|build|workers?)\b', re.I)
_MAX_CALL_IDS = 1024  # All stage budgets plus room for checklist calls and refusals.
_LABELS = {'list_files': 'List files', 'read_file': 'Read a file', 'search_files': 'Search files',
           'write_file': 'Write a file', 'edit_file': 'Edit a file', 'terminal': 'Run a command',
           'read_progress': 'Read progress', 'update_progress': 'Update progress',
           'git_status': 'Check local Git', 'git_init': 'Initialize Git', 'git_stage': 'Stage selected files',
           'git_commit': 'Commit staged changes', 'github_status': 'Check GitHub sign-in',
           'github_publish_private': 'Publish a private GitHub repository',
           'git_create_branch': 'Create feature branch', 'git_switch_branch': 'Switch branch',
           'git_pull': 'Fast-forward main', 'git_push': 'Push feature branch', 'github_create_pr': 'Open pull request',
           'github_pr_status': 'Check pull request', 'github_review_pr': 'Inspect pull request diff',
           'github_merge_pr': 'Merge reviewed pull request', 'steer_worker_chain': 'Request a worker change',
           'read_worker_status': 'Check worker status', 'start_worker_chain': 'Request a background chain'}
_CHAIN = {'name': 'start_worker_chain',
          'description': 'Request native approval for background workers in order, each with a fresh session. '
                         'Only when explicitly asked. Review read_worker_status in a prior response when available. '
                         'Supply either steps with self-contained goals and checks, '
                         'or queue=true for a saved scripts/chain/queue.mjs gated project queue, never both. '
                         'A blocked stage is assigned for repair. Suite handles full gate verification. '
                         'Set workflow=true only for a requested branch, review and PR merge per stage. '
                         'Return immediately after dispatch; the app delivers the outcome separately.',
          'parameters': {'type': 'object', 'additionalProperties': False, 'required': [],
                         'properties': {'queue': {'type': 'boolean'}, 'workflow': {'type': 'boolean'},
                                        'steps': {'type': 'array', 'minItems': 1, 'maxItems': MAX_STAGES,
                                                  'items': {'type': 'string', 'maxLength': 4000}}}}}


def wants_plan(mode, text):
    return mode == 'always' or mode == 'auto' and bool(
        _COMPLEX.search(text) or len(text) > 600 or text.count('\n') >= 2 or text.count(';') >= 2)


class _ChecklistShape(ValueError):
    """A correctable checklist shape, never a rejected permission or private value."""


def _row_shape(item, *, partial=False):
    if (not isinstance(item, dict) or not item.keys() <= {'id', 'parent', 'content', 'status'}
            or not isinstance(item.get('id'), str) or not re.fullmatch(r'[\w.-]{1,64}', item['id'])):
        raise _ChecklistShape('Use id (1–64 letters, digits, _, . or -), content, status and optional parent only.')
    parent = item.get('parent')
    if parent is not None and (not isinstance(parent, str) or not re.fullmatch(r'[\w.-]{1,64}', parent)):
        raise _ChecklistShape('Omit parent or use another checklist item ID.')
    if (not partial or 'status' in item) and item.get('status') not in ('pending', 'in_progress', 'completed', 'cancelled'):
        raise _ChecklistShape('Use pending, in_progress, completed or cancelled for status.')
    if not partial or 'content' in item:
        text = item.get('content')
        if not isinstance(text, str) or not text.strip() or len(text) > 512 or not text.isprintable():
            raise ValueError
    return {key: value for key, value in item.items() if value is not None}


def _check_share(value, *, source=False):
    # Check strings before JSON escaping can conceal sensitive spans.
    if isinstance(value, str):
        from agent.redact import redact_sensitive_text
        check_private_text(value, source=source)
        if redact_sensitive_text(value, force=True, redact_url_credentials=True) != value:
            # Require the Agent's source check on the original (including any
            # registered values) AND the strict scan on all other assignments.
            view = source_warnings.references(value) if source else value
            if (view == value or redact_sensitive_text(value, code_file=True, force=True,
                                                        redact_url_credentials=True) != value
                    or redact_sensitive_text(view, force=True, redact_url_credentials=True) != view):
                raise PrivateText(value, 'Tool result withheld because it may contain private information.')
    elif isinstance(value, dict):
        for key, item in value.items():
            _check_share(key)
            _check_share(item, source=source and key == 'content' and isinstance(item, str))
    elif isinstance(value, (list, tuple)):
        for item in value:
            _check_share(item)


def _checklist_privacy(payload):
    # Scan every decoded key and value, including later rows and unknown fields.
    # Also catch credential assignments split across a JSON key and its value.
    _check_share(payload)
    text = json.dumps(payload, ensure_ascii=False, allow_nan=False)
    check_private_text(text)
    if re.search(r'<[/!]?\w|DEVTONIC_(?:ENV|SECRET)_REQUEST:', text, re.I):
        raise ValueError


def _row(item):
    # Journal restores validate individual rows, not an entire tool payload.
    _checklist_privacy(item)
    return _row_shape(item)


class TurnPlan:
    """The chat worker publishes immutable snapshots, never raw callbacks or reasoning."""
    def __init__(self):
        self.rows = []
        self.received = 0
        self._store = None
        self.project_tools = None
        self.learning = None
        self._queue_assignment = False
        self.schemas = []
        self.planning = True
        self.tool_attempted = False
        self.activity = []
        self.may_have_written = False
        self.edits = []
        self.tool_failed = False
        self._permanent = ''
        self.checks = WorkerChecks()
        self.checklist_error = ''
        self.unresolved_lookup = False
        self.launch_chain = None
        self.workflow = False
        self.worker_steer = None
        self.worker_updates = []
        self.chain_requested = False
        self.phase = ''
        self._calls = set()
        self._actions = 0
        self._discovery = 0
        self._writes = 0
        self.round_limit = None
        self.rounds_left = None

    def bind(self, project, approve, stopped, *, launch_chain=None, gated=False, stage_id=None,
             desktop_commands=False, progress=False, git_setup=False, custom_worker=False,
             learning=False, strict_learning=False, managed=False):
        from .project_tools import ProjectTools

        def ask(kind, summary, detail):
            previous, self.phase = self.phase, 'Waiting for approval…'
            try:
                return not stopped.is_set() and approve(kind, summary, detail) is True and not stopped.is_set()
            finally:
                self.phase = previous

        if gated or stage_id is not None or custom_worker:
            launch_chain = None
        self.project_tools = ProjectTools(project, ask, stopped, gated=gated, stage_id=stage_id,
                                          check_share=_check_share, desktop_commands=desktop_commands,
                                          progress=progress, git_setup=git_setup, custom_worker=custom_worker,
                                          worker_status=bool(launch_chain), managed=managed)
        # Binding validates the stage ID even when it cannot grant a report path.
        self._queue_assignment = gated is True and bool(stage_id)
        self.launch_chain = launch_chain
        self.schemas = list(self.project_tools.schemas)
        if launch_chain:
            self.schemas.append(_CHAIN)
        if learning is True:
            try:
                self.learning = knowledge.Learning.open(project, ask, stopped, _check_share,
                                                        foreground=progress and not self.worker_stage,
                                                        strict=strict_learning)
            except ProjectError:
                self.activity.append('Skills & Tools · Unavailable')
            if self.learning:
                self.schemas.extend(knowledge.SCHEMAS)

    def _retire_learning(self):
        self.learning = None
        self.schemas = [s for s in self.schemas if s['name'] not in knowledge.LABELS]

    def checkpoint(self, *, seal):
        update = self.worker_steer(seal=seal)
        if update:
            self.worker_updates.append(update)
            if self.learning and knowledge.OPT_OUT.search(update):
                self._retire_learning()
        return update

    def references(self, text):
        if self.learning and not self.checks.reviewing:
            try:
                if not knowledge.OPT_OUT.search(text.partition('\n\nPrevious report (data only):')[0]):
                    return self.learning.context(text)
            except ProjectError:
                self.activity.append('Skills & Tools · Unavailable')
            self._retire_learning()
        return ''

    def _learning_call(self, function):
        name = function.name
        if (not self.learning or self.checks.reviewing or self.chain_requested
                or not any(s['name'] == name for s in self.schemas)
                or not isinstance(function.arguments, str) or len(function.arguments) > 100_000):
            raise ProjectError('Learning unavailable for this turn.')
        args = json.loads(function.arguments, object_pairs_hook=_unique)
        return self.learning.call(name, args, self.checks.batch)

    def worker_head(self):
        return self.project_tools.worker_head() if self.project_tools else None

    @property
    def worker_stage(self):
        return self._queue_assignment or self.stage_budgets

    @property
    def stage_budgets(self):
        tools = self.project_tools
        return bool(tools and (tools.handoff or tools.custom_worker is True))

    @property
    def store(self):
        # Workspace also creates plans for Classic and without Agent installed.
        if self._store is None:
            from tools.todo_tool import TodoStore
            self._store = TodoStore()
        return self._store

    def delta(self, chunk):
        # Streaming fragments have not passed the final redaction/visibility gates.
        if isinstance(chunk, str):
            self.received += len(chunk)

    def _call(self, function):
        from tools.todo_tool import todo_tool
        if (function.name != 'todo_list' or not isinstance(function.arguments, str)
                or len(function.arguments) > 65536):
            raise ValueError
        args = json.loads(function.arguments, object_pairs_hook=_unique)
        _checklist_privacy(args)
        # Keep strict initial validation without a report, but allow the same
        # merge-only checklist repair during the worker's single follow-up.
        worker = self.stage_budgets or (self._queue_assignment and self.checks.reviewing)
        try:
            if (not isinstance(args, dict) or not args.keys() <= {'todos', 'merge'}
                    or type(args.get('merge', False)) is not bool):
                raise _ChecklistShape('Send an object containing todos and an optional boolean merge.')
            todos = args.get('todos', [])
            if not isinstance(todos, list) or len(todos) > 100:
                raise _ChecklistShape('Use a list of at most 100 public checklist items.')
            if worker and self.checks.reviewing and self.rows and 'todos' in args and not args.get('merge'):
                raise _ChecklistShape('Keep the existing stage checklist. Update verified items by ID with merge=true.')
            for item in todos:
                # During merge an empty parent means detach, not leave unchanged.
                if worker and isinstance(item, dict) and item.get('parent') == '':
                    item['parent'] = None
                _row_shape(item, partial=args.get('merge', False))
        except _ChecklistShape as error:
            if not worker:
                raise
            self.checklist_error = 'Update checklist: ' + str(error)
            return json.dumps({'error': self.checklist_error})

        # Only public input errors are correctable. Validate reads as well as
        # writes, but never publish a read or use it to clear an earlier error.
        result = todo_tool(**args, store=self.store) if 'todos' in args else todo_tool(store=self.store)
        data = json.loads(result, object_pairs_hook=_unique)
        if not isinstance(data, dict) or 'error' in data or not isinstance(data.get('todos'), list):
            raise ValueError
        _checklist_privacy(data)
        rows = [_row_shape(row) for row in data['todos']]
        if 'todos' in args:
            self.rows = rows
            if worker and todos:
                self.checklist_error = ''
        return result

    @property
    def tool_failure(self):
        entries = [issue.entry for issue in self.checks.pending.values()]
        return '\n'.join(dict.fromkeys([*self._permanent.splitlines(), *entries]))[:1400]

    def correction(self, answer):
        if self.worker_stage and (not self._permanent or self.checks.explain) and self.tool_attempted:
            return self.checks.feedback(self, answer, _check_share)

    def _failure(self, name, reason, *, args=None, data=None):
        if name in ('github_review_pr', 'github_merge_pr') and self.project_tools:
            self.project_tools.reviewed_pr = None
        if self.learning:
            self.learning.failed(name, args, data, self.checks.batch)
        if name == 'read_worker_status' and self.project_tools:
            # Rejections outside ProjectTools (malformed IDs, JSON, withheld results) also retire the old head.
            self.project_tools.invalidate_worker_status()
        # Show distinct, fixed tool errors rather than letting one early
        # lookup hide later refusals. Never put arguments or output in the public error.
        label = _LABELS.get(name, 'Project tool') if isinstance(name, str) else 'Project tool'
        if name == 'todo_list':
            label = 'Update checklist'
        entry = f'{label}: {reason}'
        self.tool_failed = True
        self.checks.explain = None
        if self.stage_budgets and data is not None and not self._permanent:
            hint = self.checks.record(name, args, data, entry, self.project_tools.project, _check_share,
                                      desktop=self.project_tools.desktop_commands is True)
            if hint:
                data['worker_guidance'] = hint
                return
        if entry not in self._permanent.splitlines():
            self._permanent = (self._permanent + '\n' + entry).lstrip()[:1400]
        if self.stage_budgets and data is not None:
            if name == 'terminal' and type(data.get('exit_code')) is int:
                reason = 'The command ran but failed. This is not a permission denial. Do not replay side effects.'
            else:
                reason = 'This action blocks completion. Do not retry it or bypass a refusal.'
            data['worker_guidance'] = reason + ' Report STATUS: BLOCKED with the cause, saved work and next safe action.'

    def _claim_id(self, call_id):
        # A rejected request still has a result in Agent history. Never evict
        # its ID or let it move to another tool, including the checklist.
        if not isinstance(call_id, str) or not 0 < len(call_id) <= 256:
            raise ProjectError('Invalid tool call ID. No action was taken.')
        if call_id in self._calls:
            raise ProjectError('Repeated tool call ID. No action was repeated. Check the previous result.')
        if len(self._calls) >= _MAX_CALL_IDS:
            raise ProjectError('Tool request limit reached. Answer without tools.')
        self._calls.add(call_id)

    def _reserve(self, name):
        from .project_tools import MAX_ACTIONS, MAX_DISCOVERY

        # Custom and assigned queue stages can inventory a large project and
        # still edit and verify it. Ordinary chat retains one aggregate limit.
        if self.stage_budgets and name in ('list_files', 'read_file', 'search_files'):
            if self._discovery >= MAX_DISCOVERY:
                raise ProjectError('Stage discovery limit reached. Stop exploring and report the blocker.')
            self._discovery += 1
            return 'discovery', MAX_DISCOVERY - self._discovery
        if self.stage_budgets and name in ('write_file', 'edit_file'):
            if self._writes >= MAX_ACTIONS:
                raise ProjectError('Stage edit limit reached. Report unfinished changes; no edit was made.')
            self._writes += 1
            return 'edit', MAX_ACTIONS - self._writes
        if self._actions >= MAX_ACTIONS:
            if self.stage_budgets:
                raise ProjectError('Stage command action limit reached. Report unverified checks; nothing ran.')
            raise ProjectError('Project action limit reached. Report the blocker; no action was taken.')
        self._actions += 1
        return 'action', MAX_ACTIONS - self._actions

    def _project_call(self, function):
        from agent.redact import redact_sensitive_text

        name, raw = function.name, function.arguments
        if self.chain_requested:
            raise ProjectError('Chain request already decided. Report the decision without further project actions.')
        if (not self.project_tools or name not in _LABELS and name != knowledge.RUN
                or not any(s['name'] == name for s in self.schemas)
                or not isinstance(raw, str) or len(raw) > 800_000):
            raise ValueError
        helper = name == knowledge.RUN
        if helper and (not self.learning or self.checks.reviewing):
            raise ProjectError('Saved tools are unavailable for this turn.')
        # Resolve to a regular terminal call before any budgeting, rechecks or
        # execution. A saved tool is never a permission or a second runner.
        if helper:
            name = 'terminal'
        bucket, remaining = self._reserve(name)
        args = json.loads(raw, object_pairs_hook=_unique)
        if not isinstance(args, dict):
            raise ValueError
        if helper:
            args = {'command': self.learning.command(args, self.checks.batch)}
        label = knowledge.LABELS[knowledge.RUN] if helper else _LABELS[name]
        self.phase = label + '…'
        status = 'Not completed'
        try:
            if name in ('write_file', 'edit_file', 'update_progress', 'terminal', 'git_init', 'git_stage',
                        'git_commit', 'github_publish_private', 'git_create_branch', 'git_switch_branch',
                        'git_pull', 'git_push', 'github_create_pr', 'github_merge_pr'):
                self.may_have_written = True
            if name == 'start_worker_chain':
                from .worker_store import steps_for
                if not self.launch_chain:
                    raise ValueError
                self.worker_head()  # Reject failed checks before consuming the turn's one chain decision.
                self.workflow = args.pop('workflow', False)
                if type(self.workflow) is not bool:
                    raise ValueError
                if args.keys() == {'steps'}:
                    steps = steps_for(args['steps'])
                elif args.keys() == {'queue'} and args['queue'] is True:
                    steps = None
                else:
                    raise ValueError
                for step in steps or []:
                    if redact_sensitive_text(step, force=True, redact_url_credentials=True) != step:
                        raise ValueError
                self.chain_requested = True
                self.phase = 'Waiting for chain approval…'
                run = self.launch_chain(steps)
                data = {'run': run, 'status': 'dispatched', 'message': 'Not finished. Report the launch only.'}
            else:
                if self.checks.reviewing and self._permanent:
                    raise ProjectError('Correction stopped. Report the blocker without additional actions.')
                self.checks.before_call(name, args)
                if helper:
                    data = self.project_tools.call(name, args, guard=self.learning.current)
                else:
                    data = self.project_tools.call(name, args)
                if self.stage_budgets and remaining <= 10:
                    data[f'{bucket}_calls_remaining'] = remaining
            source = (name == 'read_file' and data.get('ok') is True and data.get('path') == args.get('path')
                      and isinstance(data.get('path'), str) and source_warnings.is_source(Path(data['path'])))
            _check_share(data, source=source)
            result = json.dumps(data, allow_nan=False, ensure_ascii=False)
            if len(result) > 400_000:
                raise ProjectError('Tool result too large. Request a smaller range.')
            if 'error' not in data:
                status = 'Exit 0 · output withheld' if data.get('output_withheld') else 'Done'
                if self.stage_budgets and self.checks.verify(name, args, data):
                    self.tool_failed = bool(self._permanent or self.checks.pending)
                    status = 'Correction verified'
                    data['worker_guidance'] = ('Correction verified. The earlier error no longer blocks this check. '
                                               'Do not repeat it. Verify all other requirements before reporting DONE.')
                if name in ('edit_file', 'write_file') and data.get('ok') and data.get('path'):
                    self.edits = [*self.edits, data['path']]
                    if self.unresolved_lookup and data['path'] == self.project_tools.handoff:
                        self.unresolved_lookup = False
            elif (name in ('read_file', 'list_files') and self.project_tools.custom_worker
                  and data.get('optional_input') is True):
                # No bytes or edit authority. Never clear a previous failure.
                status = 'Unavailable'
            elif name in ('read_file', 'list_files') and data.get('lookup_unavailable') is True:
                # Only a subsequent save of this stage's own report can resolve
                # discovery. Never erase a failed action or a declined decision.
                status = 'Unavailable'
                self.unresolved_lookup = True
            else:
                reason = data['error']
                if name == 'terminal':
                    from .project_command import _INVALID
                    if type(data.get('exit_code')) is int:
                        status = f"Exit {data['exit_code']}"
                        # Fixed labels only. Never put command text or output in the journal.
                        family = {'git': 'Git', 'make': 'Make', 'cargo': 'Cargo', 'npm': 'npm',
                                  'python': 'Python', 'node': 'Node', 'blood': 'Blood'}.get(
                                      args.get('command', '').partition(' ')[0])
                        if family:
                            reason = f'{family}: {reason}'
                    elif data['error'] == _INVALID:
                        status = 'Unsupported command'
                self._failure(name, reason, args=args, data=data)
            if 'worker_guidance' in data:
                result = json.dumps(data, allow_nan=False, ensure_ascii=False)
            if self.learning:
                self.learning.observe(name, args, data, self.checks.batch, status == 'Correction verified')
            return result
        finally:
            self.phase = ''
            self.activity = [*self.activity[-19:], f'{label} · {status}']

    def execute(self, message, messages, task_id, api_call_count=0):
        self.checks.batch += 1
        if self.round_limit and api_call_count:
            self.rounds_left = max(0, self.round_limit - api_call_count)
        # Pair every result with its originating call, including invalid names.
        refreshed_tracker = False
        calls = tuple(message.tool_calls)
        # All arguments in this response predate the status result, in either order.
        checking_workers = any(getattr(getattr(t, 'function', None), 'name', None) == 'read_worker_status'
                               for t in calls)
        reviewing_pr = any(getattr(getattr(t, 'function', None), 'name', None) == 'github_review_pr' for t in calls)
        for tool in calls:
            # Even a call rejected before it produces activity is in Agent history.
            self.tool_attempted = True
            call_id = getattr(tool, 'id', None)
            function = getattr(tool, 'function', None)
            name = getattr(function, 'name', None)
            try:
                self._claim_id(call_id)
                if name in ('start_worker_chain', 'steer_worker_chain') and checking_workers:
                    raise ProjectError('Review the read_worker_status result before acting in a separate response.')
                if name == 'github_merge_pr' and reviewing_pr:
                    raise ProjectError('Review the pull request diff before proposing a merge in a separate response.')
                # One assistant response chooses all its arguments before it sees
                # any result. A refresh must not reauthorize an old row index.
                if name == 'read_progress':
                    refreshed_tracker = True
                elif name == 'update_progress' and refreshed_tracker:
                    raise ProjectError('Review the read_progress result before updating in a separate response.')
                if name == 'todo_list' and self.planning:
                    result = self._call(function)
                elif (self.learning and not self.checks.reviewing and isinstance(name, str)
                      and name in knowledge.LABELS and name != knowledge.RUN):
                    # Optional library maintenance must not clear or create a
                    # project check failure. Actual commands use _project_call.
                    try:
                        data = self._learning_call(function)
                    except ProjectError as error:
                        data = {'ok': False, 'error': str(error)}
                    except (ValueError, RecursionError, TypeError):
                        data = {'ok': False, 'error': 'Invalid learning request.'}
                    status = 'Done' if data.get('ok') else 'Unavailable'
                    self.activity = [*self.activity[-19:], f'{knowledge.LABELS[name]} · {status}']
                    result = json.dumps(data, ensure_ascii=False)
                else:
                    result = self._project_call(function)
            except ProjectError as error:
                self._failure(name, str(error))
                result = json.dumps({'error': str(error)})
            except Exception:
                # Never include arguments, raw exceptions or command output here.
                reason = 'Unsupported, repeated or invalid tool request. Do not retry unchanged.'
                if name == 'todo_list':
                    reason = ('Use short public single-line tasks without markup or private data.' if self.planning
                              else 'Checklist updates are disabled for this turn.')
                self._failure(name, reason)
                result = json.dumps({'error': reason})
            if self.rounds_left is not None and self.rounds_left <= 3 and self.stage_budgets:
                data = json.loads(result)
                if isinstance(data, dict):
                    data['model_rounds_remaining'] = self.rounds_left
                    result = json.dumps(data, ensure_ascii=False)
            messages.append({'role': 'tool', 'tool_call_id': call_id, 'name': name, 'content': result})
        # All calls in a model response predate this instruction. Deliver it
        # only after pairing their replies, never in the middle of a batch.
        if self.worker_steer and not self.checks.reviewing:
            update = self.checkpoint(seal=False)
            if update:
                messages.append({'role': 'user', 'content': update})
