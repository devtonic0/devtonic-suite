# Native workspace

`devtonic_suite.app.App` creates the Tk window and owns widget state. The main thread accepts prompts, renders the queue and reads completed results via `after`. It never waits synchronously for a provider response.

`devtonic_suite.workspace.Workspace` binds a session to a resolved project folder, model and provider. It admits one foreground turn at a time. A worker thread constructs the adapter lazily, calls `ask`, and writes a terminal result to a thread-safe queue. Only the GUI thread can select the next prompt. Stop requests cancellation and holds follow-ups until Resume; a priority replacement waits for the old turn to exit. Late answers are discarded.

`open_session` imports `devtonic.session.Session` from the matching Devtonic Agent fork. This is an in-process Python interface, not a subprocess or gateway API. The app can open without the adapter but cannot answer a prompt without a configured runtime. Provider credentials belong in the runtime profile, not in the project, GUI settings or chat. Project selection is a context boundary, not a filesystem sandbox.

`tests/test_workspace.py` uses disposable project folders and an injected adapter to test control flow and the real Tk widgets. These tests are distinct from verifying the actual runtime and from launching an installed native package. See [the roadmap](ROADMAP.md) for the remaining gates.
