# Devtonic Suite

A native project chat window with **Devtonic Agent in the same process**. Pick a trusted project, choose a provider and model, and keep a conversation open without starting a CLI, browser server, Electron shell or separate background service.

This is an **early developer preview**, not a replacement for [Devtonic Desktop](https://github.com/devtonic0/devtonic-electron). Standalone installers bundle Python, Tk and the Agent runtime, but no credentials, model weights or provider access. For a full editor and dockable panels, use the Electron app.

## Platforms

The [native installer workflow](https://github.com/devtonic0/devtonic-suite/actions/workflows/native.yml) targets **Windows x64** (Setup.exe), **macOS on Apple silicon** (DMG) and **Debian/Ubuntu x64** (DEB). Download only an artifact from a trusted, successful run. Each platform must install the package and pass a two-turn chat check with a local test provider before uploading its artifact. These preview builds are unsigned and not notarized. See [installation, verification and removal](docs/packaging.md).

## Setup from source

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

The installed GUI entry point is `devtonic-suite`. The window opens without credentials. To send a turn, configure a provider in the agent environment first. Use **Open folder**, enter your **provider name** and **model ID**, then choose **Send** or press **Enter**. Do not enter API keys into these fields. Your provider can receive prompt and project data. Local UI does not guarantee local inference.

## Chat controls

- Press **Enter** to send, or **Shift+Enter** for a new line. While a turn is running, **Enter** or **Queue** adds a follow-up. Prompts run in order. Remove any pending prompt before it starts.
- **Interrupt & send** (**Ctrl+Enter**, or **⌘+Enter** on Mac) stops the current turn and puts your new prompt ahead of earlier follow-ups. It waits for the current turn to end. It cannot undo actions already taken.
- **Stop** leaves any remaining queue paused. Use **Resume queue** to continue. Failures also pause the queue. Queued prompts stay in memory. The selected project, provider and model stay locked until the queue is empty. Closing the window discards unsent prompts.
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
