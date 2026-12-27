"""Installed entry point. Always run with the adjacent CPython in isolated mode."""
import os
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parent


def configure_tk(python):
    # Ignore host installations and Tcl package paths. In the Windows standalone
    # build init.tcl and tk.tcl are embedded in the Tcl 9 DLLs, not in tcl/*.
    os.environ.pop('TCLLIBPATH', None)
    for var, script in [('TCL_LIBRARY', 'tcl9.0/init.tcl'), ('TK_LIBRARY', 'tk9.0/tk.tcl')]:
        os.environ.pop(var, None)
        for directory in ('lib', 'tcl'):
            path = python / directory / script
            if path.is_file():
                os.environ[var] = str(path.parent)
                break


def create_window():
    if Path(sys.prefix).resolve() != ROOT / 'python' or not sys.flags.isolated:
        raise RuntimeError('Start Devtonic Suite from the installed launcher.')
    configure_tk(ROOT / 'python')
    os.environ['HERMES_DISABLE_LAZY_INSTALLS'] = '1'
    # pythonw has no console. The agent's logging/stdio setup expects streams.
    for stream in ('stdout', 'stderr'):
        if getattr(sys, stream) is None:
            setattr(sys, stream, open(os.devnull, 'w', encoding='utf-8'))
    sys.path[:0] = [str(ROOT), str(ROOT / 'runtime')]
    import tkinter as tk
    from devtonic_suite.app import App

    root = tk.Tk(className='DevtonicSuite')
    if sys.platform != 'darwin':
        root.iconphoto(True, tk.PhotoImage(master=root, file=str(ROOT / 'suite.png')))
    return App(root, entry_point=ROOT / 'launch.py')


if __name__ == '__main__':
    create_window().root.mainloop()
