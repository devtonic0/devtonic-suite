"""Project-local conversations for the serialized Studio bridge. No renderer drafts here."""
from dataclasses import dataclass, field
from pathlib import Path
from threading import Thread
from time import monotonic, sleep, strftime

from . import git_runs, preferences, profile, review, workspace_state
from .access_controls import approve_for
from .project import Project, ProjectError, check_private_text
from .runtime import agent_missing, route_defaults
from .workspace import Workspace, open_session


_LOCKED = 'Finish the current turn and clear the queue first.'
_STALE = 'Chat changed. Check the current chat and try again.'
_ROUTE = 'Enter public provider and model IDs, not keys or URLs.'
_PROFILE = 'Profile model unavailable. Enter public IDs manually.'
_FOLDER = 'Project folder changed or unavailable. Restore it or remove queued prompts.'
_DESTINATION = {'provider', 'model'}
_EFFORT = 'agent.reasoning_effort'
PIN_ACTIONS = {
    'chat.pinModel': _DESTINATION, 'chat.resetModel': set(), 'chat.followModel': set(),
    'chat.effort': {'effort'},
}
_FIELDS = {
    **PIN_ACTIONS,
    'chat.new': set(), 'chat.close': set(), 'chat.select': {'target'},
    'chat.rename': {'name'}, 'chat.access': {'enabled'}, 'chat.context': set(),
    'chat.profile': set(), 'chat.route': _DESTINATION,
    'chat.send': _DESTINATION | {'text'}, 'chat.stop': set(),
    'chat.retry': _DESTINATION, 'chat.resume': _DESTINATION, 'chat.remove': {'index'},
    'chat.edit': {'index', 'text'}, 'chat.move': {'index', 'target'},
}


@dataclass
class _Chat:
    id: int
    name: str
    workspace: Workspace
    provider: str
    model: str
    own_route: bool = False
    turn: int = 0
    messages: list = field(default_factory=list)
    status: str = 'Ready'
    started: float = 0
    elapsed: int = 0
    plan: list = field(default_factory=list)
    received: int = 0
    requests: list = field(default_factory=list)
    activity: list = field(default_factory=list)
    restored: list = field(default_factory=list)
    workers: list = field(default_factory=list)

    def append(self, who, text):
        self.messages.append({'who': who, 'text': text})


def _message(value):
    if not isinstance(value, str) or not value.strip() or '\x00' in value:
        raise ProjectError('Enter a plain text message first.')
    try:
        value.encode('utf-8')
        check_private_text(value)
    except UnicodeError:
        raise ProjectError('Use valid UTF-8 text.') from None
    except ProjectError:
        raise ProjectError('Message not sent. Remove credentials before sending.') from None
    return value.strip()


def _retire(workspace):
    # The host stops polling on close. Only this finalizer now owns the retired
    # workspace, and it must not close a session still inside ask().
    while workspace.receive() is None:
        sleep(.05)
    workspace.reset()


