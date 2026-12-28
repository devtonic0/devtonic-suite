"""Native project workspace. No local server, WebView or shell subprocess."""
from pathlib import Path
from time import monotonic
import tkinter as tk
from tkinter import filedialog, messagebox
from tkinter.scrolledtext import ScrolledText

from .activity import ActivityWindow
from .editor import Editor
from .navigation import Chat, PanelFinder, build_workspace
from .progress_view import ProgressWindow
from .project import Project, ProjectError, check_private_text
from .review_view import ReviewWindow
from .runtime import agent_missing, id_text, route_defaults, valid_route
from .usage_view import UsageWindow
from .widgets import (BG, BLUE, BORDER, FIELD, GREEN, MUTED, PANEL, SELECTED, TEXT,
                      bind_traversal, button, workspace_style)
from .workspace import Workspace, open_session


class App:
    def __init__(self, root, factory=open_session, *, entry_point=None):
        self.root = root
        self.entry_point = entry_point
        self.workspace = Workspace(factory)
        self.chats = [Chat(self.workspace, 'Chat 1')]
        self.active_chat = 0
        self.next_chat = 2
        self.switching = False
        self.activity = None
        self.palette = None
        self.agent_missing = factory is open_session and agent_missing()
        self.project = None
        self.files = None
        self.editor = None
        self.backlog = None
        self.usage = None
        self.review = None
        self.saved_reviews = self.chats[0].reviews
        self.closing = False
        self.confirming_close = False
        root.title('Devtonic Suite')
        root.geometry('1240x760')
        root.minsize(800, 600)
        root.configure(bg=BG)
        self.family = workspace_style(root)
        root.protocol('WM_DELETE_WINDOW', self.close)
        provider, model = route_defaults()
        self.model = tk.StringVar(root, model)
        self.provider = tk.StringVar(root, provider)
        self.folder = tk.StringVar(root, 'Choose a trusted project')
        self.status = tk.StringVar(root, 'Ready')
        self.current = tk.StringVar(root)
        self.elapsed = tk.StringVar(root)

        self.modifier = '⌘' if root.tk.call('tk', 'windowingsystem') == 'aqua' else 'Ctrl'
        body = self.chat_pane = build_workspace(self)
        header = tk.Frame(body, bg=BG)
        header.pack(fill='x', pady=(0, 8))
        header.columnconfigure(0, weight=1)
        tk.Label(header, textvariable=self.status, font=(self.family, 10, 'bold'),
                 fg=GREEN, bg=BG, wraplength=270, justify='left').grid(row=0, column=0, sticky='w')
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
        bottom = tk.Frame(body, bg=PANEL, padx=10, pady=8, highlightthickness=1, highlightbackground=BORDER)
        bottom.pack(side='bottom', fill='x', pady=(12, 0))
        self.input = tk.Text(bottom, bg=PANEL, fg=TEXT, insertbackground=TEXT, wrap='word',
                             relief='flat', padx=2, pady=4, height=4, width=20, undo=True,
                             font=(self.family, 11), highlightthickness=0)
        self.input.pack(fill='x', pady=(0, 9))
        self.input.bind('<FocusIn>', lambda _: bottom.configure(highlightbackground=BLUE))
        self.input.bind('<FocusOut>', lambda _: bottom.configure(highlightbackground=BORDER))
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
        self.submit = button(bottom, 'Send', self.send, BLUE)
        self.submit.pack(side='right')
        self.stop_button = button(bottom, 'Stop (Esc)', self.stop)
        self.stop_button.pack(side='right', padx=8)
        self.interrupt_button = button(bottom, 'Interrupt & send', self.interrupt)
        shortcut = '⌘' if mac else 'Ctrl'
        self.hints = self.label(bottom, f'Shift+Enter: new line\n{shortcut}+Enter: interrupt', 9)
        self.hints.pack(side='left')
        self.transcript = ScrolledText(body, wrap='word', bg=BG, fg=TEXT, state='disabled',
                                       relief='flat', width=30, height=12, font=(self.family, 11),
                                       spacing2=4, spacing3=3, padx=8, highlightthickness=0)
        self.transcript.pack(expand=True, fill='both')
        for name, color in (('You', MUTED), ('Agent', BLUE), ('Suite', MUTED)):
            self.transcript.tag_configure(name, foreground=color, font=(self.family, 10, 'bold'),
                                          justify='right' if name == 'You' else 'left', spacing1=8)
        self.transcript.tag_configure('prompt', justify='right', background=SELECTED, spacing1=5, spacing3=6)
        self.transcript.tag_configure('hint', foreground=MUTED, font=(self.family, 10))
        self.shortcuts(root, self.input, self.transcript, *self.controls[1:3])
        self.panes.bind('<Configure>', self.resize)
        self.reset()

    def label(self, parent, text, size=9, color=MUTED):
        return tk.Label(parent, text=text, fg=color, bg=parent['bg'], font=(self.family, size),
                        justify='left', wraplength=210)

    def setup(self, _event=None):
        messagebox.showinfo('Agent setup', (
            '1. Native installers include Devtonic Agent. Running from source? '
            'Follow Setup in the Suite README.\n\n'
            '2. Open the standard Suite window and choose Settings → Set up chat. '
            'Sign-ins and defaults belong to your Devtonic profile under ~/.devtonic. '
            'Never paste a key into Chat.\n\n'
            '3. In a new chat, choose Use profile model or enter both IDs manually. '
            'Check the destination before sending. F7 shows Agent activity.\n\n'
            'Agent instructions: https://github.com/devtonic0/devtonic-agent'
        ), parent=self.root)
        return 'break'

    def shortcuts(self, *widgets):
        for widget in widgets:
            for key in ('Control', 'Command') if self.modifier == '⌘' else ('Control',):
                widget.bind(f'<{key}-k>', self.show_palette)
                widget.bind(f'<{key}-b>', self.toggle_rail)
                widget.bind(f'<{key}-t>', self.new_chat)
                widget.bind(f'<{key}-p>', lambda _: self.show_search(names=True))
                widget.bind(f'<{key}-Shift-F>', self.show_search)

    def commands(self):
        if self.closing or self.confirming_close:
            return []
        items = [('Chat', '', self.focus_chat), ('Agent activity', 'F7', self.show_activity),
                 ('Usage', 'F4', self.show_usage), ('Agent setup', 'F1', self.setup),
                 ('Toggle sidebar', self.modifier + '+B', self.toggle_rail)]
        if self.can_switch():
            items.append(('Open project folder', '', self.pick))
            if self.project and len(self.chats) < 8:
                items.append(('New chat', self.modifier + '+T', self.new_chat))
        if self.files and not self.applying:
            items.extend([('Code editor', 'F2', self.show_files),
                          ('Quick Open', self.modifier + '+P', lambda: self.show_search(names=True)),
                          ('Project search', self.modifier + '+Shift+F', self.show_search),
                          ('Project progress', 'F5', self.show_backlog),
                          ('Review files', 'F6', self.show_review)])
            if self.editor:
                items.append(('Close editor', '', self.close_editor))
            else:
                items.append(('Open code in a window', 'Shift+F2', lambda: self.show_files(separate=True)))
        return items

    def show_palette(self, _event=None):
        if self.palette:
            self.palette.close()
        elif not self.closing and not self.confirming_close:
            self.palette = PanelFinder(self)
        return 'break'

    def toggle_rail(self, _event=None):
        if self.rail.winfo_manager():
            self.rail.pack_forget()
        else:
            self.rail.pack(side='left', fill='y', before=self.main)
        return 'break'

    def can_switch(self):
        return not (self.closing or self.confirming_close or self.switching or self.workspace.busy
                    or self.workspace.pending or (self.review and (
                        self.review.job.busy or self.review.documents or self.review.changes)))

    def chat_controls(self):
        enabled = self.project and self.can_switch()
        self.chat_picker.configure(values=[c.name for c in self.chats], state='readonly' if enabled else 'disabled')
        self.chat_picker.current(self.active_chat)
        self.new_button.configure(state='normal' if enabled and len(self.chats) < 8 else 'disabled')
        self.close_chat_button.configure(state='normal' if enabled else 'disabled')
        self.submit.configure(state='disabled' if self.loading_profile else 'normal')
        self.profile_button.configure(state='normal' if not self.loading_profile and self.can_switch() and not self.review
                                      and not self.turn and not self.saved_reviews else 'disabled')
        if self.activity:
            self.activity.refresh()

    def new_chat(self, _event=None):
        if self.project and self.can_switch() and len(self.chats) < 8:
            self.chats.append(Chat(Workspace(self.workspace.factory), f'Chat {self.next_chat}',
                                   self.provider.get(), self.model.get()))
            self.next_chat += 1
            self.select_chat(len(self.chats) - 1)
        return 'break'

    def select_chat(self, index):
        if not self.can_switch() or not 0 <= index < len(self.chats) or index == self.active_chat:
            self.chat_picker.current(self.active_chat)
            return
        self.close_activity()
        self.close_review()
        old = self.chats[self.active_chat]
        old.provider, old.model = self.provider.get(), self.model.get()
        old.draft, old.turn = self.input.get('1.0', 'end-1c'), self.turn
        old.status, old.current, old.elapsed = self.status.get(), self.current.get(), self.elapsed.get()
        self.active_chat = index
        chat = self.chats[index]
        self.workspace, self.turn, self.saved_reviews = chat.workspace, chat.turn, chat.reviews
        self.switching = True
        try:
            self.provider.set(chat.provider)
            self.model.set(chat.model)
        finally:
            self.switching = False
        if not chat.messages:
            self.reset()
        else:
            self.status.set(chat.status)
            self.current.set(chat.current)
            self.elapsed.set(chat.elapsed)
            self.input.delete('1.0', 'end')
            self.input.insert('1.0', chat.draft)
            self.input.edit_reset()
            self.transcript.configure(state='normal')
            self.transcript.delete('1.0', 'end')
            for speaker, text in chat.messages:
                self.render_message(speaker, text)
            self.refresh_queue()
        if not self.visible(self.chat_pane):
            self.focus_chat()
        self.input.focus_set()

    def close_chat(self):
        if not self.can_switch():
            return
        if self.turn or self.input.get('1.0', 'end-1c') or self.saved_reviews:
            self.confirming_close = True
            try:
                if not messagebox.askyesno('Close chat', 'Discard this chat and its draft?',
                                           default='no', parent=self.root):
                    return
            finally:
                self.confirming_close = False
        if len(self.chats) == 1:
            self.reset()
        else:
            index = self.active_chat
            self.select_chat(index - 1 if index else 1)
            self.chats.pop(index).workspace.reset()
            if self.active_chat > index:
                self.active_chat -= 1
            self.chat_controls()

    def show_activity(self, _event=None):
        if not self.closing and not self.confirming_close:
            if not self.activity:
                self.activity = ActivityWindow(self)
                self.shortcuts(self.activity.window)
            else:
                self.activity.window.deiconify()
                self.activity.window.lift()
                self.activity.refresh()
        return 'break'

    @property
    def loading_profile(self):
        return self.activity is not None and self.activity.job.busy == 'profile'

    def load_profile(self):
        self.show_activity()
        if self.activity:
            self.activity.load_route()

    def close_activity(self):
        if self.activity:
            self.activity.window.destroy()
            self.activity = None
            if not self.closing:
                self.refresh_queue()

    def validate_id(self, value):
        if id_text(value):
            return True
        self.status.set('Use IDs only, not keys or URLs. See Agent setup (F1).')
        return False

    def route_changed(self, *_):
        if self.switching or self.workspace.busy or self.workspace.pending:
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
        self.chat_controls()

    def pick(self):
        if not self.can_switch():
            return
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
        # Discard prompts run a nested Tk loop. Don't admit a turn during a project switch.
        self.confirming_close = True
        try:
            if not self.close_project_windows():
                return
        finally:
            self.confirming_close = False
            self.chat_controls()
        self.close_activity()
        for chat in self.chats:
            if chat.workspace is not self.workspace:
                chat.workspace.reset()
        self.chats = [Chat(self.workspace, 'Chat 1')]
        self.active_chat, self.next_chat = 0, 2
        self.saved_reviews = self.chats[0].reviews
        self.files = files
        self.project = files.root
        self.files_button.configure(state='normal')
        self.search_button.configure(state='normal')
        self.code_button.configure(state='normal')
        self.progress_button.configure(state='normal')
        self.review_button.configure(state='normal')
        self.folder.set(str(self.project))
        self.folder_view.xview_moveto(1)
        self.reset()

    def visible(self, widget):
        return str(widget) in map(str, self.panes.panes())

    def mark_pane(self, code):
        for control, selected in ((self.files_button, code), (self.chat_button, not code)):
            control.configure(bg=SELECTED if selected else PANEL, fg=BLUE if selected else TEXT)
        self.code_button.configure(text='Hide code' if code else 'Code')

    def focus_chat(self):
        if not self.visible(self.chat_pane):
            self.panes.add(self.chat_pane, minsize=360, stretch='always')
        if self.editor and self.editor.docked and self.visible(self.editor.window):
            self.panes.forget(self.editor.window)
        self.mark_pane(False)
        self.input.focus_set()

    def toggle_code(self):
        if self.editor and self.editor.docked and self.visible(self.editor.window):
            self.focus_chat()
        else:
            self.show_files()

    def resize(self, _event=None):
        if not self.editor or not self.editor.docked or not self.visible(self.editor.window):
            return
        width = self.panes.winfo_width()
        if 1 < width < 880:
            if self.visible(self.chat_pane):
                self.panes.forget(self.chat_pane)
                self.editor.focus_content()
        elif not self.visible(self.chat_pane):
            self.panes.add(self.chat_pane, before=self.editor.window, minsize=360, stretch='always')

    def show_files(self, _event=None, *, separate=False):
        if self.files is None or self.closing or self.confirming_close or self.applying:
            return 'break'
        if self.editor is None:
            self.editor = Editor(self.root if separate else self.panes, self.files, docked=not separate)
            self.shortcuts(self.editor.window, self.editor.text, self.editor.find_entry, self.editor.search.entry)
            if separate:
                self.editor.window.protocol('WM_DELETE_WINDOW', self.close_editor)
                self.editor.window.bind('<Escape>', self.stop)
                self.editor.window.bind('<F1>', self.setup)
                self.editor.window.bind('<F6>', self.show_review)
        if self.editor.docked:
            if not self.visible(self.editor.window):
                self.panes.add(self.editor.window, minsize=480, width=570, stretch='always')
            self.resize()
            self.mark_pane(True)
        else:
            self.editor.window.deiconify()
            self.editor.window.lift()
        self.editor.focus_content()
        return 'break'

    def show_search(self, _event=None, *, names=False):
        self.show_files()
        if self.editor and not self.applying and not self.closing and not self.confirming_close:
            self.editor.focus_search(names=names)
        return 'break'

    def close_editor(self):
        if self.editor is not None:
            if not self.editor.close():
                return False
            self.editor = None
            self.focus_chat()
        return True

    @property
    def applying(self):
        return self.review is not None and self.review.job.busy == 'apply'

    def show_review(self, _event=None):
        if self.files is not None and not self.closing and not self.confirming_close:
            if self.review is None:
                self.review = ReviewWindow(self)
                self.chat_controls()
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
            self.chat_controls()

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
        if (self.input.get('1.0', 'end-1c') or
                any(chat.draft for i, chat in enumerate(self.chats) if i != self.active_chat)):
            if not messagebox.askyesno('Unsent drafts', 'Discard unsent drafts in this project?',
                                        default='no', parent=self.root):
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
        if self.applying or self.workspace.busy:
            return
        self.close_review()
        self.saved_reviews.clear()
        self.chats[self.active_chat].messages.clear()
        self.chats[self.active_chat].review_answer = None
        self.turn = 0
        self.workspace.reset()
        self.transcript.configure(state='normal')
        self.transcript.delete('1.0', 'end')
        self.input.delete('1.0', 'end')
        self.input.edit_reset()
        self.append('Suite', ('Open a trusted folder. ' if not self.project else '') +
                    'Check your provider and model in Agent setup (F1). '
                    'Your provider may receive your messages and project context.')
        self.route_changed()
        self.refresh_queue()
        if not self.visible(self.chat_pane):
            self.focus_chat()
        if not self.project:
            self.controls[0].focus_set()
        elif not self.provider.get() or not self.model.get():
            self.controls[1 if not self.provider.get() else 2].focus_set()
        else:
            self.input.focus_set()

    def append(self, speaker, text):
        self.chats[self.active_chat].messages.append((speaker, text))
        self.render_message(speaker, text)

    def render_message(self, speaker, text):
        self.transcript.configure(state='normal')
        self.transcript.insert('end', speaker + '\n', speaker)
        tag = {'You': 'prompt', 'Suite': 'hint'}.get(speaker, '')
        self.transcript.insert('end', text + '\n', tag)
        self.transcript.insert('end', '\n', ())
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
        self.chat_controls()
        self.submit.configure(text='Loading model…' if self.loading_profile else 'Queue' if ws.busy or pending else 'Send')
        self.stop_button.configure(state='normal' if ws.can_stop else 'disabled')
        if ws.busy and not ws.stopping:
            self.hints.pack_forget()
            self.interrupt_button.pack(side='right')
        else:
            self.interrupt_button.pack_forget()
            self.hints.pack(side='left')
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
        if (self.closing or self.confirming_close or self.loading_profile
                or not self.visible(self.chat_pane) or self.review_pending()):
            return 'break'
        prompt = self.input.get('1.0', 'end').strip()
        try:
            check_private_text(prompt)
        except ProjectError:
            self.status.set('Message not sent. Remove credentials before sending.')
            return 'break'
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
        if self.activity:
            self.activity.refresh()

    def retry(self):
        if (self.closing or self.confirming_close or self.loading_profile
                or not self.visible(self.chat_pane) or self.review_pending()):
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
        if not automatic and self.visible(self.chat_pane):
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
        self.close_activity()
        for chat in self.chats:
            if chat.workspace is not self.workspace:
                chat.workspace.reset()
        if self.workspace.busy:
            self.stop()
        else:
            self.workspace.reset()
            self.root.destroy()


def main():
    from .home import initialize
    initialize()
    root = tk.Tk()
    App(root)
    root.mainloop()
