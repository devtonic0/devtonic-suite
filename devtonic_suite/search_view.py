"""Temporary search rail for the local editor."""
from threading import Event
import tkinter as tk

from .project import ProjectError
from .search import search
from .widgets import BG, BLUE, FIELD, GREEN, MUTED, PANEL, TEXT, WindowJob, button


class SearchPane:
    def __init__(self, parent, editor):
        frame = self.frame = tk.Frame(parent, bg=PANEL)
        self.editor = editor
        self.job = WindowJob(frame)
        self.cancel = None
        self.project = None
        self.names = False
        self.hits = ()
        self.query = tk.StringVar(frame)
        self.status = tk.StringVar(frame)
        self.heading = tk.Label(frame, bg=PANEL, fg=GREEN, anchor='w')
        self.heading.pack(fill='x')
        bar = tk.Frame(frame, bg=PANEL)
        bar.pack(fill='x', pady=6)
        self.entry = tk.Entry(bar, textvariable=self.query, width=1, bg=FIELD, fg=TEXT,
                              insertbackground=TEXT, relief='flat', exportselection=False)
        self.entry.pack(side='left', fill='x', expand=True, ipady=6)
        self.go_button = button(bar, 'Go', self.run, BLUE)
        self.go_button.pack(side='right', padx=(4, 0))
        tk.Label(frame, textvariable=self.status, bg=PANEL, fg=MUTED, anchor='w',
                 justify='left', wraplength=190).pack(fill='x')
        self.open_button = button(frame, 'Open', self.open_selected)
        self.open_button.pack(side='bottom', fill='x', pady=(8, 0))
        self.rows = tk.Listbox(frame, bg=PANEL, fg=TEXT, width=1, height=1, relief='flat',
                               selectbackground=BLUE, selectforeground=BG, exportselection=False)
        horizontal = tk.Scrollbar(frame, orient='horizontal', command=self.rows.xview)
        vertical = tk.Scrollbar(frame, command=self.rows.yview)
        self.rows.configure(xscrollcommand=horizontal.set, yscrollcommand=vertical.set)
        horizontal.pack(side='bottom', fill='x')
        vertical.pack(side='right', fill='y', pady=(6, 0))
        self.rows.pack(expand=True, fill='both', pady=(6, 0))
        self.rows.bind('<Return>', self.open_selected)
        self.rows.bind('<Double-Button-1>', self.open_selected)
        self.entry.bind('<Return>', self._submit)
        self.entry.bind('<Down>', self._focus_rows)
        self.observer = self.query.trace_add('write', self._reset)
        frame.bind('<Destroy>', self._destroyed, add='+')

    def _destroyed(self, _event):
        if self.cancel:
            self.cancel.set()
        self.query.trace_remove('write', self.observer)
        self.editor = None

    def show(self, names):
        if not self.frame.winfo_manager() or self.names != names:
            self.names = names
            self.heading.configure(text='Relative path · ignore case' if names else 'Literal text · match case')
            self.query.set('')
            self.frame.pack(fill='both', expand=True)
        self.entry.focus_set()
        self.entry.selection_range(0, 'end')

    def hide(self):
        self.query.set('')
        self.frame.pack_forget()

    def _reset(self, *_):
        if self.cancel:
            self.cancel.set()
            self.cancel = None
            self.job._retire()
        self.hits = ()
        self.rows.delete(0, 'end')
        self.go_button.configure(text='Go')
        self.status.set('Enter to search saved files')
        self.controls()

    def controls(self):
        self.open_button.configure(state='normal' if self.hits and not self.editor.busy else 'disabled')

    def _focus_rows(self, _event):
        if self.hits:
            self.rows.focus_set()
        return 'break'

    def _submit(self, _event):
        if self.hits:
            return self.open_selected()
        if not self.job.busy:
            self.run()
        return 'break'

    def run(self):
        running = self.job.busy
        self._reset()
        if running:
            self.status.set('Search stopped.')
            return
        self.cancel = Event()
        self.project = self.editor.project
        self.status.set('Searching saved files…')
        self.go_button.configure(text='Stop')
        self.job.start('search', search, (self.project, self.query.get(), self.names, self.cancel),
                       self._receive, 'Search unavailable. Refresh Files.', ProjectError)

    def _receive(self, result, error):
        self.cancel = None
        self.go_button.configure(text='Go')
        if self.project is not self.editor.project:
            self._reset()
            return
        if error:
            self.status.set(error)
            return
        self.hits = result.hits
        for hit in self.hits:
            path = hit.path.as_posix()
            self.rows.insert('end', path if self.names else f'{hit.line}  {path}  {hit.preview}')
        message = 'No results'
        if self.hits:
            self.rows.selection_set(0)
            self.rows.activate(0)
            self.rows.xview_moveto(0)
            count = len(self.hits)
            message = '1 result' if count == 1 else f'{count} results'
        if result.limit:
            message += f' · Limit: {result.limit}'
        if result.skipped:
            message += ' · Some items skipped'
        self.status.set(message)
        self.controls()

    def current(self, hit):
        # Even an identical row from a later search is a different request.
        return self.project is self.editor.project and any(hit is item for item in self.hits)

    def open_selected(self, _event=None):
        selected = self.rows.curselection()
        if selected and self.project is self.editor.project:
            self.editor._open_hit(self.hits[selected[0]])
        return 'break'
