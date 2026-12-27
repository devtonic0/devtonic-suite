"""Native project workspace. No local server, WebView or shell subprocess."""
from pathlib import Path
from time import monotonic
import tkinter as tk
from tkinter import filedialog, messagebox
from tkinter.scrolledtext import ScrolledText

from .editor import Editor
from .progress_view import ProgressWindow
from .project import Project, ProjectError
from .review_view import ReviewWindow
from .runtime import agent_missing, id_text, route_defaults, valid_route
from .usage_view import UsageWindow
from .widgets import BG, BLUE, FIELD, GREEN, MUTED, PANEL, TEXT, bind_traversal, button
from .workspace import Workspace, open_session


class App:
    def __init__(self, root, factory=open_session):
        self.root = root
        self.workspace = Workspace(factory)
        self.agent_missing = factory is open_session and agent_missing()
        self.project = None
        self.files = None
        self.editor = None
        self.backlog = None
        self.usage = None
        self.review = None
        self.saved_reviews = []
        self.closing = False
        self.confirming_close = False
        root.title('Devtonic Suite')
        root.geometry('1000x680')
        root.minsize(780, 520)
        root.configure(bg=BG)
        root.protocol('WM_DELETE_WINDOW', self.close)
        provider, model = route_defaults()
        self.model = tk.StringVar(root, model)
        self.provider = tk.StringVar(root, provider)
        self.folder = tk.StringVar(root, 'Choose a trusted project')
        self.status = tk.StringVar(root, 'Ready')
        self.current = tk.StringVar(root)
        self.elapsed = tk.StringVar(root)

        rail = tk.Frame(root, bg=PANEL, padx=20, pady=14, width=258)
        rail.pack(side='left', fill='y')
        rail.pack_propagate(False)
        self.label(rail, 'Devtonic Suite', 18, TEXT).pack(anchor='w')
        self.label(rail, 'NATIVE PREVIEW', 9, GREEN).pack(anchor='w', pady=(2, 14))
        self.label(rail, 'PROJECT').pack(anchor='w')
        self.folder_view = tk.Entry(rail, textvariable=self.folder, state='readonly',
                                    readonlybackground=PANEL, fg=TEXT, relief='flat')
        self.folder_view.pack(fill='x', pady=(4, 8))
        picker = button(rail, 'Open folder…', self.pick)
        picker.pack(fill='x')
        self.controls = [picker]
        self.files_button = button(rail, 'Files & editor  F2', self.show_files)
        self.files_button.configure(state='disabled')
        self.files_button.pack(fill='x', pady=(6, 0))
        root.bind('<F2>', self.show_files)
        panels = tk.Frame(rail, bg=PANEL)
        panels.pack(fill='x', pady=(6, 0))
        self.progress_button = button(panels, 'Progress  F5', self.show_backlog)
        self.progress_button.configure(state='disabled', padx=4)
        self.progress_button.pack(side='left', expand=True, fill='x')
        root.bind('<F5>', self.show_backlog)
        self.usage_button = button(panels, 'Usage  F4', self.show_usage)
        self.usage_button.configure(padx=4)
        self.usage_button.pack(side='left', expand=True, fill='x', padx=(6, 0))
        root.bind('<F4>', self.show_usage)
        validate = (root.register(self.validate_id), '%P')
        for name, variable in [('Provider', self.provider), ('Model', self.model)]:
            self.label(rail, name.upper()).pack(anchor='w', pady=(12, 4))
            field = tk.Entry(rail, textvariable=variable, bg=FIELD, fg=TEXT, relief='flat',
                             insertbackground=TEXT, validate='key', validatecommand=validate)
            field.pack(fill='x', ipady=6)
            self.controls.append(field)
            observer = variable.trace_add('write', self.route_changed)
            # Variable traces belong to the interpreter, not the window.
            field.bind('<Destroy>', lambda _, var=variable, name=observer: var.trace_remove('write', name))
        self.label(rail, 'IDs only. Never enter a key here or in chat.', 10).pack(anchor='w', pady=(10, 6))
        self.setup_button = button(rail, 'Agent setup…  F1', self.setup)
        self.setup_button.pack(fill='x')
        root.bind('<F1>', self.setup)
        clear = button(rail, 'New conversation', self.reset)
        clear.pack(side='bottom', fill='x', pady=6)
        self.controls.append(clear)

        body = tk.Frame(root, bg=BG, padx=22, pady=22)
        body.pack(side='right', expand=True, fill='both')
        header = tk.Frame(body, bg=BG)
        header.pack(fill='x', pady=(0, 8))
        header.columnconfigure(0, weight=1)
        tk.Label(header, textvariable=self.status, font=('TkDefaultFont', 11, 'bold'),
                 fg=GREEN, bg=BG, wraplength=335, justify='left').grid(row=0, column=0, sticky='w')
        tk.Label(header, textvariable=self.elapsed, fg=MUTED, bg=BG,
                 font='TkFixedFont').grid(row=0, column=1, sticky='e')
        tk.Label(header, textvariable=self.current, fg=TEXT, bg=BG, width=1,
                 anchor='w').grid(row=1, column=0, sticky='ew')
        self.review_button = button(header, 'Review files  F6', self.show_review)
        self.review_button.configure(state='disabled')
        self.review_button.grid(row=1, column=1, sticky='e')
        root.bind('<F6>', self.show_review)
        self.retry_button = button(header, 'Retry', self.retry)
        self.retry_button.grid(row=1, column=2, sticky='e', padx=(6, 0))
        root.bind('<Escape>', self.stop)
        bottom = tk.Frame(body, bg=BG)
        bottom.pack(side='bottom', fill='x')
        self.input = tk.Text(bottom, bg=FIELD, fg=TEXT, insertbackground=TEXT, wrap='word',
                             relief='flat', padx=12, pady=10, height=4, width=20, undo=True)
        self.input.pack(fill='x', pady=(12, 9))
        mac = root.tk.call('tk', 'windowingsystem') == 'aqua'
        self.input.bind('<Return>', self.send)
        self.input.bind('<Shift-Return>', lambda event: None)  # Tk inserts the newline
        self.input.bind('<Control-Return>', self.interrupt)
        bind_traversal(self.input)
        if mac:
            self.input.bind('<Command-Return>', self.interrupt)
        self.queue_panel = tk.Frame(bottom, bg=PANEL, padx=8, pady=6)
        queue_header = tk.Frame(self.queue_panel, bg=PANEL)
        queue_header.pack(fill='x')
        self.queue_label = self.label(queue_header, '', 10)
        self.queue_label.pack(side='left')
        button(queue_header, 'Remove', self.remove).pack(side='right')
        self.resume_button = button(queue_header, 'Resume queue', self.resume, GREEN)
        self.queued = tk.Listbox(self.queue_panel, height=3, relief='flat', bg=PANEL, fg=TEXT,
                                 highlightthickness=0, exportselection=False,
                                 selectbackground=FIELD, selectforeground=TEXT)
        scrollbar = tk.Scrollbar(self.queue_panel, command=self.queued.yview)
        self.queued.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side='right', fill='y')
        self.queued.pack(fill='x', pady=(4, 0))
        self.queued.bind('<Delete>', self.remove)
        self.submit = button(bottom, 'Send', self.send, GREEN)
        self.submit.pack(side='right')
        self.stop_button = button(bottom, 'Stop (Esc)', self.stop)
        self.stop_button.pack(side='right', padx=8)
        self.interrupt_button = button(bottom, 'Interrupt & send', self.interrupt)
        shortcut = '⌘' if mac else 'Ctrl'
        self.label(bottom, f'Shift+Enter: new line\n{shortcut}+Enter: interrupt', 9).pack(side='left')
        self.transcript = ScrolledText(body, wrap='word', bg=BG, fg=TEXT, state='disabled',
                                       relief='flat', width=30, height=12, font=('TkDefaultFont', 12))
        self.transcript.pack(expand=True, fill='both')
        self.transcript.tag_configure('You', foreground=BLUE, spacing1=10)
        self.transcript.tag_configure('Agent', foreground=GREEN, spacing1=10)
        self.transcript.tag_configure('Suite', foreground=MUTED, spacing1=10)
        self.reset()

    @staticmethod
    def label(parent, text, size=9, color=MUTED):
        return tk.Label(parent, text=text, fg=color, bg=parent['bg'], font=('TkDefaultFont', size),
                        justify='left', wraplength=210)

    def setup(self, _event=None):
        messagebox.showinfo('Agent setup', (
            '1. Use the matching Devtonic Agent in the same Python environment as Suite. '
            'See Setup in the Suite README.\n\n'
            '2. In Agent’s provider settings for this profile, sign in and choose a model. '
            'Keep credentials in Agent, never in Suite.\n\n'
            '3. Return here, check the provider name and model ID, then send your prompt. '
            'Remove paused prompts before changing these fields.\n\n'
            'Agent instructions: https://github.com/devtonic0/devtonic-agent'
        ), parent=self.root)
        return 'break'

    def validate_id(self, value):
        if id_text(value):
            return True
        self.status.set('Use IDs only, not keys or URLs. See Agent setup (F1).')
        return False

    def route_changed(self, *_):
        if self.workspace.busy or self.workspace.pending:
            return
        if self.review and not self.review.job.busy:
            self.review.clear('Destination changed. Start a fresh review.')
        self.workspace.discard_retry()
        self.retry_button.grid_remove()
        self.current.set('')
        self.elapsed.set('')
        if self.agent_missing:
            self.status.set('Agent adapter not found. See Agent setup (F1).')
        elif not self.project:
            self.status.set('Open a trusted project folder')
        elif not valid_route(self.provider.get(), self.model.get()):
            self.status.set('Enter a provider and model ID. See Agent setup (F1).')
        else:
            self.status.set('Ready to send')

    def pick(self):
        path = filedialog.askdirectory(parent=self.root, mustexist=True)
        if path:
            self.choose(Path(path))

    def choose(self, path):
        if self.closing or self.confirming_close or self.workspace.busy or self.workspace.pending:
            return
        try:
            files = Project(path)
        except ProjectError as exc:
            self.status.set(str(exc))
            return
        if not self.close_project_windows():
            return
        self.files = files
        self.project = files.root
        self.files_button.configure(state='normal')
        self.progress_button.configure(state='normal')
        self.review_button.configure(state='normal')
        self.folder.set(str(self.project))
        self.folder_view.xview_moveto(1)
        self.reset()

    def show_files(self, _event=None):
        if self.files is None or self.closing or self.confirming_close or self.applying:
            return 'break'
        if self.editor is None:
            self.editor = Editor(self.root, self.files)
            self.editor.window.protocol('WM_DELETE_WINDOW', self.close_editor)
            self.editor.window.bind('<Escape>', self.stop)
            self.editor.window.bind('<F1>', self.setup)
            self.editor.window.bind('<F6>', self.show_review)
        else:
            self.editor.window.deiconify()
            self.editor.window.lift()
        return 'break'

    def close_editor(self):
        if self.editor is not None:
            if not self.editor.close():
                return False
            self.editor = None
        return True

    @property
    def applying(self):
        return self.review is not None and self.review.job.busy == 'apply'

    def show_review(self, _event=None):
        if self.files is not None and not self.closing and not self.confirming_close:
            if self.review is None:
                self.review = ReviewWindow(self)
            else:
                self.review.window.deiconify()
                self.review.window.lift()
        return 'break'

    def close_review(self):
        if self.applying:
            self.review.status.set('Saving… Wait for verification before closing.')
            return
        if self.review:
            if self.workspace.reviewing:
                self.stop()
            self.review.window.destroy()
            self.review = None

    def show_usage(self, _event=None):
        if self.closing or self.confirming_close:
            return 'break'
        if self.usage is None:
            self.usage = UsageWindow(self.root)
            self.usage.window.protocol('WM_DELETE_WINDOW', self.close_usage)
            self.usage.window.bind('<Escape>', self.stop)
        else:
            self.usage.window.deiconify()
            self.usage.window.lift()
        return 'break'

    def close_usage(self):
        if self.usage:
            self.usage.window.destroy()
            self.usage = None

    def show_backlog(self, _event=None):
        if self.files is None or self.closing or self.confirming_close:
            return 'break'
        if self.backlog is None:
            self.backlog = ProgressWindow(self.root, self.files)
            self.backlog.window.protocol('WM_DELETE_WINDOW', self.close_backlog)
            self.backlog.window.bind('<Escape>', self.stop)
        else:
            self.backlog.window.deiconify()
            self.backlog.window.lift()
        return 'break'

    def close_backlog(self):
        if self.backlog and self.backlog.can_close():
            self.backlog.window.destroy()
            self.backlog = None

    def close_project_windows(self):
        # Neither buffer is discarded if the second confirmation is declined.
        if self.applying:
            self.status.set('Wait for review verification before leaving the project.')
            return False
        if self.backlog and not self.backlog.can_close():
            return False
        if not self.close_editor():
            return False
        if self.backlog:
            self.backlog.window.destroy()
            self.backlog = None
        self.close_review()
        return True

    def reset(self):
        if self.applying:
            return
        self.close_review()
        self.saved_reviews.clear()
        self.turn = 0
        self.workspace.reset()
        self.transcript.configure(state='normal')
        self.transcript.delete('1.0', 'end')
        self.input.delete('1.0', 'end')
        self.input.edit_reset()
        self.append('Suite', 'Open a trusted folder and check your provider and model. '
                    'Need to configure an account? Choose Agent setup (F1).\n\n'
                    'Press Enter to send. Your provider may receive your messages and project context.')
        self.route_changed()
        self.refresh_queue()
        if not self.project:
            self.controls[0].focus_set()
        elif not self.provider.get() or not self.model.get():
            self.controls[1 if not self.provider.get() else 2].focus_set()
        else:
            self.input.focus_set()

    def append(self, speaker, text):
        self.transcript.configure(state='normal')
        self.transcript.insert('end', speaker + '\n', speaker)
        self.transcript.insert('end', text + '\n\n')
        self.transcript.configure(state='disabled')
        self.transcript.see('end')

    def refresh_queue(self):
        ws = self.workspace
        pending = ws.pending
        if ws.busy:
            self.progress()
        if ws.can_retry:
            self.retry_button.grid()
        else:
            self.retry_button.grid_remove()
        for control in self.controls:
            control.configure(state='disabled' if ws.busy or pending or self.applying else 'normal')
        if self.review:
            self.review.controls()
        self.submit.configure(text='Queue' if ws.busy or pending else 'Send')
        self.stop_button.configure(state='normal' if ws.can_stop else 'disabled')
        if ws.busy and not ws.stopping:
            self.interrupt_button.pack(side='right')
        else:
            self.interrupt_button.pack_forget()
        if not pending:
            self.queue_panel.pack_forget()
            return
        self.queue_panel.pack(before=self.input, fill='x', pady=(6, 0))
        suffix = ' · Paused' if ws.paused else ''
        self.queue_label.configure(text=f'{len(pending)} queued{suffix}')
        if ws.paused and not ws.busy:
            self.resume_button.pack(side='right', padx=6)
        else:
            self.resume_button.pack_forget()
        self.queued.delete(0, 'end')
        for i, text in enumerate(pending, start=1):
            self.queued.insert('end', f'{i}. ' + ' '.join(text.split()))
        self.queued.configure(height=min(3, len(pending)))
        self.queued.selection_set(0)

    def remove(self, _event=None):
        selected = self.queued.curselection()
        if selected:
            self.workspace.remove(selected[0])
            self.refresh_queue()
        return 'break'

    def interrupt(self, _event=None):
        return self.send(interrupt=self.workspace.busy)

    def review_pending(self):
        # Enter must not bypass a preview, send the draft separately or retire a proposal.
        if self.review and (self.review.documents or self.review.changes or self.applying):
            self.status.set('Finish or cancel the file review first (F6).')
            return True
        return False

    def send(self, _event=None, *, interrupt=False):
        if self.closing or self.confirming_close or self.review_pending():
            return 'break'
        prompt = self.input.get('1.0', 'end').strip()
        enqueue = self.workspace.busy or self.workspace.pending
        try:
            if enqueue:
                self.workspace.enqueue(prompt, interrupt=interrupt)
            else:
                if not valid_route(self.provider.get(), self.model.get()):
                    raise ValueError('Enter a provider and model ID. See Agent setup (F1).')
                self.workspace.send(self.project, self.model.get(), self.provider.get(), prompt)
        except ValueError as exc:
            self.status.set(str(exc))
            return 'break'
        self.input.delete('1.0', 'end')
        if not enqueue:
            self.started(prompt)
        else:
            self.refresh_queue()
        self.input.focus_set()
        return 'break'

    def started(self, prompt):
        self.turn += 1
        self.started_at = monotonic()
        if self.workspace.reviewing:
            self.current.set(f'File review · Turn {self.turn}')
            self.append('Suite', f'Turn {self.turn} · One-time file review requested (F6).')
        else:
            preview = ' '.join(prompt.split())
            self.current.set('Prompt: ' + (preview[:64] + '…' if len(preview) > 64 else preview))
            self.append('You', prompt)
        self.refresh_queue()
        self.root.after(60, self.check)

    def progress(self):
        # Reuse the result poll; no animation or second timer that can outlive a turn.
        minutes, seconds = divmod(int(monotonic() - self.started_at), 60)
        elapsed = f'{minutes:02d}:{seconds:02d} elapsed'
        if self.elapsed.get() != elapsed:
            self.elapsed.set(elapsed)
        ws = self.workspace
        if ws.stopping:
            state = 'Could not cancel. Waiting for the turn to finish…' if ws.cancel_failed else 'Stopping…'
        else:
            state = 'Waiting for reply…' if ws.waiting_for_reply else 'Opening session…'
        if self.status.get() != state:
            self.status.set(state)

    def retry(self):
        if self.closing or self.confirming_close or self.review_pending():
            return
        try:
            prompt = self.workspace.retry(self.project, self.model.get(), self.provider.get())
        except ValueError as exc:
            self.status.set(str(exc))
            return
        if prompt:
            self.started(prompt)
            self.input.focus_set()

    def resume(self, *, automatic=False):
        if self.closing or self.confirming_close:
            return
        if not automatic and self.review_pending():
            self.refresh_queue()
            return
        try:
            prompt = self.workspace.start_next(resume=not automatic)
        except ValueError as exc:
            self.status.set(str(exc))
            prompt = None
        if prompt:
            self.started(prompt)
        else:
            self.refresh_queue()
        if not automatic:
            self.input.focus_set()

    def check(self):
        # askyesno runs a nested event loop. Leave the result queued until
        # we know whether to continue normally or discard pending work.
        self.progress()
        reviewing = self.workspace.reviewing
        result = None if self.confirming_close else self.workspace.receive()
        if result is None:
            self.root.after(60, self.check)
            return
        if self.closing:
            self.workspace.reset()
            self.root.destroy()
            return
        kind, text = result
        if reviewing and self.review:
            self.review.finished(kind, text)
        if kind == 'review':
            text = f'Turn {self.turn} · See file review (F6). Nothing applied automatically.'
        self.append('Agent' if kind == 'answer' else 'Suite', text)
        if not self.workspace.can_retry:
            self.current.set('')
        if kind == 'stopped':
            self.status.set('Reply discarded' if self.workspace.cancel_failed else 'Stopped')
        else:
            self.status.set('Turn failed' if kind == 'error' else 'Reply received')
        self.resume(automatic=True)

    def stop(self, _event=None):
        if self.workspace.can_stop:
            self.workspace.stop()
            self.refresh_queue()
        return 'break'

    def close(self):
        if self.closing or self.confirming_close:
            return
        self.confirming_close = True
        try:
            if self.workspace.busy or self.workspace.pending:
                if not messagebox.askyesno('Devtonic Suite', 'Stop work, discard queued prompts and close?'):
                    return
            if not self.close_project_windows():
                return
        finally:
            self.confirming_close = False
        self.closing = True
        self.close_usage()
        if self.workspace.busy:
            self.stop()
        else:
            self.workspace.reset()
            self.root.destroy()


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()
