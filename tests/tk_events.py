"""Drive hidden Tk windows without waiting for the native event queue to empty."""
import atexit
from functools import cache


@cache
def interpreter():
    # Cocoa owns one application per process. Cases use separate Toplevels.
    import tkinter as tk
    root = tk.Tk()
    root.withdraw()
    atexit.register(root.destroy)
    return root


def pump(root):
    import _tkinter

    # Aqua can continually post new window events. A Tcl `update` then never
    # returns to the caller to check the worker state or its deadline.
    for _ in range(64):
        if not root.tk.dooneevent(_tkinter.DONT_WAIT):
            break
