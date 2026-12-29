"""Turn-local tools. Never dispatch names via the Agent's general tool registry."""
import json
import re

from .profile import _unique
from .project import ProjectError, check_private_text


_COMPLEX = re.compile(r'\b(plan|steps|checklist|tasks|roadmap|implement|refactor|migrate|debug|investigate|compare|design|build)\b', re.I)
_LABELS = {'list_files': 'List files', 'read_file': 'Read a file', 'search_files': 'Search files',
           'write_file': 'Write a file', 'edit_file': 'Edit a file', 'terminal': 'Run a command'}


def wants_plan(mode, text):
    return mode == 'always' or mode == 'auto' and bool(
        _COMPLEX.search(text) or len(text) > 600 or text.count('\n') >= 2 or text.count(';') >= 2)


def _row(item, *, partial=False):
    from agent.redact import redact_sensitive_text

    if (not isinstance(item, dict) or not item.keys() <= {'id', 'parent', 'content', 'status'}
            or not isinstance(item.get('id'), str) or not re.fullmatch(r'[\w.-]{1,64}', item['id'])):
        raise ValueError
    parent = item.get('parent')
    if parent is not None and (not isinstance(parent, str) or not re.fullmatch(r'[\w.-]{1,64}', parent)):
        raise ValueError
    if (not partial or 'status' in item) and item.get('status') not in ('pending', 'in_progress', 'completed', 'cancelled'):
        raise ValueError
    if not partial or 'content' in item:
        text = item.get('content')
        if (not isinstance(text, str) or not text.strip() or len(text) > 512 or not text.isprintable()
                or re.search(r'<[/!]?\w|DEVTONIC_(?:ENV|SECRET)_REQUEST:', text, re.I)):
            raise ValueError
    # Apply the same forced boundary as Session's final answer. Reject rather
    # than mask: replacing an ID could join two unrelated checklist items.
    for value in (item['id'], parent, item.get('content')):
        if value is not None:
            check_private_text(value)
            if redact_sensitive_text(value, force=True, redact_url_credentials=True) != value:
                raise ValueError
    return {key: value for key, value in item.items() if value is not None}


class TurnPlan:
    """The chat worker publishes immutable snapshots, never raw callbacks or reasoning."""
    def __init__(self):
        self.rows = []
        self.received = 0
        self._store = None
        self.project_tools = None
        self.schemas = []
        self.planning = True
        self.tool_attempted = False
        self.activity = []
        self.may_have_written = False
        self.phase = ''
        self._calls = set()

    def bind(self, project, approve, stopped):
        from .project_tools import ProjectTools, SCHEMAS

        def ask(kind, summary, detail):
            previous, self.phase = self.phase, 'Waiting for approval…'
            try:
                return not stopped.is_set() and approve(kind, summary, detail) is True and not stopped.is_set()
            finally:
                self.phase = previous

        self.project_tools = ProjectTools(project, ask, stopped)
        self.schemas = SCHEMAS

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
        if not isinstance(args, dict) or not args.keys() <= {'todos', 'merge'} or type(args.get('merge', False)) is not bool:
            raise ValueError
        if 'todos' not in args:
            return todo_tool(store=self.store)
        todos = args['todos']
        if not isinstance(todos, list) or len(todos) > 100:
            raise ValueError
        for item in todos:
            _row(item, partial=args.get('merge', False))
        result = todo_tool(**args, store=self.store)
        data = json.loads(result)
        if 'error' in data or not isinstance(data.get('todos'), list):
            raise ValueError
        self.rows = [_row(row) for row in data['todos']]
        return result

    def _project_call(self, tool):
        from agent.redact import redact_sensitive_text

        name, raw = tool.function.name, tool.function.arguments
        if (not self.project_tools or name not in _LABELS or not any(s['name'] == name for s in self.schemas)
                or not isinstance(tool.id, str) or not 0 < len(tool.id) <= 256 or tool.id in self._calls
                or not isinstance(raw, str) or len(raw) > 800_000 or len(self._calls) >= 100):
            raise ValueError
        self._calls.add(tool.id)
        args = json.loads(raw, object_pairs_hook=_unique)
        if not isinstance(args, dict):
            raise ValueError
        label = _LABELS[name]
        self.phase = label + '…'
        status = 'Not completed'
        try:
            if name in ('write_file', 'edit_file', 'terminal'):
                self.may_have_written = True
            data = self.project_tools.call(name, args)
            # Check strings before JSON escaping can conceal sensitive spans.
            def check(value):
                if isinstance(value, str):
                    check_private_text(value)
                    if redact_sensitive_text(value, force=True, redact_url_credentials=True) != value:
                        raise ProjectError('Tool result withheld because it may contain private information.')
                elif isinstance(value, dict):
                    for key, item in value.items():
                        check(key)
                        check(item)
                elif isinstance(value, (list, tuple)):
                    for item in value:
                        check(item)
            check(data)
            result = json.dumps(data, allow_nan=False, ensure_ascii=False)
            if len(result) > 400_000:
                raise ProjectError('Tool result too large. Request a smaller range.')
            if 'error' not in data:
                status = 'Done'
            return result
        finally:
            self.phase = ''
            self.activity = [*self.activity[-19:], f'{label} · {status}']

    def execute(self, message, messages, task_id, api_call_count=0):
        # Pair every result with its originating call, including invalid names.
        for tool in message.tool_calls:
            # Even a call rejected before it produces activity is in Agent history.
            self.tool_attempted = True
            try:
                if tool.function.name == 'todo_list' and self.planning:
                    result = self._call(tool.function)
                else:
                    result = self._project_call(tool)
            except ProjectError as error:
                result = json.dumps({'error': str(error)})
            except Exception:
                # Never include arguments, raw exceptions or command output here.
                result = '{"error":"Unsupported, repeated or invalid tool request. Do not retry unchanged."}'
            messages.append({'role': 'tool', 'tool_call_id': tool.id, 'name': tool.function.name, 'content': result})
