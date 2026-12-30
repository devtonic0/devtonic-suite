"""Validate the saved project queue protocol. Only its selector decides what passed."""
import re
from threading import Event, Thread
from time import monotonic

from .project import ProjectError, check_private_text
from .project_command import QUEUE_SCRIPT
from .project_tools import ProjectTools
from .worker_store import MAX_STAGES


_INVALID = 'Invalid project queue. Check the ordered --list and --next results.'
_CHANGED = 'The project queue changed. Check the current assignment before starting again.'


def selection(text):
    check_private_text(text)
    lines = text.splitlines()
    count = lines and re.fullmatch(r'(\d{1,2})/(\d{1,2}) gated', lines[0])
    if not count or not 1 <= int(count[2]) == len(lines) - 1 <= MAX_STAGES or int(count[1]) > int(count[2]):
        raise ProjectError(_INVALID)
    index = int(count[1])
    labels = []
    for i, line in enumerate(lines[1:]):
        state, _, label = line.partition('  ')
        if (not line.isprintable() or not re.fullmatch(rf'{i+1:02d}-[a-z][a-z-]*: \S.*', label)
                or i < index and state != 'passed' or i > index and state != 'waiting'
                or i == index and state not in ('blocked', 'partial', 'not started', 'needs recheck', 'needs gate')
                and not state.startswith('missing ')):
            raise ProjectError(_INVALID)
        labels.append(label)
    return index, labels


def assignment(text, label):
    check_private_text(text)
    if re.findall(r'^## (.*)$', text, re.M) != [label]:
        raise ProjectError(_CHANGED)
    return text


class QueueCursor:
    def __init__(self, read, *, approve=None):
        self.read = read
        self.approve = approve
        self.index, self.labels = self._listing()
        self.remaining = self.labels[self.index:]
        self.pending = self.waiting
        if not self.remaining:
            raise ProjectError('Every assignment is already gated. No worker needed.')

    def _listing(self):
        text = self.read('--list')
        index, labels = selection(text)
        self.waiting = index < len(labels) and text.splitlines()[index + 1].startswith(
            ('needs gate  ', 'needs recheck  '))
        return index, labels

    def next(self):
        if self.pending or self.index == len(self.labels):
            raise ProjectError(_CHANGED)
        text = assignment(self.read('--next'), self.labels[self.index])
        self.pending = True
        return text

    def advance(self):
        if not self.pending:
            raise ProjectError(_CHANGED)
        index, labels = self._listing()
        if labels != self.labels or index not in (self.index, self.index + 1):
            raise ProjectError(_CHANGED)
        if index == self.index:
            return False
        self.index = index
        self.pending = self.waiting
        return True


def project_queue(project, approve, check):
    """Pin the selector and use the same command, output and privacy gates as Chat."""
    from agent.redact import redact_sensitive_text

    class Cancellation(Event):
        next_poll = 0

        def is_set(self):
            if monotonic() >= self.next_poll:
                self.next_poll = monotonic() + .25
                check()
            return super().is_set()

    script = project.read(QUEUE_SCRIPT)

    def verify():
        check()
        if project.read(QUEUE_SCRIPT) != script:
            raise ProjectError(_CHANGED)

    def permission(*args):
        verify()
        # The owner can leave its dialog open while another window stops us.
        # Only the approval exchange may outlive this wait, never the command.
        # Each decision has its own result so a late yes cannot be reused.
        answered = Event()
        allowed = False

        def ask():
            nonlocal allowed
            try:
                allowed = approve(*args) is True
            except Exception:
                pass  # A lost approval channel is a denial.
            finally:
                answered.set()

        Thread(target=ask, name='queue-approval', daemon=True).start()
        while not answered.wait(.25):
            check()
        verify()
        return allowed

    tools = ProjectTools(project, permission, Cancellation())

    def read(flag):
        verify()
        result = tools.call('terminal', {'command': f'node {QUEUE_SCRIPT} {flag}'})
        verify()
        if not result['ok']:
            raise ProjectError(result['error'])
        text = result['output']
        if redact_sensitive_text(text, force=True, redact_url_credentials=True) != text:
            raise ProjectError('Queue output withheld because it may contain private information.')
        return text

    return QueueCursor(read, approve=permission)
