# Devtonic Suite

A native project chat window with **Devtonic Agent in the same process**. Pick a trusted project, choose a provider and model, and keep a conversation open without starting a CLI, browser server, Electron shell or separate background service.

This is an **early developer preview**, not a replacement for [Devtonic Desktop](https://github.com/devtonic0/devtonic-electron). It demonstrates a native GUI and an embedded session boundary. It does not bundle an agent, model weights or provider access. For a full editor, dockable panels and downloadable desktop installers, use the Electron app.

## Platforms

The native app targets **Windows, macOS and Linux**. It uses the operating system's Python/Tk runtime. The CI matrix builds and installs a Python wheel and exercises the window and chat controls on each OS with a test session. It does not build standalone installers or validate an account with a live provider. This preview still requires Python, Tk and the matching agent fork.

## Setup

For chat, use [uv](https://docs.astral.sh/uv/) and Python 3.14 with Tk support. Use a separate test profile. The matching [Devtonic Agent fork](https://github.com/devtonic0/devtonic-agent) must provide the `devtonic.session` adapter; upstream Hermes alone does not provide that module. Use the fork's frozen dependency graph rather than a plain pip install of the agent.

```sh
git clone https://github.com/devtonic0/devtonic-suite.git
git clone https://github.com/devtonic0/devtonic-agent.git
cd devtonic-agent
uv sync --frozen --python 3.14
uv pip install --python .venv -e ../devtonic-suite
```

Activate the Agent environment with `source .venv/bin/activate` on Linux or macOS, or `.venv\Scripts\Activate.ps1` in Windows PowerShell. Use an environment that permits script execution under your organization's policy.

```sh
python -m devtonic_suite
```

The installed GUI entry point is `devtonic-suite`. The window opens without credentials.

1. Choose **Agent setup** or press **F1** for the local guide. If the adapter is missing, check that Suite and the matching Agent fork are installed together. Configure provider access in **Agent**, in the profile you use with Suite. The guide doesn't launch anything, change settings or check your account. Never put a key in Suite or in chat.
2. Use **Open folder** to choose a trusted project. Check the **provider name** and **model ID**. Enter them if blank. You can use **Tab** and **Shift+Tab** to leave the composer and navigate the controls.
3. Press **Enter** or choose **Send**. Your provider may receive prompt and project data. Local UI does not guarantee local inference.

**Optional launch defaults:** A launcher can supply `DEVTONIC_SUITE_PROVIDER` and `DEVTONIC_SUITE_MODEL` as a pair of public IDs. These are Suite hints, not an account lookup. Missing, malformed or key-like pairs are ignored. Both fields remain editable before sending; Suite neither reads a profile to populate them nor saves edits to Agent.

## Chat controls

- Press **Enter** to send, or **Shift+Enter** for a new line. While a turn is running, **Enter** or **Queue** adds a follow-up. Prompts run in order. Remove any pending prompt before it starts.
- The header shows the current prompt, whether Suite is opening the session or waiting for a reply, and elapsed minutes and seconds. There is no animated progress bar or completion estimate. Pending prompts stay in the queue until they start. Replies appear in the transcript.
- **Interrupt & send** (**Ctrl+Enter**, or **⌘+Enter** on Mac) stops the current turn and puts your new prompt ahead of earlier follow-ups. It waits for the current turn to end. It cannot undo actions already taken.
- **Stop** or **Esc** waits for the turn to exit and discards its late reply. Stop and errors leave follow-ups paused. Use **Resume queue** to continue. Queued prompts stay in memory. The project, provider and model stay locked while running or queued. Closing discards unsent prompts.
- **Retry** sends the same prompt again after an error or ordinary stop. It can incur another charge. It leaves your draft and any paused follow-ups alone. Starting another prompt, editing the route or resetting the conversation clears the retry. If cancellation itself fails, Suite waits for the turn to finish, discards its reply and does not offer a one-click retry.
- **New conversation** clears the display and starts a new session. It does not erase provider or runtime records.
- **Open folder** resets the conversation to avoid carrying chat context between projects. A changed provider or model starts a new agent session on the next turn.

## Design and roadmap

`devtonic_suite/app.py` owns the Tk window. `workspace.py` binds one project, model and provider to one session. The agent runs on a background thread; only the GUI thread changes widgets. A queue carries results back. Provider errors are deliberately not copied verbatim into the transcript. Tests inject a local adapter, so they do not spend provider credits.

See the [architecture](ARCHITECTURE.md) and [roadmap](ROADMAP.md) for the integration and installer checks. This preview does not yet enable agent tools or file editing. Its chat requires the fork's `devtonic.session` module; a checkout without that adapter can still run the UI tests below.

## Tests and contributions

Run the GUI tests from the `devtonic-suite` checkout. They need Python 3.11–3.14 with Tk, but no provider account. `python -m tkinter` should open a sample window. Some Linux distributions package Tk separately as `python3-tk`.

```sh
python -m unittest discover -s tests -v
```

The Tk test uses a real hidden window when a display is available. On a headless Linux host use `xvfb-run -a`; on Mac or Windows set `SUITE_TEST_GUI=1` to enable it. See [Contributing](CONTRIBUTING.md) for PRs, [Issues](https://github.com/devtonic0/devtonic-suite/issues/new/choose) for tickets, and [Security](SECURITY.md) for private reports.

[MIT license](LICENSE) · [Desktop](https://github.com/devtonic0/devtonic-electron) · [Web](https://github.com/devtonic0/devtonic-web) · [Agent](https://github.com/devtonic0/devtonic-agent)
