"""Drive hidden Tk windows without waiting for the native event queue to empty."""


def pump(root):
    import _tkinter

    # Aqua can continually post new window events. A Tcl `update` then never
    # returns to the caller to check the worker state or its deadline.
    for _ in range(64):
        if not root.tk.dooneevent(_tkinter.DONT_WAIT):
            break
