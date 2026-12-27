"""A project backlog window; no connection to prompt tasks or the session."""
import tkinter as tk
from tkinter import messagebox, ttk

from .progress import Item, MAX_ITEMS, ORDERS, load_progress, visible_indices
from .project import PROGRESS_FILE, ProjectError
from .widgets import BG, BLUE, FIELD, GREEN, MUTED, PANEL, TEXT, WindowJob, button, checkbutton


class ProgressWindow:
    def __init__(self, parent, project):
        self.project = project
        self.saved = None
        self.items = []
        self.visible = []
        self.confirming = False
        window = self.window = tk.Toplevel(parent, bg=BG, padx=16, pady=14)
        window.geometry('760x500')
        window.minsize(600, 370)
        self.job = WindowJob(window)
        self.status = tk.StringVar(window)
        self.count = tk.StringVar(window)
        self.hide = tk.BooleanVar(window)
        header = tk.Frame(window, bg=BG)
        header.pack(fill='x')
        self.save_button = button(header, 'Save', self.save, GREEN)
        self.save_button.pack(side='right')
        self.reload_button = button(header, 'Reload', self.reload)
        self.reload_button.pack(side='right', padx=6)
        tk.Label(header, text='PROJECT PROGRESS', fg=GREEN, bg=BG).pack(anchor='w')
        tk.Label(header, textvariable=self.count, fg=TEXT, bg=BG).pack(anchor='w')
        tk.Label(window, text=f'{PROGRESS_FILE} · Project backlog only · No autosave',
                 bg=BG, fg=MUTED).pack(anchor='w', pady=(6, 10))
        filters = tk.Frame(window, bg=BG)
        filters.pack(fill='x')
        self.order = ttk.Combobox(filters, values=ORDERS, state='readonly', width=19)
        self.order.current(0)
        self.order.pack(side='left')
        self.order.bind('<<ComboboxSelected>>', self._render)
        self.hide_button = checkbutton(filters, 'Hide completed', self.hide, self._render)
        self.hide_button.pack(side='left', padx=12)
        tk.Label(window, textvariable=self.status, fg=MUTED, bg=BG, anchor='w',
                 justify='left', wraplength=550).pack(side='bottom', fill='x', pady=(8, 0))
        edit = tk.Frame(window, bg=BG)
        edit.pack(side='bottom', fill='x')
        tk.Label(edit, text='Item title', bg=BG, fg=TEXT).pack(side='left')
        self.entry = tk.Entry(edit, bg=FIELD, fg=TEXT, insertbackground=TEXT, relief='flat',
                              exportselection=False, width=1)
        self.entry.pack(side='left', fill='x', expand=True, ipady=5, padx=8)
        self.entry.bind('<Return>', self.add)
        self.entry.bind('<KeyRelease>', self._title)
        self.add_button = button(edit, 'Add', self.add)
        self.add_button.pack(side='left')
        self.rename_button = button(edit, 'Rename selected', self.rename)
        self.rename_button.pack(side='left', padx=(6, 0))
        actions = tk.Frame(window, bg=BG)
        actions.pack(side='bottom', fill='x', pady=(0, 10))
        self.toggle_button = button(actions, 'Toggle done  Space', self.toggle)
        self.toggle_button.pack(side='left')
        self.remove_button = button(actions, 'Remove', self.remove)
        self.remove_button.pack(side='right')
        body = tk.Frame(window, bg=PANEL)
        body.pack(fill='both', expand=True, pady=10)
        self.rows = tk.Listbox(body, bg=PANEL, fg=TEXT, relief='flat', width=1, height=1,
                               selectbackground=BLUE, selectforeground=BG, exportselection=False)
        horizontal = tk.Scrollbar(body, orient='horizontal', command=self.rows.xview)
        vertical = tk.Scrollbar(body, command=self.rows.yview)
        self.rows.configure(xscrollcommand=horizontal.set, yscrollcommand=vertical.set)
        horizontal.pack(side='bottom', fill='x')
        vertical.pack(side='right', fill='y')
        self.rows.pack(expand=True, fill='both')
        for key in ('<space>', '<Return>', '<Double-Button-1>'):
            self.rows.bind(key, self.toggle)
        self.rows.bind('<Delete>', self.remove)
        window.bind('<Control-s>', self.save)
        if window.tk.call('tk', 'windowingsystem') == 'aqua':
            window.bind('<Command-s>', self.save)
        self.reload()

    @property
    def dirty(self):
        return self.saved is not None and (tuple(self.items) != self.saved.items or bool(self.entry.get()))

    def _title(self, _event=None):
        prefix = '* ' if self.dirty else ''
        self.window.title(f'{prefix}Progress — {self.project.root.name} — Devtonic Suite')

    def _controls(self):
        ready = self.saved is not None and not self.job.busy
        self.reload_button.configure(state='disabled' if self.job.busy else 'normal')
        for widget in (self.entry, self.add_button, self.save_button):
            widget.configure(state='normal' if ready else 'disabled')
        for widget in (self.toggle_button, self.rename_button, self.remove_button):
            widget.configure(state='normal' if ready and self.visible else 'disabled')
        self._title()

    def _selected(self):
        selected = self.rows.curselection()
        return self.visible[selected[0]] if selected else None

    def _render(self, _event=None, *, select=None):
        position = next(iter(self.rows.curselection()), 0)
        if select is None:
            select = self._selected()
        self.visible = visible_indices(self.items, self.order.get(), self.hide.get())
        self.rows.delete(0, 'end')
        if self.visible:
            labels = [('[x]  ' if self.items[i].done else '[ ]  ') + self.items[i].title for i in self.visible]
            self.rows.insert('end', *labels)
            row = self.visible.index(select) if select in self.visible else min(position, len(self.visible) - 1)
            self.rows.selection_set(row)
            self.rows.activate(row)
            self.rows.see(row)
        done = sum(item.done for item in self.items)
        self.count.set(f'{done} of {len(self.items)} completed · {len(self.visible)} shown')
        self._controls()

    def _changed(self, index):
        self._render(select=index)
        self.status.set('Unsaved changes · Choose Save to write to the project.' if self.dirty else 'No changes.')

    def add(self, _event=None):
        if self.saved and not self.job.busy and not self.confirming:
            if len(self.items) >= MAX_ITEMS:
                self.status.set('Progress supports up to 1,000 items.')
            else:
                self._apply_title(None)
        return 'break'

    def rename(self):
        index = self._selected()
        if index is not None and not self.job.busy and not self.confirming:
            self._apply_title(index)

    def _apply_title(self, index):
        try:
            item = Item(self.entry.get().strip(), self.items[index].done if index is not None else False)
        except ProjectError as exc:
            self.status.set(str(exc))
            return
        if index is None:
            index = len(self.items)
            self.items.append(item)
        else:
            self.items[index] = item
        self.entry.delete(0, 'end')
        self._changed(index)
        self.entry.focus_set()

    def toggle(self, _event=None):
        index = self._selected()
        if index is not None and not self.job.busy and not self.confirming:
            item = self.items[index]
            self.items[index] = Item(item.title, not item.done)
            self._changed(index)
        return 'break'

    def remove(self, _event=None):
        index = self._selected()
        if index is not None and not self.job.busy and self._confirm('Remove the selected project item?'):
            del self.items[index]
            self._changed(index)
        return 'break'

    def _confirm(self, question):
        if self.confirming:
            return False
        self.confirming = True
        try:
            return messagebox.askyesno('Project progress', question, default='no', parent=self.window)
        finally:
            self.confirming = False

    def can_close(self):
        if self.job.busy == 'save':
            self.status.set('Saving… Wait for the result, then close again.')
            return False
        return not self.confirming and (
            not self.dirty or self._confirm('Discard unsaved project progress and title?'))

    def reload(self):
        if not self.job.busy and self.can_close():
            self.status.set('Reading project progress…')
            self.job.start('load', load_progress, (self.project,), self._loaded,
                           'Could not load project progress.', ProjectError)
            self._controls()

    def save(self, _event=None):
        if self.saved and not self.job.busy and not self.confirming:
            if self.entry.get():
                self.status.set('Add, rename or clear the pending title before saving.')
                self.entry.focus_set()
            else:
                self.status.set('Saving…')
                self.job.start('save', self.saved.save, (self.project, tuple(self.items)), self._loaded,
                               'Could not save project progress.', ProjectError)
                self._controls()
        return 'break'

    def _loaded(self, saved, error):
        if error:
            self.status.set(error)
            self._controls()
            return
        self.saved = saved
        self.items = list(saved.items)
        self.entry.configure(state='normal')
        self.entry.delete(0, 'end')
        self._render()
        self.status.set('Up to date · Changes stay local.' if saved.document else 'Add an item to start.')
        (self.rows if self.visible else self.entry).focus_set()
