"""Explicit consent and per-file decisions in a project-scoped native window."""
import tkinter as tk
from tkinter import ttk

from .project import ProjectError, review_writes_supported
from .review import MAX_HISTORY, Request, validate_selection
from .widgets import BG, BLUE, GREEN, MUTED, PANEL, TEXT, WindowJob, bind_traversal, button, checkbutton


_GUIDE = ('Write a draft in chat. Open a saved file in the editor (F2), then choose Add open file here. '
          'Repeat for up to four files. Nothing is sent until you check the preview and choose Send once.')
_EDITOR = 'Wait for the editor or save or discard unsaved edits first.'


def _invoke_now(event):
    # Tk's Button class can defer a key press for 100 ms, then restore old state
    # and invoke against a *different* selection. Decide on the current view.
    event.widget.invoke()
    return 'break'


class ReviewWindow:
    def __init__(self, app):
        self.app = app
        self.project = app.files
        window = self.window = tk.Toplevel(app.root, bg=BG, padx=14, pady=12)
        window.title(f'File review — {self.project.root.name} — Devtonic Suite')
        window.geometry('880x640')
        window.minsize(730, 520)
        window.protocol('WM_DELETE_WINDOW', app.close_review)
        window.bind('<Escape>', self.cancel)
        window.bind('<F2>', app.show_files)
        self.job = WindowJob(window)
        self.confirmed = tk.BooleanVar(window)
        self.status = tk.StringVar(window)
        self.destination = tk.StringVar(window)
        self.heading = tk.StringVar(window)

        project = tk.Entry(window, textvariable=app.folder, state='readonly', readonlybackground=BG,
                           fg=MUTED, relief='flat')
        project.pack(fill='x')
        project.xview_moveto(1)
        tools = tk.Frame(window, bg=BG)
        tools.pack(fill='x', pady=8)
        self.editor_button = button(tools, 'Open editor  F2', app.show_files)
        self.add_button = button(tools, 'Add open file', self.add)
        self.remove_button = button(tools, 'Remove', self.remove)
        self.preview_button = button(tools, 'Preview prompt', self.preview)
        self.cancel_button = button(tools, 'Cancel', self.cancel)
        for control in (self.editor_button, self.add_button, self.remove_button, self.preview_button):
            control.pack(side='left', padx=(0, 6))
        self.cancel_button.pack(side='right')
        row = tk.Frame(window, bg=BG)
        row.pack(fill='x')
        self.files = ttk.Combobox(row, width=1, exportselection=False)
        self.files.pack(side='left', expand=True, fill='x')
        self.files.bind('<<ComboboxSelected>>', self._select)
        self.answer_button = button(row, 'Answer', self.show_answer)
        self.diff_button = button(row, 'Show diff', self.show_diff)
        self.reject_button = button(row, 'Reject', self.reject)
        self.accept_button = button(row, 'Accept & save', self.accept, GREEN)
        for control in (self.answer_button, self.diff_button, self.reject_button, self.accept_button):
            control.pack(side='left', padx=(6, 0))

        tk.Label(window, textvariable=self.destination, bg=BG, fg=TEXT, justify='left',
                 anchor='w', wraplength=680).pack(fill='x', pady=(8, 0))
        tk.Label(window, textvariable=self.heading, fg=GREEN, bg=BG, anchor='w',
                 justify='left', wraplength=680).pack(fill='x', pady=4)
        tk.Label(window, textvariable=self.status, bg=BG, fg=MUTED, justify='left', anchor='w',
                 wraplength=680).pack(side='bottom', fill='x', pady=(8, 0))
        saved = tk.Frame(window, bg=BG)
        saved.pack(side='bottom', fill='x')
        tk.Label(saved, text='Verified saves', bg=BG, fg=TEXT).pack(side='left')
        self.history = ttk.Combobox(saved, width=1, exportselection=False)
        self.history.pack(side='left', expand=True, fill='x', padx=8)
        self.history.bind('<<ComboboxSelected>>', self.show_saved)
        self.saved_button = button(saved, 'Saved diff', self.show_saved)
        self.saved_button.pack(side='left')
        self.compare_button = button(saved, 'Compare now', self.compare)
        self.compare_button.pack(side='left', padx=(6, 0))
        consent = tk.Frame(window, bg=BG)
        consent.pack(side='bottom', fill='x', pady=8)
        self.confirm_button = checkbutton(consent, 'I checked the full contents and destination',
                                          self.confirmed, self.controls)
        self.confirm_button.pack(side='left')
        self.send_button = button(consent, 'Send once', self.send, GREEN)
        self.send_button.pack(side='right')
        for control in (self.add_button, self.remove_button, self.preview_button, self.cancel_button,
                        self.send_button, self.answer_button, self.diff_button, self.reject_button,
                        self.accept_button, self.saved_button, self.compare_button):
            for sequence in ('<space>', '<<Invoke>>', '<Return>'):
                control.bind(sequence, _invoke_now)
        view = tk.Frame(window, bg=PANEL)
        view.pack(fill='both', expand=True)
        self.body = tk.Text(view, width=1, height=1, wrap='none', font='TkFixedFont', bg=PANEL,
                            fg=TEXT, relief='flat', padx=10, pady=8, exportselection=False, takefocus=True)
        horizontal = tk.Scrollbar(view, orient='horizontal', command=self.body.xview)
        vertical = tk.Scrollbar(view, command=self.body.yview)
        self.body.configure(xscrollcommand=horizontal.set, yscrollcommand=vertical.set)
        horizontal.pack(side='bottom', fill='x')
        vertical.pack(side='right', fill='y')
        self.body.pack(fill='both', expand=True)
        bind_traversal(self.body)
        for tag, color in (('+', GREEN), ('-', '#ffaaaa'), ('@', BLUE)):
            self.body.tag_configure(tag, foreground=color)
        self._history()
        self.clear('Finish chat and clear the queue before starting a review.' if
                   app.workspace.busy or app.workspace.pending else 'Only trusted project text. Never share secrets.')

    def _display(self, heading, text, *, diff=False):
        self.heading.set(heading)
        self.body.configure(state='normal', wrap='none' if diff else 'char')
        self.body.delete('1.0', 'end')
        self.body.insert('1.0', text)
        if diff:
            for index, line in enumerate(text.splitlines(), 1):
                if line.startswith(('+', '-', '@')):
                    self.body.tag_add(line[0], f'{index}.0', f'{index}.end')
        self.body.yview_moveto(0)
        self.body.xview_moveto(0)
        self.body.configure(state='disabled')
        self.controls()

    def controls(self):
        ws = self.app.workspace
        idle = not self.job.busy and not ws.busy
        selecting = idle and not ws.pending and not self.changes
        preview = selecting and self.request is not None and not self.app.agent_missing
        deciding = idle and bool(self.changes)
        viewing = deciding and self.shown is not None
        history = bool(self.app.saved_reviews) and not self.job.busy and not ws.reviewing and not (
            self.documents or self.changes)
        self.files.configure(state='readonly' if idle and (self.documents or self.changes) else 'disabled')
        self.history.configure(state='readonly' if history else 'disabled')
        for control, enabled in (
            (self.editor_button, not self.job.busy), (self.add_button, selecting),
            (self.remove_button, selecting and self.documents), (self.preview_button, selecting and self.documents),
            (self.confirm_button, preview), (self.send_button, preview and self.confirmed.get()),
            (self.answer_button, deciding), (self.diff_button, deciding), (self.reject_button, viewing),
            (self.accept_button, viewing and review_writes_supported()), (self.cancel_button, not self.job.busy),
            (self.saved_button, history), (self.compare_button, history),
        ):
            control.configure(state='normal' if enabled else 'disabled')

    def _list(self, paths):
        self.files.configure(values=paths)
        if paths:
            self.files.current(0)
        else:
            self.files.set('')

    def clear(self, message):
        self.documents = self.changes = ()
        self.request = self.shown = self.route = None
        self.answer = ''
        self.confirmed.set(False)
        self.destination.set('Local only · No file access for the agent')
        self._list(())
        self.status.set(message)
        self._display('Choose individual files', _GUIDE)

    def cancel(self, _event=None):
        if not self.job.busy:
            if self.app.workspace.reviewing:
                self.app.stop()
                self.status.set('Stopping review… This cannot recall data already sent.')
            else:
                self.clear('Cancelled. Previously verified saves are unchanged.')
        return 'break'

    def _available(self):
        app = self.app
        return (app.review is self and app.files is self.project and not self.job.busy
                and not app.closing and not app.confirming_close and not app.workspace.busy
                and not (app.backlog and app.backlog.confirming))

    def _clean(self):
        ed = self.app.editor
        if ed and (ed.busy or ed.dirty or ed.confirming):
            raise ProjectError(_EDITOR)

    def _selected(self, documents):
        self.clear('Only these files will be included. Check the full preview before sending.')
        self.documents = documents
        if documents:
            paths = [doc.path.as_posix() for doc in documents]
            self._list(paths)
            self.files.current(len(paths) - 1)
            self._display(f'{len(paths)} selected · Saved versions', '\n'.join(paths))

    def add(self):
        if not self._available() or self.changes or self.app.workspace.pending:
            return
        if self.request:
            self._selected(self.documents)  # Any selection attempt retires prior consent.
        ed = self.app.editor
        try:
            self._clean()
            if not ed or not ed.document or ed.project is not self.project:
                raise ProjectError('Open a saved file in the editor first (F2).')
            docs = (*self.documents, ed.document)
            validate_selection(docs)
            self._selected(docs)
        except ProjectError as exc:
            self.status.set(str(exc))

    def remove(self):
        index = self.files.current()
        if self.documents and index >= 0:
            self._selected(self.documents[:index] + self.documents[index + 1:])

    def _request(self):
        self._clean()
        return Request(self.project, self.app.provider.get(), self.app.model.get(),
                       self.app.input.get('1.0', 'end-1c').strip(), self.documents)

    def preview(self):
        if not self._available() or self.changes or self.app.workspace.pending:
            return
        self.confirmed.set(False)
        try:
            self.request = self._request()
        except ProjectError as exc:
            self._selected(self.documents)
            self.status.set(str(exc))
            return
        self.destination.set(f'Provider: {self.request.provider}   ·   Model: {self.request.model}')
        self.status.set('Agent adapter unavailable. See Agent setup (F1).' if self.app.agent_missing else
                        'New session, no chat history. Agent routes this request; the provider may retain it.')
        self._display('Full message to send once · Check for private data', self.request.message)

    def send(self):
        app = self.app
        request = self.request
        if (not self._available() or app.workspace.pending or app.agent_missing
                or not request or not self.confirmed.get()):
            return
        try:
            if self._request() != request or self.body.get('1.0', 'end-1c') != request.message:
                raise ProjectError('Draft or destination changed. Preview the message again.')
        except ProjectError as exc:
            self._selected(self.documents)
            self.status.set(str(exc))
            return
        app.workspace.send_review(request)
        self.route = (request.provider, request.model)
        self.request = None
        self.documents = ()
        self._list(())
        self.confirmed.set(False)
        app.input.delete('1.0', 'end')
        app.input.edit_reset()
        app.started(request.prompt)
        self.turn = app.turn
        self.status.set('Cancel or Esc stops the turn and discards the reply.')
        self._display(f'Turn {self.turn} · Checking files and requesting review…', '')

    def finished(self, kind, result):
        if kind != 'review':
            self.clear(result)
        elif not self._current():
            self.clear('Review expired. Nothing applied.')
        else:
            self.changes = result.changes
            self.answer = result.answer
            self._list([p.before.path.as_posix() for p in self.changes])
            self.show_answer()

    def _current(self):
        return (self.route == (self.app.provider.get(), self.app.model.get())
                and self.turn == self.app.turn and self._available())

    def _select(self, _event):
        if self.changes and not self.job.busy:
            self.show_answer()

    def show_answer(self):
        self.shown = None
        self.status.set('Choose Show diff to decide on one proposal. Cancel discards all remaining proposals.'
                        if self.changes else 'No pending edits.')
        self._display(f'Turn {self.turn} · Model answer · {len(self.changes)} pending', self.answer)

    def show_diff(self):
        index = self.files.current()
        if not self._current() or not 0 <= index < len(self.changes):
            return
        self.shown = self.changes[index]
        self.status.set('Accept & save replaces only this file. Inspect every change first.'
                        if review_writes_supported() else 'Accept unavailable: cannot verify permissions here.')
        self._display(f'Turn {self.turn} · Proposed diff · Saved baseline → suggestion', self.shown.diff, diff=True)

    def _visible(self):
        index = self.files.current()
        return (self._current() and 0 <= index < len(self.changes) and self.changes[index] is self.shown
                and self.body.get('1.0', 'end-1c') == self.shown.diff)

    def _decided(self, proposal):
        self.changes = tuple(p for p in self.changes if p is not proposal)
        self._list([p.before.path.as_posix() for p in self.changes])
        self.show_answer()

    def reject(self):
        if self._visible():
            self._decided(self.shown)
            self.status.set('Rejected. Nothing written for this proposal.')

    def accept(self):
        if not self._visible() or not review_writes_supported():
            return
        if self.app.editor and not self.app.editor.lock_for_review():
            self.status.set(_EDITOR)
            return
        self.status.set('Saving and verifying… Wait for the result before closing.')
        proposal = self.shown
        self.job.start('apply', proposal.apply, (self.turn,),
                       lambda receipt, error: self._applied(proposal, receipt, error),
                       'Save not verified. Inspect the file on disk.', ProjectError)
        self.app.refresh_queue()

    def _applied(self, proposal, receipt, error):
        if self.app.editor:
            self.app.editor.finish_review(proposal.before, receipt.saved if receipt else None)
        self._decided(proposal)
        if error:
            self.status.set('Not verified. Inspect disk. ' + error)
        else:
            history = self.app.saved_reviews
            history.insert(0, receipt)
            del history[MAX_HISTORY:]
            self._history()
            message = f'Turn {receipt.turn} · Verified save: {receipt.saved.path.as_posix()}'
            self.app.append('Suite', message)
            self.status.set(message)
            if not self.changes:
                self.show_saved()
        self.app.refresh_queue()

    def _history(self):
        values = [f'Turn {r.turn} · {r.saved.path.as_posix()}' for r in self.app.saved_reviews]
        self.history.configure(values=values)
        if values:
            self.history.current(0)

    def show_saved(self, _event=None):
        if self.job.busy or self.history.current() < 0 or self.documents or self.changes:
            return
        receipt = self.app.saved_reviews[self.history.current()]
        self.destination.set('Local only · Conversation memory')
        self.status.set('Historical diff from the confirmed input to the verified save. Not a live Git status.')
        self._display(f'Saved diff · Turn {receipt.turn} · Baseline → verified file', receipt.diff, diff=True)

    def compare(self):
        receipt = self.app.saved_reviews[self.history.current()]
        self.destination.set('Local only · One file on disk')
        self.status.set('Comparing…')
        self.job.start('compare', receipt.compare, (), self._compared, 'Cannot compare this file.', ProjectError)
        self._display(f'Turn {receipt.turn} · Verified save → current working tree', '')

    def _compared(self, text, error):
        self.status.set('Comparison unavailable. ' + error if error else 'Disk snapshot, excluding unsaved buffers.')
        self._display(self.heading.get(), text or '', diff=True)
