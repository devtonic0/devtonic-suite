"""Shared controls and lifecycle helpers for the native windows."""
from queue import Empty, SimpleQueue
from threading import Thread
import tkinter as tk
from tkinter import font, ttk

BG, PANEL, FIELD = '#101116', '#15171d', '#242731'
TEXT, MUTED, GREEN, BLUE = '#eceef4', '#a0a6b6', '#87ddb4', '#a9afff'
BORDER, SELECTED = '#393e49', '#292a42'


def workspace_style(root):
    # TkDefaultFont is a named font, not a family. Using it as the family
    # in a size tuple can silently select a bitmap fallback on Linux.
    family = font.nametofont('TkDefaultFont', root=root).actual('family')
    for option, value in (('highlightBackground', PANEL), ('highlightColor', BLUE),
                          ('selectBackground', SELECTED), ('selectForeground', TEXT)):
        root.option_add('*' + option, value)
    if root.tk.call('tk', 'windowingsystem') == 'x11':
        for option, value in (('background', BORDER), ('troughColor', PANEL), ('width', 10),
                              ('activeBackground', MUTED), ('borderWidth', 0), ('highlightThickness', 0)):
            root.option_add('*Scrollbar.' + option, value)
        style = ttk.Style(root)
        style.configure('Suite.TCombobox', arrowsize=14, padding=5, foreground=TEXT,
                        fieldbackground=FIELD, background=FIELD, arrowcolor=MUTED, borderwidth=0)
        style.map('Suite.TCombobox', fieldbackground=[('readonly', FIELD)],
                  foreground=[('disabled', MUTED), ('readonly', TEXT)], background=[('active', SELECTED)])
    return family


def _invoke_now(event):
    # Tk can defer a key press until the selected chat, queue item or review has changed.
    if event.widget.winfo_viewable():
        event.widget.invoke()
    return 'break'


def button(parent, text, action, color=FIELD):
    control = tk.Button(parent, text=text, command=action, bg=color, fg=TEXT if color == FIELD else BG,
                        activebackground=BLUE, activeforeground=BG, highlightcolor=BLUE, highlightthickness=1,
                        disabledforeground=MUTED if color == FIELD else '#45475c',
                        highlightbackground=parent.cget('bg'), padx=12, pady=6, bd=0, relief='flat')
    for sequence in ('<space>', '<<Invoke>>', '<Return>'):
        control.bind(sequence, _invoke_now)
    return control


def checkbutton(parent, text, variable, action):
    return tk.Checkbutton(parent, text=text, variable=variable, command=action,
                          fg=TEXT, bg=parent['bg'], activebackground=FIELD,
                          activeforeground=TEXT, selectcolor=FIELD, highlightcolor=BLUE)


def _run(results, action, args, failure, public):
    try:
        results.put((action(*args), None))
    except Exception as exc:
        results.put((None, str(exc) if isinstance(exc, public) else failure))


class WindowJob:
    """One active poll. A retired job can only deliver to its abandoned queue."""
    def __init__(self, window):
        self.window = window
        self.busy = self.poll = None
        window.bind('<Destroy>', self._retire, add='+')

    def _retire(self, event=None):
        if event is None or event.widget is self.window:
            if self.poll is not None:
                self.window.after_cancel(self.poll)
            self.busy = self.poll = None

    def start(self, kind, action, args, receive, failure, public=()):
        self._retire()
        self.busy = kind
        results = SimpleQueue()
        # The thread has no references to widgets or the receive callback.
        Thread(target=_run, args=(results, action, args, failure, public),
               name='suite-' + kind, daemon=True).start()
        self.poll = self.window.after(25, self._check, results, receive)

    def _check(self, results, receive):
        try:
            result, error = results.get_nowait()
        except Empty:
            self.poll = self.window.after(25, self._check, results, receive)
            return
        self.busy = self.poll = None
        receive(result, error)


def bind_traversal(widget):
    def traverse(event, back=False):
        target = event.widget.tk_focusPrev() if back else event.widget.tk_focusNext()
        target.focus_set()
        return 'break'

    widget.bind('<Tab>', traverse)
    widget.bind('<Shift-Tab>', lambda event: traverse(event, back=True))
    if widget.tk.call('tk', 'windowingsystem') == 'x11':
        widget.bind('<ISO_Left_Tab>', lambda event: traverse(event, back=True))
