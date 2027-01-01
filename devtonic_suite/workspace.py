"""One turn at a time. Tk stays on its main thread, including all error UI."""
from contextlib import nullcontext, suppress
from functools import partial
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event, Thread

from . import accounting, connections, home, preferences
from .project import ProjectError
from .turn_plan import TurnPlan


def open_session(**kwargs):
    from devtonic.session import Session
    return Session(**kwargs)


class _WorkerStop(Event):
    """Keep normal polls and session cancellation local; tools recheck before side effects."""
    def __init__(self, check):
        super().__init__()
        self._check = check

    def is_set_now(self):
        if not self.is_set():
            self._check()
        return self.is_set()


class _ForegroundStop(_WorkerStop):
    """Only the foreground editor check is safe to repeat after final input validation."""
    def check_local_editor(self):
        self._check()


class Workspace:
    def __init__(self, factory=open_session):
        self.factory = factory
        self.generation = 0
        self.busy = False
        self._results = SimpleQueue()
        self._stop = Event()
        self._asking = Event()
        self._session = None
        self._session_model = None
        self._session_remote = False
        self.options = {}
        self.project = self.approve = None
        self.launch_chain = None
        self.gated_worker = False
        self.worker_commands = False
        self.worker_learning = False
        self.worker_steer = None
        self.worker_managed = False
        self.worker_assignment = None
        self.worker_repair = False
        self.lesson_session = None
        self.worker_stage_id = None
        self.worker_check = None
        self.worker_preflight = None
        self.check_editor = None
        self.project_access = False
        self.phone_turn = False
        self.phone_work = False
        self._queued_turn = False
        self.resume_history = []
        self.actual_model = self.tier = ''
        self.plan = TurnPlan()
        self.turn_stats = None
        self.git_capture = self.git_review = None
        self.reviewing = False
        self._one_shot = None
        self._key = None
        self._prompt = None
        self._pending = []
        self._replacing = False
        self.cancel_failed = False
        self.paused = False

    @property
    def pending(self):
        return tuple(self._pending)

    @property
    def session_model(self):
        """Public model ID of the retained chat session, never the one-shot review."""
        return self._session_model or ''

    @property
    def stopping(self):
        return self.busy and self._stop.is_set()

    @property
    def waiting_for_reply(self):
        return self.busy and self._asking.is_set()

    @property
    def can_stop(self):
        return self.busy and (not self.stopping or self._replacing)

    @property
    def can_retry(self):
        return not self.busy and self._prompt is not None

    def discard_retry(self):
        if not self.busy:
            self._prompt = None

    def forget_connection(self, provider):
        if self._key and self._key[2] == provider:
            self.reset()

    def pause_connection(self):
        """Retire credentials but retain unsubmitted prompts for the user."""
        self._retire_session()
        self.pause_queue()

    def _retire_session(self):
        self.resume_history = []
        if self._session is not None:
            with suppress(Exception):
                self._session.close()
        self._session = None
        self._session_model = None
        self._session_remote = False

    def pause_queue(self):
        # No automatic replacement is pending once dispatch has been refused.
        self._replacing = False
        self.paused = bool(self._pending)

    def reset(self):
        if self.busy:
            raise RuntimeError('Stop the current turn before changing the conversation.')
        self.generation += 1
        self.pause_connection()
        self._key = None
        self._prompt = None
        self.phone_turn = self.phone_work = False
        self._queued_turn = False
        self.actual_model = self.tier = ''
        self.plan = TurnPlan()
        self.turn_stats = None
        self.git_capture = self.git_review = None
        self._pending.clear()
        self.cancel_failed = False
        self.paused = False

    def send(self, root, model, provider, prompt, *, phone_admission=None, phone_work=False):
        if self.busy or self._pending:
            raise RuntimeError('Finish or clear the current queue first.')
        if not root or not Path(root).is_dir():
            raise ValueError('Choose an existing project folder.')
        if not prompt.strip():
            raise ValueError('Enter a question first.')
        key = (Path(root).resolve(), model.strip(), provider.strip())
        # Do not hold the link's lock over filesystem or route validation.
        # Once unlinked, a queued phone request must not start a paid turn.
        remote = phone_admission is not None
        with phone_admission if remote else nullcontext():
            if remote and self.resume_history:
                raise ValueError('Finish the current context action first.')
            if phone_work and (not remote or self.project_access is not True or not self.approve
                               or not self.project or self.project.root != key[0]):
                raise ValueError('Project tools unavailable.')
            if key != self._key:
                resume = self.resume_history if self._key is None else []
                self.reset()
                self._key = key
                self.resume_history = resume
            self._start(prompt.strip(), phone=remote, phone_work=phone_work)

    def send_review(self, request):
        """One confirmed request, never a queued prompt or retry candidate."""
        if self.busy or self._pending:
            raise RuntimeError('Finish or clear the current queue first.')
        key = (request.project.root, request.model, request.provider)
        if key != self._key:
            self.reset()
            self._key = key
        self._start(None, request)

    def _start(self, prompt, request=None, *, retry=False, phone=False, phone_work=False, queued=False):
        # The queue retains the selected base route. Classify the final text
        # only when admitted; Retry and confirmed file reviews cannot drift.
        root, model, provider = self._key
        if not retry:
            # Latch before starting the background turn. Retrying a phone prompt
            # never upgrades it to a local tool-capable prompt.
            self.phone_turn = phone
            self.phone_work = phone_work
            self._queued_turn = queued
            self.actual_model, self.tier = (model, '') if request is not None else preferences.route(
                self.options.get('routes', {}), provider, model, prompt)
        # Reviews and explicit phone work never touch the retained session.
        # Keep ordinary phone chat separate from desktop history in both
        # directions, including on Retry and when a local queue starts.
        if request is None and not self.phone_work and self._session is not None and (
                self.actual_model != self._session_model or self._session_remote != self.phone_turn):
            self._retire_session()
        self.plan = TurnPlan()
        self.turn_stats = None
        self.git_capture = self.git_review = None
        self.busy = True
        self.reviewing = request is not None
        self.cancel_failed = False
        self._prompt = None if self.phone_work else prompt  # No replay of a one-shot project grant.
        self._asking.clear()
        if self.worker_check is not None:
            self._stop = _WorkerStop(self.worker_check)
        elif self.check_editor is not None:
            # Foreground tools (including permitted phone work) recheck at
            # publication, launch and Windows resume, not on ordinary Stop polls.
            self._stop = _ForegroundStop(partial(self.check_editor, self.project))
        else:
            self._stop = Event()
        key = root, self.actual_model, provider
        Thread(target=self._ask, args=(key, prompt, request), name='devtonic-turn', daemon=True).start()

    def retry(self, root, model, provider):
        if not self.can_retry:
            return None
        if (not root or not Path(root).is_dir()
                or (Path(root).resolve(), model.strip(), provider.strip()) != self._key):
            raise ValueError('Retry needs the original project, provider and model.')
        # Retrying one turn is not permission to drain a paused queue.
        self._start(self._prompt, retry=True)
        return self._prompt

    def enqueue(self, prompt, *, interrupt=False):
        # Only the GUI thread changes the queue. It belongs to the same
        # resolved project, model and provider until the last item is gone.
        if not prompt.strip():
            raise ValueError('Enter a question first.')
        if not self.busy and not self._pending:
            raise ValueError('Start a conversation first.')
        if interrupt:
            if not self.busy or self.stopping:
                raise ValueError('Wait for the current turn to stop.')
            self._pending.insert(0, prompt.strip())
            self._replacing = True
            self._cancel()
        else:
            self._pending.append(prompt.strip())

    def _check_waiting(self, index):
        if type(index) is not int or not 0 <= index < len(self._pending):
            raise ProjectError('Choose a queued prompt.')
        # Only the original interrupt may run automatically ahead of paused prompts.
        if self._replacing and index == 0:
            raise ProjectError('Wait for the interrupt to finish first.')

    def edit(self, index, prompt):
        self._check_waiting(index)
        if not isinstance(prompt, str) or not prompt.strip():
            raise ProjectError('Enter a question first.')
        self._pending[index] = prompt.strip()

    def move(self, index, target):
        self._check_waiting(index)
        self._check_waiting(target)
        if index == target:
            raise ProjectError('Choose a different queue position.')
        self._pending.insert(target, self._pending.pop(index))

    def remove(self, index):
        self._pending.pop(index)
        if index == 0 and self._replacing:
            self._replacing = False
            self.paused = True
        if not self.busy and not self._pending:
            self.paused = False

    def start_next(self, *, resume=False):
        if self.busy or not self._pending or (self.paused and not (resume or self._replacing)):
            return None
        if self.factory is open_session:
            try:
                home.check_current()
            except ProjectError:
                self.pause_connection()
                raise
        if not self._key[0].is_dir() or self._key[0].resolve() != self._key[0]:
            self._replacing = False
            self.paused = True
            raise ValueError('Project folder unavailable. Restore it or remove queued prompts.')
        # A priority replacement may interrupt a retry, not resume its follow-ups.
        self._replacing = False
        if resume:
            self.paused = False
        prompt = self._pending.pop(0)
        self._start(prompt, queued=True)
        return prompt

    def _run_turn(self, session, text):
        if self.factory is not open_session:
            return session.ask(text)
        _, _, provider = self._key
        before = accounting.sample(session)
        try:
            return session.ask(text)
        finally:
            after = accounting.sample(session)
            accounting.record(provider, self.actual_model, before, after)
            self.turn_stats = accounting.turn_stats(provider, before, after)

    def _review(self, request, provider):
        # A regular session would send these files again in subsequent history.
        stale = ('error', 'Selected files changed or unavailable. Reload and review again.')
        try:
            request.recheck()
        except ProjectError:
            return stale
        if self._stop.is_set():
            return 'stopped', 'Turn stopped.'
        session = self._one_shot = self.factory(project_root=request.project.root,
                                                model=request.model, provider=provider)
        message = request.message
        try:
            request.recheck()  # Session setup can take time.
        except ProjectError:
            return stale
        if self._stop.is_set():
            return 'stopped', 'Turn stopped.'
        self._asking.set()
        answer = self._run_turn(session, message)
        try:
            return 'review', request.parse(answer)
        except ProjectError as exc:
            return 'error', str(exc)

    def _ask(self, key, prompt, request):
        root, model, provider = key
        result = ('error', 'No answer returned. Check the provider and try again.')
        try:
            if self.factory is open_session:
                try:
                    provider = connections.runtime_provider(provider, model)
                except ProjectError as error:
                    self.pause_connection()
                    result = ('error', str(error))
                    return
            if request is not None:
                result = self._review(request, provider)
                return
            desktop = self.factory is open_session and bool(self.options)
            session = None if self.phone_work else self._session
            if session is None:
                factory = self.factory
                if desktop:
                    from .studio_agent import StudioSession
                    factory = StudioSession
                session = factory(project_root=root, model=model, provider=provider)
                if self.phone_work:
                    self._one_shot = session
                else:
                    self._session = session
                    if desktop and self.resume_history and not self.phone_turn and model == self._key[1]:
                        session.resume(self.resume_history)
                    self.resume_history = []
                    self._session_model = model
                    self._session_remote = self.phone_turn
            if desktop:
                if ((not self.phone_turn or self.phone_work) and self.project_access and self.approve and self.project
                        and self.project.root == root):
                    launch = partial(self.launch_chain, self.plan) if self.launch_chain and not self.phone_turn else None
                    # Only foreground desktop work gets tracker tools. A custom worker
                    # can also request a shell if it was explicitly launched locally.
                    local = not self.phone_turn and not self.phone_work and not self.gated_worker
                    foreground = self.worker_check is None and self.worker_preflight is None
                    self.plan.bind(self.project, partial(self.approve, self.plan), self._stop,
                                   launch_chain=launch, gated=self.gated_worker, stage_id=self.worker_stage_id,
                                   learning=(local and foreground or self.worker_learning is True
                                             and not self.phone_turn and not self.phone_work),
                                   strict_learning=self.options.get('suite.review_tools') is True,
                                   managed=self.worker_managed,
                                   custom_worker=not self.gated_worker and self.worker_check is not None
                                   and self.worker_preflight is not None and not self.phone_turn,
                                   desktop_commands=local and (foreground or self.worker_commands is True),
                                   progress=local and foreground,
                                   git_setup=foreground and not self._queued_turn and not self.worker_commands
                                   and (local or self.phone_work is True))
                    if not foreground and not self.phone_turn and self.worker_preflight and self.worker_check:
                        self.plan.worker_steer = self.worker_steer
                options = {**self.options, 'suite.env_prompts': False} if self.phone_turn else self.options
            # Keep live updates and the single correction in the original turn.
            # send/retry would reset the plan, grants and action budgets.
            original = prompt
            followup = correcting = False
            while True:
                if desktop:
                    session.configure(options, self.plan)
                if self.worker_preflight is not None and not self._stop.is_set():
                    try:
                        if followup:
                            with self.project._folder(Path()):
                                pass  # Also reject a replaced root before another paid request.
                        self.worker_preflight()
                    except ProjectError as error:
                        result = ('worker_blocked', str(error))
                        return
                if self._stop.is_set():
                    return
                self._asking.set()
                text = self._run_turn(session, prompt)
                if not isinstance(text, str) or not text.strip():
                    return
                result = ('answer', text.strip())
                if (correcting or not desktop or self.worker_check is None or self.worker_preflight is None
                        or self._stop.is_set() or self.phone_turn):
                    break
                # StudioSession keeps the old history when a reply is withheld.
                # Never spend a late edit or correction against that stale history.
                from .studio_chat import _message
                try:
                    _message(text)
                except ProjectError:
                    result = ('worker_blocked', 'Worker reply withheld. Check the saved work before restarting.')
                    return
                if self.plan.worker_steer:
                    update = self.plan.checkpoint(seal=True)
                    if update:
                        left = self.plan.rounds_left
                        if not left or not 0 < left < options['agent.max_turns']:
                            result = ('worker_blocked', 'No model rounds left for the new instruction. Check the work and restart.')
                            return
                        followup = True
                        prompt = update
                        self.plan.phase = 'Applying updated instructions…'
                        options = {**options, 'agent.max_turns': left}
                        result = ('error', 'No handoff after the instruction changed.')
                        continue
                    self.plan.worker_steer = None
                correction = self.plan.correction(text)
                if not correction:
                    break
                rounds, prompt = correction
                followup = correcting = True
                self.plan.phase = ('Reviewing the failed check…' if self.plan.checks.pending
                                   else 'Checking the project handoff…')
                options = {**options, 'agent.max_turns': rounds}
                # A missing second reply must never resurrect the first DONE.
                result = ('error', 'No correction received. Check the stage report.')
            if self.plan.learning and not self.worker_repair and result[0] == 'answer' and not self._stop.is_set():
                from .learning_review import review
                assignment = self.worker_assignment if self.worker_assignment is not None else original
                review(self, (root, model, provider), assignment + ''.join(self.plan.worker_updates), result[1])
        except ImportError:
            result = ('error', 'Install Devtonic Agent in the same Python environment as Suite. See Agent setup (F1).')
        except PermissionError:
            result = ('error', 'Check provider access and sign-in for this profile. See Agent setup (F1).')
        except Exception:
            # Provider exceptions can include request headers, account details and keys.
            result = ('error', 'Check your connection, provider and model. If not configured, see Agent setup (F1).')
        finally:
            if self._one_shot is not None:
                session, self._one_shot = self._one_shot, None
                with suppress(Exception):
                    session.close()
            # Finish on this turn's thread, before a queued prompt can start.
            capture, self.git_capture = self.git_capture, None
            if capture is not None:
                self.git_review = capture.finish(discard=result[0] != 'answer')
            self._results.put(result)

    def stop(self):
        if not self.busy:
            return
        self._replacing = False
        self.paused = True
        self._cancel()

    def _cancel(self):
        if self._stop.is_set():
            return
        self._stop.set()
        session = self._one_shot if self.reviewing or self.phone_work else self._session
        if self.lesson_session is not None:
            session = self.lesson_session
        if session is not None:
            try:
                session.cancel()
            except Exception:
                # The draft is already queued. Hold it without exposing adapter
                # details or freeing the slot before ask() actually returns.
                self.cancel_failed = True
                self._replacing = False
                self.paused = True

    def receive(self):
        try:
            result = self._results.get_nowait()
        except Empty:
            return None
        self.busy = False
        self.reviewing = False
        if self._stop.is_set():
            self.git_review = None
            result = ('stopped', 'Turn finished. Reply discarded.' if self.cancel_failed else 'Turn stopped.')
        # Only the completed worker can free the slot. Session.ask preserves
        # successful history across cancellations; don't discard that session.
        if result[0] in ('error', 'review') or (result[0] == 'stopped' and not self._replacing):
            self.paused = True
        if not self._pending:
            self.paused = False
        if result[0] == 'answer' or self._replacing or self.cancel_failed:
            self._prompt = None
        return result
