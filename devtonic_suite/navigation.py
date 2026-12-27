"""Native panel finder and in-memory, project-scoped chat state."""
from dataclasses import dataclass, field
import tkinter as tk
from tkinter import ttk

from .widgets import BG, BLUE, BORDER, FIELD, GREEN, MUTED, PANEL, SELECTED, TEXT, button
from .workspace import Workspace


@dataclass
class Chat:
    workspace: Workspace
    name: str
    provider: str = ''
    model: str = ''
    draft: str = ''
    turn: int = 0
    status: str = ''
    current: str = ''
    elapsed: str = ''
    messages: list = field(default_factory=list)
    reviews: list = field(default_factory=list)
    review_answer: tuple[int, str] | None = None


def build_workspace(app):
    root = app.root
    rail = app.rail = tk.Frame(root, bg=PANEL, padx=12, pady=12, width=212)
    rail.pack(side='left', fill='y')
    rail.pack_propagate(False)
    identity = tk.Frame(rail, bg=PANEL)
    identity.pack(fill='x', pady=(2, 13))
    logo = tk.Canvas(identity, width=26, height=26, bg=BG, bd=0, highlightthickness=0)
    logo.create_line(6, 6, 13, 13, 6, 20, fill=GREEN, width=3)
    logo.create_line(14, 19, 22, 19, fill=BLUE, width=3)
    logo.pack(side='left')
    tk.Label(identity, text='Devtonic Suite', font=(app.family, 13, 'bold'),
             bg=PANEL, fg=TEXT).pack(side='left', padx=7)
    app.label(rail, 'PROJECT', 9).pack(anchor='w')
    app.folder_view = tk.Entry(rail, textvariable=app.folder, state='readonly',
                               readonlybackground=PANEL, fg=TEXT, relief='flat', highlightthickness=0)
    app.folder_view.pack(fill='x', pady=(4, 6))
    picker = button(rail, 'Open folder', app.pick)
    picker.pack(fill='x')
    app.controls = [picker]
    button(rail, f'All panels   {app.modifier}+K', app.show_palette).pack(fill='x', pady=(4, 0))
    app.label(rail, 'WORKSPACE', 9).pack(anchor='w', pady=(12, 4))

    def link(title, command, project=False):
        control = button(rail, title, command)
        control.configure(anchor='w', bg=PANEL, padx=9, pady=3, activeforeground=BLUE, activebackground=SELECTED,
                          state='disabled' if project else 'normal', disabledforeground=MUTED)
        control.pack(fill='x', pady=1)
        return control

    app.chat_button = link('Chat', app.focus_chat)
    app.chat_button.configure(bg=SELECTED, fg=BLUE)
    app.files_button = link('Code     F2', app.show_files, project=True)
    app.search_button = link('Search project', app.show_search, project=True)
    app.activity_button = link('Agent activity     F7', app.show_activity)
    app.progress_button = link('Progress     F5', app.show_backlog, project=True)
    app.usage_button = link('Usage     F4', app.show_usage)
    root.bind('<F2>', app.show_files)
    root.bind('<Shift-F2>', lambda _: app.show_files(separate=True))
    root.bind('<F7>', app.show_activity)
    root.bind('<F5>', app.show_backlog)
    root.bind('<F4>', app.show_usage)
    tk.Frame(rail, bg=BORDER, height=1).pack(fill='x', pady=(8, 0))
    validate = (root.register(app.validate_id), '%P')
    for name, variable in [('Provider', app.provider), ('Model', app.model)]:
        app.label(rail, name.upper(), 9).pack(anchor='w', pady=(8, 3))
        field = tk.Entry(rail, textvariable=variable, bg=FIELD, fg=TEXT, relief='flat',
                         insertbackground=TEXT, validate='key', validatecommand=validate)
        field.pack(fill='x', ipady=5)
        app.controls.append(field)
        observer = variable.trace_add('write', app.route_changed)
        # Variable traces belong to the interpreter, not the window.
        field.bind('<Destroy>', lambda _, var=variable, name=observer: var.trace_remove('write', name))
    app.profile_button = button(rail, 'Use profile model', app.load_profile)
    app.profile_button.pack(fill='x', pady=(8, 4))
    app.label(rail, 'IDs only. Never paste keys.', 9).pack(anchor='w', pady=(0, 5))
    app.setup_button = button(rail, 'Agent setup     F1', app.setup)
    app.setup_button.pack(fill='x')
    # The Aqua and Windows control heights differ. Compact spacing before
    # allowing buttons to be clipped by a small desktop or high display scale.
    def fit_sidebar(event):
        compact = event.height < 690
        for control in (picker, app.profile_button, app.setup_button):
            control.configure(pady=2 if compact else 6)
        for control in (app.chat_button, app.files_button, app.search_button,
                        app.activity_button, app.progress_button, app.usage_button):
            control.configure(pady=1 if compact else 4)

    rail.bind('<Configure>', fit_sidebar)
    root.bind('<F1>', app.setup)

    main = app.main = tk.Frame(root, bg=BG)
    main.pack(fill='both', expand=True)
    toolbar = tk.Frame(main, bg=PANEL, padx=12, pady=8)
    toolbar.pack(fill='x')
    tk.Frame(main, bg=BORDER, height=1).pack(fill='x')
    button(toolbar, 'Sidebar', app.toggle_rail).pack(side='left')
    app.chat_picker = ttk.Combobox(toolbar, state='readonly', width=12, exportselection=False,
                                   style='Suite.TCombobox')
    app.chat_picker.pack(side='left', padx=(8, 4))
    app.chat_picker.bind('<<ComboboxSelected>>', lambda _: app.select_chat(app.chat_picker.current()))
    app.new_button = button(toolbar, '+ New chat', app.new_chat)
    app.new_button.pack(side='left', padx=4)
    app.close_chat_button = button(toolbar, 'Close chat', app.close_chat)
    app.close_chat_button.pack(side='left')
    app.code_button = button(toolbar, 'Code', app.toggle_code)
    app.code_button.pack(side='right')
    app.code_button.configure(state='disabled')
    panes = app.panes = tk.PanedWindow(main, orient='horizontal', bg=BORDER, sashwidth=4,
                                      bd=0, relief='flat', opaqueresize=True)
    panes.pack(fill='both', expand=True)
    body = tk.Frame(panes, bg=BG, padx=14, pady=12)
    panes.add(body, minsize=360, stretch='always')
    return body


