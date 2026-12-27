"""A live view of the one embedded turn and its in-memory follow-ups."""
import tkinter as tk

from . import profile
from .widgets import BG, BLUE, FIELD, GREEN, MUTED, PANEL, TEXT, WindowJob, button


_UNAVAILABLE = 'Profile model unavailable. Enter public IDs manually or see Agent setup (F1).'
_HINT = 'Load public IDs from the selected Agent profile. Nothing is sent.'
_LOCKED = 'Start a new conversation and close file review to use the profile model.'


def _label(parent, variable, color=TEXT):
    return tk.Label(parent, textvariable=variable, bg=parent['bg'], fg=color,
                    anchor='w', justify='left', wraplength=550)


class ActivityWindow:
    def __init__(self, app):
        self.app = app
        self.project = app.project
        self.files = app.files
        self._closed = False
        self._pending = ()
        self._stale = False
        window = self.window = tk.Toplevel(app.root, bg=BG, padx=16, pady=14)
        window.title('Agent activity — Devtonic Suite')
        window.geometry('660x510')
        window.minsize(610, 450)
        self.job = WindowJob(window)
        self.route = tk.StringVar(window), tk.StringVar(window)
        self.state = tk.StringVar(window)
        self.queue_label = tk.StringVar(window)
        self.status = tk.StringVar(window, _HINT)
        close = app.close_activity
        window.protocol('WM_DELETE_WINDOW', close)
        window.bind('<Escape>', self.stop)
        window.bind('<F1>', app.setup)
        window.bind('<Destroy>', self._destroy, add='+')
        self._observers = [(var, var.trace_add('write', self._edited)) for var in (app.provider, app.model)]

        header = tk.Frame(window, bg=BG)
        header.pack(fill='x')
        tk.Label(header, text='Agent activity', font=(app.family, 16, 'bold'),
                 fg=TEXT, bg=BG).pack(side='left')
        self.close_button = button(header, 'Close', close)
        self.close_button.pack(side='right')
        adapter = 'not found · See Agent setup (F1)' if app.agent_missing else 'package detected · Access not verified'
        tk.Label(window, text='Embedded adapter: ' + adapter, bg=BG, fg=BLUE).pack(anchor='w')
        self.revision = profile.agent_revision(app.entry_point)
        tk.Label(window, text='Agent SHA: ' + (self.revision or 'source / unknown'),
                 bg=BG, fg=MUTED, font='TkFixedFont').pack(anchor='w')

        destination = tk.Frame(window, bg=PANEL, padx=10, pady=8)
        destination.pack(fill='x', pady=(12, 8))
        self.load_button = button(destination, 'Use profile model', self.load_route)
        destination.columnconfigure(1, weight=1)
        self.load_button.grid(row=0, column=2, rowspan=2, padx=(8, 0))
        # Keep long IDs scrollable without squeezing the queue out of view.
        self.provider, self.model = [tk.Entry(destination, textvariable=value, state='readonly',
                                             readonlybackground=PANEL, fg=TEXT, relief='flat',
                                             exportselection=False, width=1) for value in self.route]
        for row, (name, field) in enumerate((('Provider', self.provider), ('Model', self.model))):
            tk.Label(destination, text=name, bg=PANEL, fg=MUTED).grid(row=row, column=0, sticky='w', padx=(0, 10))
            field.grid(row=row, column=1, sticky='ew')
        _label(window, self.status, MUTED).pack(fill='x')

        turn = tk.Frame(window, bg=BG)
        turn.pack(fill='x', pady=(10, 6))
        self.stop_button = button(turn, 'Stop (Esc)', self.stop)
        self.stop_button.pack(side='right')
        _label(turn, app.elapsed, MUTED).pack(side='right', padx=10)
        _label(turn, self.state, GREEN).pack(fill='x')

        queue = tk.Frame(window, bg=BG)
        queue.pack(fill='x', pady=(0, 6))
        _label(queue, self.queue_label).pack(side='left')
        self.remove_button = button(queue, 'Remove', self.remove)
        self.remove_button.pack(side='right')
        self.resume_button = button(queue, 'Resume queue', self.resume, GREEN)
        self.resume_button.pack(side='right', padx=6)
        tk.Label(window, text='One turn at a time · Text only, no agent tools or remote workers. File reviews use a '
                 'separate one-time session. Stop cannot recall data already sent to a provider.',
                 bg=BG, fg=MUTED, justify='left', wraplength=560, anchor='w').pack(side='bottom', fill='x', pady=(10, 0))
        rows = tk.Frame(window, bg=PANEL)
        rows.pack(fill='both', expand=True)
        self.queued = tk.Listbox(rows, height=2, bg=PANEL, fg=TEXT, relief='flat', exportselection=False,
                                 selectbackground=FIELD, selectforeground=TEXT, highlightcolor=BLUE)
        scroll = tk.Scrollbar(rows, command=self.queued.yview)
        self.queued.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        self.queued.pack(fill='both', expand=True)
        self.queued.bind('<Delete>', self.remove)
        window.bind('<FocusIn>', lambda _: self.refresh())
        self.refresh()

    def _edited(self, *_):
        # A write followed by undo is still an edit while a read is outstanding.
        if self.job.busy:
            self._stale = True
        elif self.status.get() not in (_LOCKED, _HINT):
            self.status.set(_HINT)

    def _destroy(self, event):
        if event.widget is self.window:
            self._closed = True
            for var, observer in self._observers:
                var.trace_remove('write', observer)

    def _available(self):
        app = self.app
        return (not self._closed and not app.closing and not app.confirming_close and not app.applying
                and app.files is self.files and app.project == self.project)

    def _can_resume(self):
        ws = self.app.workspace
        review = self.app.review
        return (self._available() and ws.paused and not ws.busy and ws.pending
                and not (review and (review.documents or review.changes)))

    def _can_load(self):
        app = self.app
        ws = app.workspace
        # App.route_changed clears retries and reviews. Only populate a fresh conversation.
        return (self._available() and not app.turn and not app.saved_reviews
                and app.review is None and not ws.busy and not ws.pending and not ws.can_retry)

    def _turn_state(self):
        app = self.app
        ws = app.workspace
        if ws.busy:
            title = 'File review · ' if ws.reviewing else ''
            if ws.stopping:
                phase = 'Could not cancel. Waiting for exit…' if ws.cancel_failed else 'Stopping…'
            else:
                phase = 'Waiting for reply…' if ws.waiting_for_reply else 'Opening session…'
            return f'{title}Turn {app.turn} · {phase}'
        if not app.turn:
            return 'Idle · No turn yet'
        result = app.status.get()
        if result not in ('Stopped', 'Reply discarded', 'Turn failed', 'Reply received'):
            result = 'Idle'
        retry = ' · Retry available in chat' if ws.can_retry else ''
        return f'Turn {app.turn} · {result}{retry}'

    def refresh(self):
        """Called from App's existing poll. Elapsed time already has a shared Tk variable."""
        if self._closed:
            return
        app = self.app
        ws = app.workspace
        pending = ws.pending
        provider, model = profile.public_route(app.provider.get(), app.model.get()) or ('—', '—')
        paused = ' · Paused' if pending and ws.paused else ''
        for variable, text in ((self.route[0], provider), (self.route[1], model), (self.state, self._turn_state()),
                               (self.queue_label, f'{len(pending)} queued{paused}')):
            if variable.get() != text:
                variable.set(text)
        if pending != self._pending:
            # Never show the draft, review payload, or arbitrary prompt text here.
            self._pending = pending
            self.queued.delete(0, 'end')
            for index, prompt in enumerate(pending, 1):
                self.queued.insert('end', f'{index}. Chat prompt · {len(prompt):,} characters')
        available = self._available()
        can_load = self._can_load()
        if not can_load and self.job.busy:
            # A turn could finish and be reset before the worker returns.
            self._stale = True
        elif not can_load and self.status.get() != _LOCKED:
            self.status.set(_LOCKED)
        elif can_load and self.status.get() == _LOCKED:
            self.status.set(_HINT)
        for control, enabled in (
            (self.stop_button, available and ws.can_stop),
            (self.resume_button, self._can_resume()), (self.remove_button, available and pending),
            (self.load_button, can_load and not self.job.busy),
        ):
            state = 'normal' if enabled else 'disabled'
            if control['state'] != state:
                control.configure(state=state)

    def stop(self, _event=None):
        if self._available() and self.app.workspace.can_stop:
            self.app.stop()
        return 'break'

    def resume(self):
        if self._can_resume():
            self.app.resume()

    def remove(self, _event=None):
        if self._available():
            selected = self.queued.curselection()
            ws = self.app.workspace
            if selected and ws.pending == self._pending and selected[0] < len(self._pending):
                ws.remove(selected[0])
                self.app.refresh_queue()
            self.refresh()
        return 'break'

    def load_route(self):
        """Explicit action shared with the main window; never starts a session."""
        if self._closed or self.job.busy:
            return
        if not self._can_load():
            self.status.set(_LOCKED)
            return
        path = profile.config_path()
        if path is None or (self.project and path.is_relative_to(self.project)):
            self.status.set(_UNAVAILABLE)
            return
        self._stale = False
        self.status.set('Reading profile model…')
        workspace = self.app.workspace
        generation = workspace.generation
        self.job.start('profile', profile.read_route, (path,),
                       lambda result, error: self._loaded(path, workspace, generation, result, error), _UNAVAILABLE)
        self.app.refresh_queue()

    def _loaded(self, path, workspace, generation, snapshot, error):
        if self._closed or getattr(self.app, 'activity', self) is not self:
            return
        result, version = snapshot or (None, None)
        if (self.app.workspace is not workspace or workspace.generation != generation
                or not self._can_load() or self._stale or path != profile.config_path()
                or (version is not None and version != profile.route_version(path))):
            self.status.set('Destination or workspace changed. Profile model not applied.')
        elif (error or version is None or not isinstance(result, tuple) or len(result) != 2
              or not profile.public_route(*result)):
            self.status.set(_UNAVAILABLE)
        else:
            provider, model = result
            self.app.provider.set(provider)
            self.app.model.set(model)
            self.status.set('Profile IDs filled in. Check both before sending. No settings changed.')
        self.app.refresh_queue()
