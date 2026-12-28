"""One non-modal, local-only editor per selected project."""
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Thread
import tkinter as tk
from tkinter import messagebox

from .project import MAX_ENTRIES, ProjectError
from .search import Hit, read_hit
from .search_view import SearchPane
from .widgets import BG, BLUE, FIELD, GREEN, MUTED, PANEL, TEXT, bind_traversal, button


def _work(results, action, args):
    # Never pass a widget or a Tk callback to the file thread.
    try:
        results.put((action(*args), None))
    except ProjectError as exc:
        results.put((None, str(exc)))
    except Exception:
        results.put((None, 'File operation failed. Check the file and its permissions.'))


class Editor:
    def __init__(self, parent, project, *, docked=False):
        self.project = project
        self.docked = docked
        self.directory = Path()
        self.entries = []
        self.document = None
        self.busy = None
        self.confirming = False
        self.poll = None
        self.results = SimpleQueue()
        window = self.window = tk.Frame(parent, bg=BG) if docked else tk.Toplevel(parent, bg=BG)
        if not docked:
            window.geometry('940x600')
            window.minsize(690, 400)
        window.bind('<Destroy>', self._retire)
        self.status = tk.StringVar(window)
        self.location = tk.StringVar(window)
        self.filename = tk.StringVar(window)
        tk.Label(window, textvariable=self.status, anchor='w', bg=BG, fg=MUTED, padx=14,
                 pady=10, justify='left', wraplength=640).pack(side='bottom', fill='x')

        sidebar = tk.Frame(window, bg=PANEL, padx=8, pady=10, width=224)
        sidebar.pack(side='left', fill='y')
        sidebar.pack_propagate(False)
        modes = tk.Frame(sidebar, bg=PANEL)
        modes.pack(fill='x', pady=(0, 10))
        self.files_button = button(modes, 'Files', self._show_files)
        self.search_button = button(modes, 'Search', self.focus_search)
        self.quick_button = button(modes, 'Quick Open', lambda: self.focus_search(names=True))
        for control in (self.files_button, self.search_button, self.quick_button):
            control.configure(padx=4)
            control.pack(side='left', expand=True, fill='x', padx=1)
        self.search = SearchPane(sidebar, self)
        rail = self.browser = tk.Frame(sidebar, bg=PANEL)
        rail.pack(fill='both', expand=True)
        tk.Label(rail, text='PROJECT FILES', fg=GREEN, bg=PANEL).pack(anchor='w')
        self.folder = tk.Entry(rail, textvariable=self.location, state='readonly',
                               readonlybackground=PANEL, fg=TEXT, relief='flat')
        self.folder.pack(fill='x', pady=(4, 12))
        nav = tk.Frame(rail, bg=PANEL)
        nav.pack(fill='x')
        self.up_button = button(nav, 'Up', lambda: self.browse(self.directory.parent))
        self.up_button.pack(side='left')
        self.refresh_button = button(nav, 'Refresh', lambda: self.browse(self.directory))
        self.refresh_button.pack(side='right')
        self.open_button = button(rail, 'Open', self.open_selected)
        self.open_button.pack(side='bottom', fill='x')
        self.items = tk.Listbox(rail, bg=PANEL, fg=TEXT, relief='flat', width=1,
                                selectbackground=BLUE, selectforeground=BG, exportselection=False)
        scroll = tk.Scrollbar(rail, command=self.items.yview)
        self.items.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y', pady=10)
        self.items.pack(expand=True, fill='both', pady=10)
        self.items.bind('<Return>', self.open_selected)
        self.items.bind('<Double-Button-1>', self.open_selected)

        body = tk.Frame(window, bg=BG, padx=14, pady=12)
        body.pack(expand=True, fill='both')
        header = tk.Frame(body, bg=BG)
        header.pack(fill='x')
        self.save_button = button(header, 'Save', self.save, GREEN)
        self.save_button.pack(side='right')
        self.reload_button = button(header, 'Reload', self.reload)
        self.reload_button.pack(side='right', padx=6)
        tk.Label(header, textvariable=self.filename, fg=TEXT, bg=BG, width=1,
                 anchor='w').pack(fill='x', expand=True, side='left')
        search = tk.Frame(body, bg=BG)
        search.pack(fill='x', pady=10)
        tk.Label(search, text='Find', bg=BG, fg=MUTED).pack(side='left')
        self.next_button = button(search, 'Next  F3', self.find)
        self.next_button.pack(side='right')
        self.find_entry = tk.Entry(search, bg=FIELD, fg=TEXT, insertbackground=TEXT,
                                   relief='flat', width=1, exportselection=False)
        self.find_entry.pack(side='left', fill='x', expand=True, ipady=6, padx=8)
        self.find_entry.bind('<Return>', self.find)
        self.text = tk.Text(body, width=1, height=1, wrap='none', undo=True, maxundo=200,
                            bg=PANEL, fg=TEXT, insertbackground=TEXT, font='TkFixedFont',
                            padx=10, pady=8, exportselection=False, relief='flat')
        horizontal = tk.Scrollbar(body, orient='horizontal', command=self.text.xview)
        vertical = tk.Scrollbar(body, command=self.text.yview)
        self.text.configure(xscrollcommand=horizontal.set, yscrollcommand=vertical.set)
        horizontal.pack(side='bottom', fill='x')
        vertical.pack(side='right', fill='y')
        self.text.pack(fill='both', expand=True)
        self.text.tag_configure('match', background=GREEN, foreground=BG)
        self.text.bind('<<Modified>>', self._title)
        bind_traversal(self.text)
        if docked:
            # Give the frame Toplevel-like shortcuts within this editor only.
            children = window.winfo_children()
            while children:
                child = children.pop()
                children.extend(child.winfo_children())
                widget, *tags = child.bindtags()
                child.bindtags((widget, str(window), *tags))
        for widget in (window, self.text, self.find_entry):
            widget.bind('<F3>', self.find)
        mac = window.tk.call('tk', 'windowingsystem') == 'aqua'
        for modifier in ('Control', 'Command') if mac else ('Control',):
            for widget in (window, self.text, self.find_entry, self.search.entry):
                widget.bind(f'<{modifier}-s>', self.save)
                widget.bind(f'<{modifier}-f>', self.focus_find)
                widget.bind(f'<{modifier}-Shift-F>', self.focus_search)
                widget.bind(f'<{modifier}-p>', lambda event: self.focus_search(event, names=True))
        self._title()
        self.browse(self.directory)

    @property
    def dirty(self):
        return self.document is not None and self.text.edit_modified()

    def focus_content(self):
        if self.search.frame.winfo_manager():
            self.search.entry.focus_set()
        elif self.document and not self.busy:
            self.text.focus_set()
        else:
            self.items.focus_set()

    def _title(self, _event=None):
        name = str(self.document.path) if self.document else 'Choose a text file'
        if self.dirty:
            name = '* ' + name
        self.filename.set(name)
        if not self.docked:
            self.window.title(f'{name} — {self.project.root.name} — Devtonic Suite')

    def _controls(self):
        ready = self.document and not self.busy
        for control in (self.save_button, self.reload_button, self.next_button, self.text):
            control.configure(state='normal' if ready else 'disabled')
        self.up_button.configure(state='normal' if self.directory.name and not self.busy else 'disabled')
        self.open_button.configure(state='normal' if self.entries and not self.busy else 'disabled')
        self.refresh_button.configure(state='disabled' if self.busy else 'normal')
        self.search.controls()

    def _editor_focus(self):
        try:
            focus = self.window.focus_get()
        except KeyError:
            # Older Tkinter cannot resolve Tcl-owned controls such as a combobox popdown.
            return None
        return focus if focus is not None and str(self.window) in focus.bindtags() else None

    def _run(self, operation, action, *args):
        if self.busy or self.confirming:
            return
        self.busy = operation
        self._controls()
        self.status.set({'list': 'Reading folder…', 'read': 'Opening…', 'save': 'Saving…'}[operation])
        Thread(target=_work, args=(self.results, action, args), name='suite-files', daemon=True).start()
        self.poll = self.window.after(25, self._receive, args[0], self._editor_focus())

    def _receive(self, target, focus):
        try:
            result, error = self.results.get_nowait()
        except Empty:
            self.poll = self.window.after(25, self._receive, target, focus)
            return
        operation, self.busy, self.poll = self.busy, None, None
        # A late callback may update the buffer, but not take focus back from chat or another control.
        retained = self.window.winfo_viewable() and focus is not None and self._editor_focus() is focus
        if isinstance(target, Hit) and not self.search.current(target):
            self.status.set('Search changed. File not opened.')
        elif error:
            self.status.set(error)
        elif operation == 'list':
            self.directory = target
            self.location.set(str(Path(self.project.root.name) / target))
            self.folder.xview_moveto(1)
            self.entries, limited = result
            self.items.delete(0, 'end')
            for name, directory in self.entries:
                self.items.insert('end', name + '/' if directory else name)
            if self.entries:
                self.items.selection_set(0)
                self.items.activate(0)
            if retained and self.browser.winfo_viewable():
                self.items.focus_set()
            self.status.set(f'Large folder: checked only the first {MAX_ENTRIES} entries.' if limited
                            else 'Local files only · Private items and links are hidden · 256 KiB limit')
        else:
            unchanged = operation == 'save' and result == self.document
            self.document = result
            self.text.configure(state='normal')
            if operation == 'read':
                self._replace_buffer(result)
                if isinstance(target, Hit) and target.line is not None:
                    self._jump(target)
            self.text.edit_separator()
            self.text.edit_modified(False)
            self._title()
            if retained and operation == 'read':
                self.text.focus_set()
            ending = {'\r\n': 'CRLF', '\n': 'LF', '\r': 'CR'}[result.newline]
            encoding = 'UTF-8 with BOM' if result.encoding == 'utf-8-sig' else 'UTF-8'
            status = 'Opened' if operation == 'read' else 'No changes' if unchanged else 'Saved'
            self.status.set(f'{status} · {encoding} · {ending}')
        self._controls()

    def _replace_buffer(self, document):
        self.text.delete('1.0', 'end')
        self.text.insert('1.0', document.text)
        self.text.mark_set('insert', '1.0')
        self.text.see('1.0')
        self.text.edit_reset()
        self.text.edit_modified(False)

    def lock_for_review(self):
        if self.dirty or self.busy or self.confirming:
            return False
        self.busy = 'review'
        self._controls()
        return True

    def finish_review(self, before, saved):
        self.busy = None
        self._controls()
        if saved and self.document == before and not self.dirty:
            self.document = saved
            self._replace_buffer(saved)
            self._title()
            self.status.set('Updated from the verified review save.')

    def browse(self, directory):
        self._run('list', self.project.listing, directory)

    def focus_search(self, _event=None, *, names=False):
        self.browser.pack_forget()
        self.search.show(names)
        return 'break'

    def _show_files(self):
        self.search.hide()
        self.browser.pack(fill='both', expand=True)
        self.items.focus_set()

    def _open_hit(self, hit):
        if not self.busy and self._discard_ok() and self.search.current(hit):
            self._run('read', read_hit, hit, self.project)

    def _jump(self, hit):
        start = f'{hit.line}.0'
        match = self.text.search(hit.needle, start, stopindex=f'{hit.line}.end', exact=True)
        if match:
            self.text.tag_add('match', match, f'{match}+{len(hit.needle)}c')
        self.text.mark_set('insert', match or start)
        self.text.see('insert')

    def open_selected(self, _event=None):
        selected = self.items.curselection()
        if selected and not self.busy:
            name, directory = self.entries[selected[0]]
            path = self.directory / name
            if directory:
                self.browse(path)
            elif self._discard_ok():
                self._run('read', self.project.read, path)
        return 'break'

    def reload(self):
        if self.document and not self.busy and self._discard_ok():
            self._run('read', self.project.read, self.document.path)

    def save(self, _event=None):
        if self.document and not self.busy:
            self._run('save', self.project.save, self.document, self.text.get('1.0', 'end-1c'))
        return 'break'

    def focus_find(self, _event=None):
        self.find_entry.focus_set()
        self.find_entry.selection_range(0, 'end')
        return 'break'

    def find(self, _event=None):
        if not self.document or self.busy:
            return 'break'
        self.text.tag_remove('match', '1.0', 'end')
        needle = self.find_entry.get()
        if not needle:
            return self.focus_find()
        length = tk.IntVar(self.window)
        for start in ('insert', '1.0'):
            hit = self.text.search(needle, start, stopindex='end-1c', exact=True, count=length)
            if hit:
                end = f'{hit}+{length.get()}c'
                self.text.tag_add('match', hit, end)
                self.text.mark_set('insert', end)
                self.text.see(hit)
                self.status.set('Match' if start == 'insert' else 'Match · Wrapped to start')
                break
        else:
            self.status.set('No match in this file.')
        return 'break'

    def _discard_ok(self):
        if self.confirming:
            return False
        if not self.dirty:
            return True
        self.confirming = True
        try:
            return messagebox.askyesno('Unsaved edits', 'Discard unsaved edits? Choose No to keep editing or save first.',
                                       default='no', parent=self.window.winfo_toplevel())
        finally:
            self.confirming = False

    def close(self):
        if self.busy in ('save', 'review'):
            self.status.set('Saving… Wait for the result, then close again.')
            return False
        if not self._discard_ok():
            return False
        self.window.destroy()
        return True

    def _retire(self, event):
        if event.widget is self.window and self.poll is not None:
            self.window.after_cancel(self.poll)
            self.poll = None
