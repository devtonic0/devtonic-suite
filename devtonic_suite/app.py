"""Native project chat. No local server, WebView or shell subprocess."""
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox
from tkinter.scrolledtext import ScrolledText

from .workspace import Workspace, open_session

BG, PANEL, FIELD = '#10141d', '#19202e', '#242e3f'
TEXT, MUTED, GREEN, BLUE = '#edf2fa', '#acb9cd', '#b6e59e', '#8cbcff'


class App:
    def __init__(self, root, factory=open_session):
        self.root = root
        self.workspace = Workspace(factory)
        self.project = None
        self.closing = False
        self.confirming_close = False
        root.title('Devtonic Suite')
        root.geometry('1000x680')
        root.minsize(780, 520)
        root.configure(bg=BG)
        root.protocol('WM_DELETE_WINDOW', self.close)
        self.model = tk.StringVar(root)
        self.provider = tk.StringVar(root)
        self.folder = tk.StringVar(root, 'Choose a trusted project')
        self.status = tk.StringVar(root, 'Ready')

        rail = tk.Frame(root, bg=PANEL, padx=20, pady=20, width=258)
        rail.pack(side='left', fill='y')
        rail.pack_propagate(False)
        self.label(rail, 'Devtonic Suite', 18, TEXT).pack(anchor='w')
        self.label(rail, 'NATIVE PREVIEW', 9, GREEN).pack(anchor='w', pady=(2, 28))
        self.label(rail, 'PROJECT').pack(anchor='w')
        tk.Label(rail, textvariable=self.folder, bg=PANEL, fg=TEXT, wraplength=210,
                 justify='left').pack(anchor='w', pady=(4, 10))
        picker = self.button(rail, 'Open folder…', self.pick)
        picker.pack(fill='x')
        self.controls = [picker]
        for name, variable in [('Provider', self.provider), ('Model', self.model)]:
            self.label(rail, name.upper()).pack(anchor='w', pady=(20, 6))
            field = tk.Entry(rail, textvariable=variable, bg=FIELD, fg=TEXT, relief='flat', insertbackground=TEXT)
            field.pack(fill='x', ipady=6)
            self.controls.append(field)
        self.label(rail, 'Use your configured account. Never enter a key here or in chat.', 10).pack(anchor='w', pady=(14, 0))
        clear = self.button(rail, 'New conversation', self.reset)
        clear.pack(side='bottom', fill='x', pady=6)
        self.controls.append(clear)

        body = tk.Frame(root, bg=BG, padx=22, pady=22)
        body.pack(side='right', expand=True, fill='both')
        tk.Label(body, textvariable=self.status, font=('TkDefaultFont', 11, 'bold'),
                 fg=GREEN, bg=BG).pack(anchor='w', pady=(0, 12))
        bottom = tk.Frame(body, bg=BG)
        bottom.pack(side='bottom', fill='x')
        self.input = tk.Text(bottom, bg=FIELD, fg=TEXT, insertbackground=TEXT, wrap='word',
                             relief='flat', padx=12, pady=10, height=4, width=20, undo=True)
        self.input.pack(fill='x', pady=(12, 9))
        mac = root.tk.call('tk', 'windowingsystem') == 'aqua'
        self.input.bind('<Return>', self.send)
        self.input.bind('<Shift-Return>', lambda event: None)  # Tk inserts the newline
        self.input.bind('<Control-Return>', self.interrupt)
        if mac:
            self.input.bind('<Command-Return>', self.interrupt)
        self.queue_panel = tk.Frame(bottom, bg=PANEL, padx=8, pady=6)
        queue_header = tk.Frame(self.queue_panel, bg=PANEL)
        queue_header.pack(fill='x')
        self.queue_label = self.label(queue_header, '', 10)
        self.queue_label.pack(side='left')
        self.button(queue_header, 'Remove', self.remove).pack(side='right')
        self.resume_button = self.button(queue_header, 'Resume queue', self.resume, GREEN)
        self.queued = tk.Listbox(self.queue_panel, height=3, relief='flat', bg=PANEL, fg=TEXT,
                                 highlightthickness=0, exportselection=False,
                                 selectbackground=FIELD, selectforeground=TEXT)
        scrollbar = tk.Scrollbar(self.queue_panel, command=self.queued.yview)
        self.queued.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side='right', fill='y')
        self.queued.pack(fill='x', pady=(4, 0))
        self.queued.bind('<Delete>', self.remove)
        self.submit = self.button(bottom, 'Send', self.send, GREEN)
        self.submit.pack(side='right')
        self.stop_button = self.button(bottom, 'Stop', self.stop)
        self.stop_button.pack(side='right', padx=8)
        self.interrupt_button = self.button(bottom, 'Interrupt & send', self.interrupt)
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

    @staticmethod
    def button(parent, text, action, color=FIELD):
        return tk.Button(parent, text=text, command=action, bg=color, fg=TEXT if color == FIELD else BG,
                         activebackground=BLUE, activeforeground=BG, padx=14, pady=6, bd=0, relief='flat')

    def pick(self):
        path = filedialog.askdirectory(parent=self.root, mustexist=True)
        if path:
            self.choose(Path(path))

    def choose(self, path):
        self.project = path.resolve()
        self.folder.set(str(self.project))
        self.reset()

    def reset(self):
        self.workspace.reset()
        self.transcript.configure(state='normal')
        self.transcript.delete('1.0', 'end')
        self.input.delete('1.0', 'end')
        self.append('Suite', 'Choose a project, provider and model to start. Your selected provider may receive your messages and project context.')
        self.status.set('Ready')
        self.refresh_queue()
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
        if ws.stopping:
            self.status.set('Could not cancel. Waiting for the turn to finish…' if ws.cancel_failed else 'Stopping…')
        for control in self.controls:
            control.configure(state='disabled' if ws.busy or pending else 'normal')
        self.submit.configure(text='Queue' if ws.busy or pending else 'Send')
        self.stop_button.configure(state='normal' if ws.busy and not ws.paused else 'disabled')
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

    def send(self, _event=None, *, interrupt=False):
        if self.closing or self.confirming_close:
            return 'break'
        prompt = self.input.get('1.0', 'end').strip()
        enqueue = self.workspace.busy or self.workspace.pending
        try:
            if enqueue:
                self.workspace.enqueue(prompt, interrupt=interrupt)
            else:
                if not self.provider.get().strip() or not self.model.get().strip():
                    raise ValueError('Enter a provider and model name.')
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
        self.append('You', prompt)
        self.refresh_queue()
        self.status.set('Working…')
        self.root.after(60, self.check)

    def resume(self, *, automatic=False):
        if self.closing or self.confirming_close:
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
        self.input.focus_set()

    def check(self):
        # askyesno runs a nested event loop. Leave the result queued until
        # we know whether to continue normally or discard pending work.
        result = None if self.confirming_close else self.workspace.receive()
        if result is None:
            self.root.after(60, self.check)
            return
        if self.closing:
            self.workspace.reset()
            self.root.destroy()
            return
        kind, text = result
        self.append('Agent' if kind == 'answer' else 'Suite', text)
        self.status.set('Ready' if kind != 'error' else 'Turn failed')
        self.resume(automatic=True)

    def stop(self):
        self.workspace.stop()
        self.refresh_queue()

    def close(self):
        if self.closing or self.confirming_close:
            return
        if self.workspace.busy or self.workspace.pending:
            self.confirming_close = True
            try:
                if not messagebox.askyesno('Devtonic Suite', 'Stop work, discard queued prompts and close?'):
                    return
            finally:
                self.confirming_close = False
        self.closing = True
        if self.workspace.busy:
            self.stop()
        else:
            self.workspace.reset()
            self.root.destroy()


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()
