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


def prepare():
    if Path(sys.prefix).resolve() != ROOT / 'python' or not sys.flags.isolated:
        raise RuntimeError('Start Devtonic Suite from the installed launcher.')
    # pythonw has no console. The agent's logging/stdio setup expects streams.
    for stream in ('stdout', 'stderr'):
        if getattr(sys, stream) is None:
            setattr(sys, stream, open(os.devnull, 'w', encoding='utf-8'))
    sys.path[:0] = [str(ROOT), str(ROOT / 'runtime')]
    from devtonic_suite.home import initialize
    profile = initialize()
    configure_tk(ROOT / 'python')
    if sys.platform == 'win32':
        # WebView2 must not try to write next to the installed interpreter.
        os.environ['WEBVIEW2_USER_DATA_FOLDER'] = str(profile / 'WebView2')


def create_window():
    prepare()
    import tkinter as tk
    from devtonic_suite.app import App
    from devtonic_suite.window_chrome import LINUX_APP_ID

    root = tk.Tk(className=LINUX_APP_ID if sys.platform == 'linux' else 'DevtonicSuite')
    if sys.platform != 'darwin':
        root.iconphoto(True, tk.PhotoImage(master=root, file=str(ROOT / 'suite.png')))
    return App(root, entry_point=ROOT / 'launch.py')


def main():
    if sys.argv[1:] == ['--worker-chain']:
        prepare()
        from devtonic_suite.worker_runner import main as run_chain
        run_chain(ROOT)
        return
    if os.environ.get('DEVTONIC_SUITE_CLASSIC') != '1':
        prepare()
        try:
            from devtonic_suite.desktop import launch
            launch(ROOT)
            return
        except (ImportError, RuntimeError) as exc:
            print(f'System webview unavailable ({type(exc).__name__}); using Classic.', file=sys.stderr)
    window = create_window()
    # Count Classic alongside desktop profile windows; never upgrade under a live editor.
    from devtonic_suite.update_install import register
    lease = register(ROOT)
    if lease.file is None:
        from tkinter import messagebox
        messagebox.showinfo('Devtonic Suite', 'Please wait until the update finishes and reopen Suite.')
        window.root.destroy()
        return
    try:
        window.root.mainloop()
        if window.closing:
            # No checks or downloads in Classic. If the desktop handed off a
            # verified update, this may be the last remaining editor.
            from devtonic_suite.updates import Updater
            Updater(ROOT).finish(lease)
    finally:
        lease.close()


if __name__ == '__main__':
    main()
