"""Validate the saved project queue protocol. Only its selector decides what passed."""
import re
from threading import Event, Thread
from time import monotonic

from .project import MissingFile, ProjectError, check_private_text
from .project_command import QUEUE_SCRIPT
from .project_tools import ProjectTools
from .worker_store import MAX_STAGES


_INVALID = 'Invalid project queue. Check the ordered --list and --next results.'
_CHANGED = 'The project queue changed. Check the current assignment before starting again.'


class MissingQueueSelector(ProjectError):
    def __init__(self):
        super().__init__(f'Saved queue unavailable: this project is missing {QUEUE_SCRIPT}. '
                         'Use custom stages or ask the agent in Chat to recover unfinished work.')


def read_selector(project):
    # Only Project can confirm absence beneath the verified root. A link, a
    # denial or an unsafe file must keep its own refusal, not look missing.
    try:
        return project.read(QUEUE_SCRIPT)
    except MissingFile:
        raise MissingQueueSelector() from None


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
    def __init__(self, read, *, approve=None, repair=None, before_turn=None):
        self.read = read
        self.approve = approve
        self._repair = repair
        self.before_turn = before_turn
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

    def repair(self):
        if not self.pending or not self.waiting or self.index >= len(self.labels):
            raise ProjectError(_CHANGED)
        *prior, stage = (label.partition(':')[0] for label in self.labels[:self.index + 1])
        return bool(self._repair and self._repair(stage, prior))


def project_queue(project, approve, check, *, progress=lambda phase: None):
    """Pin the selector and use the same command, output and privacy gates as Chat."""
    script = read_selector(project)

    from agent.redact import redact_sensitive_text
    from .worker_gate import GATE, _progress, check_gate_workspace, run_gate, supported

    class Cancellation(Event):
        next_poll = 0

        def is_set_now(self):
            check()
            return super().is_set()

        def is_set(self):
            if monotonic() >= self.next_poll:
                self.next_poll = monotonic() + .25
                return self.is_set_now()
            return super().is_set()

    gate = project.read(GATE, missing_ok=True) if supported() else None

    def verify():
        check()
        if (read_selector(project) != script or
                gate is not None and project.read(GATE, missing_ok=True) != gate):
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

    stopped = Cancellation()
    tools = ProjectTools(project, permission, stopped)

    def read(flag):
        verify()
        result = tools.call('terminal', {'command': f'node {QUEUE_SCRIPT} {flag}'})
        verify()
        if not result['ok']:
            raise ProjectError(result['error'])
        text = result['output']
        if redact_sensitive_text(text, force=True, redact_url_credentials=True) != text:
            raise ProjectError('Queue output withheld because it may contain private information.')
        # Earlier stages and either selector approval can outlast the initial workspace check.
        if gate and flag == '--next':
            check_gate_workspace(project)
        return text

    def repair(stage, prior):
        _progress(progress, 'Checking the project handoff…')
        stamp = read('--ready ' + stage).strip()
        if not stamp:
            raise ProjectError('The selector did not confirm readiness for this stage.')

        def ready():
            if read('--ready ' + stage).strip() != stamp:
                raise ProjectError('The handoff changed. Restart the saved queue to verify the current report.')

        _progress(progress, 'Waiting for full gate approval on the computer…')
        result = run_gate(project, permission, stopped, stage=stage, stamp=stamp, prior=prior,
                          verify=ready, progress=progress)
        if result is None:
            return False
        code, _ = result
        if code:
            raise ProjectError(f'Full gate failed (exit {code}). Check the prerequisites and run the diagnostic '
                               'gate before restarting this stage. No completion credited.')
        verify()
        return True

    def before_turn():
        # Session setup can outlast the selector checks. Never rerun project scripts here.
        verify()
        if gate:
            check_gate_workspace(project)

    cursor = QueueCursor(read, approve=permission, repair=repair if gate else None, before_turn=before_turn)
    if gate and not cursor.waiting:
        check_gate_workspace(project)
    return cursor
