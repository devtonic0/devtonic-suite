"""Shared colors, controls and keyboard traversal for the native windows."""
import tkinter as tk

BG, PANEL, FIELD = '#10141d', '#19202e', '#242e3f'
TEXT, MUTED, GREEN, BLUE = '#edf2fa', '#acb9cd', '#b6e59e', '#8cbcff'


def button(parent, text, action, color=FIELD):
    return tk.Button(parent, text=text, command=action, bg=color, fg=TEXT if color == FIELD else BG,
                     activebackground=BLUE, activeforeground=BG, highlightcolor=BLUE,
                     padx=14, pady=6, bd=0, relief='flat')


def bind_traversal(widget):
    def traverse(event, back=False):
        target = event.widget.tk_focusPrev() if back else event.widget.tk_focusNext()
        target.focus_set()
        return 'break'

    widget.bind('<Tab>', traverse)
    widget.bind('<Shift-Tab>', lambda event: traverse(event, back=True))
    if widget.tk.call('tk', 'windowingsystem') == 'x11':
        widget.bind('<ISO_Left_Tab>', lambda event: traverse(event, back=True))