class PanelFinder:
    """A non-modal keyboard picker. Only commands offered by this window can run."""

    def __init__(self, app):
        self.app = app
        window = self.window = tk.Toplevel(app.root, bg=BG, padx=16, pady=14)
        window.title('All panels — Devtonic Suite')
        window.geometry('510x380')
        window.minsize(380, 260)
        window.protocol('WM_DELETE_WINDOW', self.close)
        self.query = tk.StringVar(window)
        self.hint = tk.StringVar(window)
        self.matches = []
        heading = tk.Frame(window, bg=BG)
        heading.pack(fill='x', pady=(0, 10))
        tk.Label(heading, text='Find a panel or action', bg=BG, fg=TEXT,
                 font=(app.family, 13, 'bold')).pack(side='left')
        button(heading, 'Close', self.close).pack(side='right')
        self.entry = tk.Entry(window, textvariable=self.query, relief='flat', bg=FIELD, fg=TEXT,
                              insertbackground=TEXT, font=(app.family, 12))
        self.entry.pack(fill='x', ipady=8)
        tk.Label(window, textvariable=self.hint, bg=BG, fg=MUTED, anchor='w').pack(side='bottom', fill='x')
        self.rows = tk.Listbox(window, relief='flat', bg=PANEL, fg=TEXT, activestyle='none',
                               selectbackground=SELECTED, selectforeground=BLUE, exportselection=False,
                               highlightcolor=BLUE, font='TkFixedFont')
        self.rows.pack(fill='both', expand=True, pady=10)
        self.rows.bind('<Double-Button-1>', self.choose)
        for widget in (self.entry, self.rows):
            widget.bind('<Down>', lambda _: self.move(1))
            widget.bind('<Up>', lambda _: self.move(-1))
            widget.bind('<Return>', self.choose)
        window.bind('<Escape>', self.close)
        window.bind('<Control-k>', self.close)
        if window.tk.call('tk', 'windowingsystem') == 'aqua':
            window.bind('<Command-k>', self.close)
        self.observer = self.query.trace_add('write', self.filter)
        window.bind('<Destroy>', self._retire)
        self.filter()
        self.entry.focus_set()

    def _retire(self, event):
        if event.widget is self.window:
            self.query.trace_remove('write', self.observer)
            self.app.palette = None

    def filter(self, *_):
        words = self.query.get().casefold().split()
        self.matches = [(label, key, action) for label, key, action in self.app.commands()
                        if all(word in label.casefold() for word in words)]
        self.rows.delete(0, 'end')
        for label, key, _ in self.matches:
            self.rows.insert('end', f'  {label:<29} {key}')
        self.hint.set('Up/Down  Navigate     Enter  Open     Esc  Cancel' if self.matches else 'No matching actions')
        self.move(0)

    def move(self, delta):
        if self.matches:
            selected = self.rows.curselection()
            index = ((selected[0] if selected else 0) + delta) % len(self.matches)
            self.rows.selection_clear(0, 'end')
            self.rows.selection_set(index)
            self.rows.activate(index)
            self.rows.see(index)
        return 'break'

    def choose(self, _event=None):
        selected = self.rows.curselection()
        if selected:
            label, _, action = self.matches[selected[0]]
            # A background turn may have changed what can safely run.
            if any(name == label for name, _, _ in self.app.commands()):
                self.close()
                action()
            else:
                self.filter()
        return 'break'

    def close(self, _event=None):
        self.window.destroy()
        return 'break'