class ChatController:
    def __init__(self, factory=open_session, *, approve=None, launch_chain=None, check_editor=None):
        self._factory = factory
        self.approve = approve
        self.launch_chain = launch_chain
        self.check_editor = check_editor
        self._missing = factory is open_session and agent_missing()
        self._closed = False
        self._version = 0
        self._files_version = 0
        self._serial = 0
        self._number = 0
        self._chats = []
        self._pins = {}
        self._profile_options = {}
        self.options = {}
        self._offer = None
        self.default_route = route_defaults()
        self.check_connection = None
        self.project: Project | None = None
        self.review_result: tuple[int, review.Reply] | None = None
        self._new(*self.default_route)

    @property
    def workspace(self):
        return self._chat.workspace

    @property
    def active(self):
        return self._chat.id

    @property
    def provider(self):
        return self._chat.provider

    @property
    def model(self):
        return self._chat.model

    @property
    def turn(self):
        return self._chat.turn

    @property
    def blocked(self):
        return self.workspace.busy or bool(self.workspace.pending)

    def state(self):
        chat, ws = self._chat, self.workspace
        return {
            'id': self.active, 'version': self._version,
            'chats': [{'id': c.id, 'name': c.name} for c in self._chats],
            'provider': self.provider, 'model': self.model, 'missing': self._missing,
            'pins': self._pins.copy(), 'ownRoute': chat.own_route, 'effort': self.options.get(_EFFORT, ''),
            'actualModel': ws.actual_model or self.model, 'sessionModel': ws.session_model, 'tier': ws.tier,
            'plan': chat.plan, 'received': chat.received, 'requests': list(chat.requests),
            'projectTools': ws.project_access, 'remoteTurn': ws.phone_turn, 'remoteWork': ws.phone_work,
            'activity': chat.activity,
            'filesVersion': self._files_version,
            'contextPairs': len(chat.restored) // 2, 'contextReady': bool(ws.resume_history),
            'turn': self.turn, 'elapsed': chat.elapsed, 'status': chat.status,
            'busy': ws.busy, 'stopping': ws.stopping, 'reviewing': ws.reviewing,
            'paused': ws.paused, 'pending': list(ws.pending),
            'pendingWorkers': bool(chat.workers),
            'canStop': ws.can_stop, 'canRetry': ws.can_retry,
            'messages': [message.copy() for message in chat.messages],
        }

    def snapshot(self):
        items = [
            {'id': c.id, 'name': c.name, 'provider': c.provider, 'model': c.model,
             'turn': c.turn, 'ask': c.workspace.project_access, 'ownRoute': c.own_route,
             'workers': list(c.workers),
             'messages': workspace_state.messages_for_disk(c.messages)} for c in self._chats]
        workspace_state.check_workers(items)
        git_runs.remember(self.project, items)
        return {'active': self.active, 'items': items, 'pins': self._pins.copy()}

    def restore(self, saved):
        # Called only after reset_project and validation of a profile-local snapshot.
        if not saved:
            return
        self._chats.clear()
        self._number = 0
        self._pins = saved.get('pins', {}).copy()
        self._apply_options()
        for row in saved['items']:
            # Legacy snapshots recorded chat choices only. Keep their exact
            # destination, never promote it to the default for new chats.
            route = row['provider'], row['model']
            own = row.get('ownRoute', 'pins' not in saved and bool(row['provider']))
            self._new(*(route if own else self.workspace_route))
            chat = self._chat
            chat.own_route = own
            chat.id, chat.name, chat.turn = row['id'], row['name'], row['turn']
            self._serial = max(self._serial, chat.id)
            chat.workspace.project_access &= row['ask']
            chat.messages = row['messages']
            chat.workers = row.get('workers', [])
            if self.approve and route == (chat.provider, chat.model):
                chat.restored = workspace_state.context_for(chat)
        self._chat = next(c for c in self._chats if c.id == saved['active'])

    def worker_started(self, run, count):
        self._chat.workers.append(run)
        label = f'{count} background stage{"s" if count != 1 else ""}' if count else 'the project queue reader'
        self._chat.messages.append(dict(who='worker', run=run, status='starting',
                                        text=f'Dispatched {label}. The result will appear in this chat.'))
        # A direct launch consumes its idle revision, but a model request must
        # not invalidate edits to the foreground prompt queue.
        if not self.workspace.busy:
            self._version += 1

    def pending_workers(self):
        # Delivery removes IDs, so iterate a snapshot across all conversations.
        return [run for chat in self._chats for run in chat.workers]

    def worker_finished(self, run, status, text):
        for chat in self._chats:
            if run in chat.workers:
                chat.workers.remove(run)
                chat.messages.append(dict(who='worker', run=run, status=status, text=text))
                self._files_version += 1
                return True
        return False

    def _resume_context(self):
        self._require_idle()
        self._check_project()
        chat = self._chat
        if not chat.restored or not self.approve or self.workspace.session_model:
            raise ProjectError('No saved context for this destination.')
        if self.check_connection:
            self.check_connection(self.provider)
        preview = '\n\n'.join(f'{role.title()}:\n{text}' for role, text in chat.restored)
        # Keep ordinary approval callbacks positional. Chat only must opt out
        # explicitly: never retry it as a project-enabled request.
        scope = {} if chat.workspace.project_access is True else {'project_access': False}
        if self.approve(self.project, chat.name, self.provider, self.model, 'context',
                        'Include these messages with your next prompt on this model. Nothing is sent now.',
                        preview, **scope) is not True:
            return
        self._check_project()
        if self.check_connection:
            self.check_connection(self.provider)
        self.workspace.resume_history, chat.restored = chat.restored, []

    def _new(self, provider, model):
        self._serial += 1
        self._number += 1
        name = f'Chat {self._number} · {strftime("%X")}'
        self._chat = _Chat(self._serial, name, Workspace(self._factory), provider, model)
        self._chat.workspace.options = self.options
        self._chat.workspace.launch_chain = self.launch_chain
        if self.project and self.approve:
            self._chat.workspace.project = self.project
            self._chat.workspace.approve = self._approve
            self._chat.workspace.check_editor = self.check_editor
            self._chat.workspace.project_access = True
        self._chats.append(self._chat)

    def _approve(self, plan, kind, summary, detail):
        chat, ws = self._chat, self.workspace
        project, provider, model = self.project, chat.provider, ws.actual_model

        def live():
            return (not self._closed and self._chat is chat and chat.workspace is ws and ws.project_access
                    and ws.plan is plan and ws.busy and not ws.stopping and not ws.reviewing
                    and ws.project is project is self.project and (chat.provider, ws.actual_model) == (provider, model))

        def current():
            if not live():
                return False
            self._check_project()
            if self.check_connection:
                self.check_connection(provider)
            return live()

        if not current() or approve_for(current, self.approve, project, chat.name, provider, model,
                                        kind, summary, detail) is not True:
            return False
        needs_editor = kind in ('edit', 'terminal', 'shell', 'gate', 'git_setup')
        # Git setup changes repository metadata or the explicitly reviewed
        # root ignore file, neither of which belongs in a source run capture.
        if needs_editor and not ws.phone_turn and kind != 'git_setup':
            if ws.git_capture is None:
                ws.git_capture = git_runs.Capture(ws.project, lambda: ws.stopping)
            ws.git_capture.begin(kind, detail)
        if not current():  # Revalidate after any baseline I/O, not just after the dialog.
            return False
        if needs_editor and ws.check_editor is not None:
            ws.check_editor(ws.project)
        return True

    def configure(self, options):
        self._require_idle()
        self._profile_options = options
        self._apply_options()
        self._version += 1

    def _apply_options(self):
        # An absent pin inherits. An empty pin asks the model to choose its
        # own effort, even if this profile has a non-empty default.
        self.options = self._profile_options.copy()
        if 'effort' in self._pins:
            self.options[_EFFORT] = self._pins['effort']
        for chat in self._chats:
            chat.workspace.options = self.options

    @property
    def workspace_route(self):
        if 'model' in self._pins:
            return self._pins['provider'], self._pins['model']
        return self.default_route

    def use_defaults(self, route):
        """Refresh profile followers without turning a save into a local edit."""
        self._require_idle()
        self.default_route = route
        self._apply_route()
        self._version += 1

    def _require_idle(self):
        if self._closed or self.blocked:
            raise ProjectError(_LOCKED)

    def check_scope(self, chat_id, version):
        self._require_idle()
        if (type(chat_id) is not int or chat_id != self.active
                or type(version) is not int or version != self._version):
            raise ProjectError(_STALE)

    def check_env(self, chat_id, version):
        # Unlike changing routes, editing a requested variable is allowed
        # while a waiting queue is paused. Never run or replay a prompt here.
        if (self._closed or self.workspace.busy or type(chat_id) is not int or chat_id != self.active
                or type(version) is not int or version != self._version):
            raise ProjectError(_STALE)
        self._check_project()

    def take_request(self):
        offer, self._offer = self._offer, None
        if offer and offer[:3] == (self.active, self.turn, self._version) and not self._closed:
            return offer[3:]
        return None

    def forget_connection(self, provider):
        self._require_idle()
        for chat in self._chats:
            if chat.provider == provider:
                chat.restored = []
                chat.workspace.resume_history = []
            chat.workspace.forget_connection(provider)

    def reset_project(self, project):
        self._require_idle()
        if project is not None and not isinstance(project, Project):
            raise ProjectError('Choose a trusted project folder.')
        for chat in self._chats:
            chat.workspace.reset()
        self._chats.clear()
        self._number = 0
        self.project = project
        self.review_result = None
        self._pins = {}
        self._apply_options()
        self._new(*self.workspace_route)
        self._version += 1

    def close(self):
        """Retire all chats without waiting for provider I/O on the request thread."""
        if self._closed:
            return
        self._closed = True
        self.review_result = None
        for chat in self._chats:
            ws = chat.workspace
            if ws.busy:
                ws.stop()
                for index in reversed(range(len(ws.pending))):
                    ws.remove(index)
                Thread(target=_retire, args=(ws,), name='studio-close', daemon=True).start()
            else:
                ws.reset()

    def _conversation(self, name, args):
        self._require_idle()
        if not self.project:
            raise ProjectError('Choose a trusted project folder first.')
        if name == 'chat.rename':
            title = args['name']
            if not isinstance(title, str) or not title.isprintable() or not 1 <= len(title.strip()) <= 80:
                raise ProjectError('Enter a single-line chat name of up to 80 characters.')
            check_private_text(title)
            self._chat.name = title.strip()
            return
        if name == 'chat.new':
            if len(self._chats) >= 8:
                raise ProjectError('Close a chat before opening another. The limit is eight.')
            self._new(*self.workspace_route)
        elif name == 'chat.select':
            target = args.get('target')
            selected = next((c for c in self._chats if c.id == target), None)
            if type(target) is not int or selected is None:
                raise ProjectError(_STALE)
            self._chat = selected
        else:
            index = self._chats.index(self._chat)
            self._chats.pop(index).workspace.reset()
            if self._chats:
                self._chat = self._chats[max(0, index - 1)]
            else:
                self._new(*self.workspace_route)
        self.review_result = None

    @staticmethod
    def _replace_route(chat, route):
        if route != (chat.provider, chat.model):
            chat.workspace.reset()
            chat.restored = []
            chat.plan = []
            chat.activity = []
            chat.requests = []
            chat.received = 0
            chat.provider, chat.model = route
            chat.status = 'Ready'
            chat.elapsed = 0

    def _apply_route(self):
        for chat in self._chats:
            if not chat.own_route:
                self._replace_route(chat, self.workspace_route)

    def _pin(self, name, args):
        self._require_idle()
        self._check_project()
        if name == 'chat.effort':
            effort = args['effort']
            if effort is None:
                self._pins.pop('effort', None)
            elif effort in preferences.LIVE[_EFFORT]:
                self._pins['effort'] = effort
            else:
                raise ProjectError('Choose a supported reasoning effort.')
            self._apply_options()
            return
        if name == 'chat.pinModel':
            if not profile.public_route(args['provider'], args['model']):
                raise ProjectError(_ROUTE)
            self._pins.update(provider=args['provider'], model=args['model'])
        elif name == 'chat.resetModel':
            self._pins.pop('provider', None)
            self._pins.pop('model', None)
        # Applying a model here opts the active chat back in. Clearing the
        # workspace pin alone must not discard an explicit chat-only choice.
        if name != 'chat.resetModel':
            self._chat.own_route = False
        self._apply_route()

    def _profile(self):
        if self.turn or self.workspace.can_retry:
            raise ProjectError('Start a new chat to use the profile model.')
        path = profile.config_path()
        if path is None or (self.project and path.is_relative_to(self.project.root)):
            raise ProjectError(_PROFILE)
        before = profile.route_version(path)
        snapshot = profile.read_route(path) if before is not None else None
        if not snapshot:
            raise ProjectError(_PROFILE)
        pair, version = snapshot
        if path != profile.config_path() or version != before or profile.route_version(path) != version:
            raise ProjectError('Profile changed. Load the model again.')
        self._replace_route(self._chat, pair)
        self._chat.own_route = pair != self.workspace_route

    def _check_project(self):
        if self.project is None:
            raise ProjectError('Choose a trusted project folder first.')
        # A directory replaced at the same path must not inherit queued prompts.
        try:
            with self.project._folder(Path()):
                return self.project.root
        except ProjectError:
            raise ProjectError(_FOLDER) from None

    def handle(self, name, args, *, phone_admission=None, phone_work=False):
        if (self._closed or not isinstance(name, str) or not isinstance(args, dict)
                or type(args.get('id')) is not int or args['id'] != self.active):
            raise ProjectError(_STALE)
        fields = args.keys() - {'id', 'version'}
        if name == 'chat.send':
            fields.discard('interrupt')
        if fields != _FIELDS.get(name):
            raise ProjectError('Invalid chat action. Check the current chat and try again.')
        # Rows shift as soon as a turn finishes. Never apply an old index to a new snapshot.
        if ('version' in args or name in PIN_ACTIONS
                or name in ('chat.rename', 'chat.remove', 'chat.edit', 'chat.move', 'chat.access', 'chat.context')):
            if type(args.get('version')) is not int or args['version'] != self._version:
                raise ProjectError(_STALE)
        ws = self.workspace
        if phone_work and (phone_admission is None or name != 'chat.send' or ws.project is not self.project
                           or ws.project_access is not True or not ws.approve):
            raise ProjectError('Choose a project-enabled chat on the computer.')
        if name in ('chat.new', 'chat.close', 'chat.select', 'chat.rename'):
            self._conversation(name, args)
        elif name == 'chat.access':
            self._require_idle()
            if not self.project or not self.approve or type(args['enabled']) is not bool:
                raise ProjectError('Project tools unavailable. Open a trusted project first.')
            if ws.project_access and not args['enabled'] and ws.resume_history:
                # Project approval may have skipped the preview required in Chat only.
                self._chat.restored, ws.resume_history = ws.resume_history, []
            ws.project_access = args['enabled']
        elif name == 'chat.context':
            self._resume_context()
        elif name in PIN_ACTIONS:
            self._pin(name, args)
        elif name in ('chat.route', 'chat.profile'):
            self._require_idle()
            if name == 'chat.profile':
                self._profile()
            else:
                route = profile.public_route(args['provider'], args['model'])
                if not route:
                    raise ProjectError(_ROUTE)
                self._replace_route(self._chat, route)
                self._chat.own_route = True
        elif name in ('chat.send', 'chat.retry', 'chat.resume'):
            destination = profile.public_route(args['provider'], args['model'])
            if not destination or destination != (self.provider, self.model):
                raise ProjectError('Check the provider and model for this chat before sending.')
            self._submit(name, args, phone_admission=phone_admission, phone_work=phone_work)
        elif name == 'chat.stop':
            if not ws.can_stop:
                raise ProjectError('No running turn to stop.')
            ws.stop()
            self._progress()
        elif name == 'chat.remove':
            index = args['index']
            if type(index) is not int or not 0 <= index < len(ws.pending):
                raise ProjectError('Choose a queued prompt.')
            ws.remove(index)
        elif name in ('chat.edit', 'chat.move'):
            self._check_project()
            if name == 'chat.edit':
                ws.edit(args['index'], _message(args['text']))
            else:
                ws.move(args['index'], args['target'])
        self._version += 1

    def _submit(self, name, args, *, phone_admission=None, phone_work=False):
        ws = self.workspace
        root = self._check_project()
        if name == 'chat.resume':
            if ws.busy or not ws.paused or not ws.pending:
                raise ProjectError('Wait for a paused queue before resuming.')
            self._next(resume=True)
            return
        if name == 'chat.retry':
            if not ws.can_retry:
                raise ProjectError('No prompt available to retry.')
            try:
                text = ws.retry(root, self.model, self.provider)
            except (ValueError, RuntimeError, OSError):
                raise ProjectError('Retry needs the original project, provider and model.') from None
        else:
            text = _message(args['text'])
            interrupt = args.get('interrupt', False)
            if type(interrupt) is not bool or interrupt and (not ws.busy or ws.stopping):
                raise ProjectError('Wait for the turn to stop before sending again.')
            if phone_admission is not None:
                self._require_idle()
            if self.blocked:
                ws.enqueue(text, interrupt=interrupt)
                if interrupt:
                    self._progress()
                return
            try:
                ws.send(root, self.model, self.provider, text, phone_admission=phone_admission, phone_work=phone_work)
            except (ValueError, RuntimeError, OSError):
                raise ProjectError(_FOLDER) from None
        self._started(text)

    def send_review(self, request):
        self._require_idle()
        if (not isinstance(request, review.Request) or request.project is not self.project
                or (request.provider, request.model) != (self.provider, self.model)):
            raise ProjectError('Destination changed. Preview the file review again.')
        self._check_project()
        self.workspace.send_review(request)
        self._started(None)
        self._version += 1

    def _started(self, text):
        self.review_result = None
        self._offer = None
        chat = self._chat
        chat.turn += 1
        chat.requests = []
        chat.plan = []
        chat.activity = []
        chat.received = 0
        chat.started = monotonic()
        if self.workspace.reviewing:
            chat.append('system', f'Turn {self.turn} · One-time file review requested.')
        else:
            if not self.workspace.phone_work:
                chat.restored = []
            chat.append('user', text)
            if self.workspace.phone_turn:
                chat.messages[-1]['remote'] = True
        self._progress()

    def _progress(self):
        chat, ws = self._chat, self.workspace
        elapsed = int(monotonic() - chat.started)
        if ws.stopping:
            status = 'Could not cancel. Waiting for exit…' if ws.cancel_failed else 'Stopping…'
        else:
            status = ws.plan.phase or ('Waiting for reply…' if ws.waiting_for_reply else 'Opening session…')
        changed = ((chat.status, chat.elapsed) != (status, elapsed)
                   or chat.plan != ws.plan.rows or chat.received != ws.plan.received or chat.activity != ws.plan.activity)
        chat.activity = ws.plan.activity
        chat.plan, chat.received = ws.plan.rows, ws.plan.received
        chat.status, chat.elapsed = status, elapsed
        return changed

    def _next(self, *, resume=False):
        if self.check_connection and (resume or not self.workspace.paused):
            try:
                self.check_connection(self.provider)
            except ProjectError:
                self.workspace.pause_connection()
                raise
        try:
            prompt = self.workspace.start_next(resume=resume)
        except ProjectError:
            raise
        except (ValueError, RuntimeError, OSError):
            raise ProjectError(_FOLDER) from None
        if prompt is not None:
            self._started(prompt)

    def tick(self):
        """Poll only the active Workspace. Publish phase/second changes and terminal results."""
        chat, ws = self._chat, self.workspace
        if self._closed or not ws.busy:
            return False
        changed = self._progress()
        result = ws.receive()
        if result is None:
            return changed
        chat.plan, chat.received = ws.plan.rows, ws.plan.received
        self._version += 1
        chat.activity = ws.plan.activity
        if ws.plan.may_have_written:
            self._files_version += 1
        if chat.activity:
            chat.append('system', '  ·  '.join(chat.activity))
            chat.messages[-1]['activity'] = True
        kind, value = result
        self.review_result = None
        if kind == 'answer':
            try:
                value = _message(value)
            except ProjectError:
                kind, value = 'error', 'Reply withheld. It may contain private or invalid text.'
                ws.paused = bool(ws.pending)
        if kind == 'review':
            self.review_result = (self.turn, value)
            value = f'Turn {self.turn} · See Review files. Nothing was applied automatically.'
        chat.append('hermes' if kind == 'answer' else 'system', value)
        receipt, ws.git_review = ws.git_review, None
        if kind == 'answer' and receipt and (run := git_runs.attach(self.project, receipt)):
            chat.messages[-1]['gitRun'] = run
        if kind == 'answer' and self.options:
            from .project_env import requests
            chat.messages[-1].update(provider=self.provider, model=ws.actual_model, tier=ws.tier,
                                     stats=ws.turn_stats, elapsed=chat.elapsed)
            chat.requests = [] if ws.phone_turn else requests(value)
            if chat.requests:
                ws.pause_queue()
                # Never stack native dialogs. Other names stay in Secrets.
                if self.options.get('suite.env_prompts'):
                    self._offer = (self.active, self.turn, self._version, chat.requests[0],
                                   self.options.get('suite.env_target', '.env'))
        chat.status = {'answer': 'Reply received', 'review': 'Review ready', 'error': 'Turn failed',
                       'stopped': 'Reply discarded' if ws.cancel_failed else 'Stopped'}[kind]
        if ws.pending:
            try:
                self._check_project()
                self._next()
            except ProjectError as error:
                ws.pause_queue()
                chat.append('system', str(error))
        return True
