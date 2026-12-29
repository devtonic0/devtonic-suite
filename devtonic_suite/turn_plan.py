"""A turn-local planning surface. Never dispatch names via the Agent's general tool registry."""
import json
import re

from .profile import _unique
from .project import check_private_text


_COMPLEX = re.compile(r'\b(plan|steps|checklist|tasks|roadmap|implement|refactor|migrate|debug|investigate|compare|design|build)\b', re.I)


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

    def execute(self, message, messages, task_id, api_call_count=0):
        # Pair every result with its originating call, including invalid names.
        for tool in message.tool_calls:
            try:
                result = self._call(tool.function)
            except (ValueError, TypeError, KeyError, RecursionError):
                result = '{"error":"Only public, single-line checklist items are supported."}'
            messages.append({'role': 'tool', 'tool_call_id': tool.id, 'name': tool.function.name, 'content': result})
