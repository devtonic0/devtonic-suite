# Devtonic Suite

A native project workspace with a local text editor and **Devtonic Agent in the same process**. Pick a trusted project and edit files without an account. For chat, choose a provider and model. Neither workflow starts a CLI, browser server, Electron shell or separate background service.

This is an **early developer preview**, not a replacement for [Devtonic Desktop](https://github.com/devtonic0/devtonic-electron). Standalone installers bundle Python, Tk and the Agent runtime, but no credentials, model weights or provider access. Chat and Code share a resizable workspace. The Electron app still has more panels, tools and worker features.

![Chat alongside a project text search and the matching line in the native editor](docs/images/workspace.png)

*Installed Linux preview. Disposable project and local loopback conversation, not a live provider.*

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

The installed GUI entry point is `devtonic-suite`. The window opens without credentials. For local editing only, run `python -m devtonic_suite` from the Suite checkout with Python 3.11–3.14 and Tk. Skip Agent setup and go straight to **Open folder** → **Code**.

1. Choose **Agent setup** or press **F1** for the local guide. If the adapter is missing, check that Suite and the matching Agent fork are installed together. Configure provider access in **Agent**, in the profile you use with Suite. The guide doesn't launch anything, change settings or check your account. Never put a key in Suite or in chat.
2. Use **Open folder** to choose a trusted project. Check the **provider name** and **model ID**. Enter them if blank. You can use **Tab** and **Shift+Tab** to leave the composer and navigate the controls.
3. Press **Enter** or choose **Send**. Your provider may receive prompt and project data. Local UI does not guarantee local inference.

**Optional defaults:** A launcher can supply `DEVTONIC_SUITE_PROVIDER` and `DEVTONIC_SUITE_MODEL` as a pair of public IDs. On a fresh chat, **Use profile model** reads only the selected Agent profile's `config.yaml` to fill the public `model.provider` and `model.default` IDs. This does not sign in, verify access, send a prompt or change your profile. Sending pauses until the read finishes or you close Agent activity. Check both IDs before sending. Missing, changed, malformed or key-like pairs are ignored. You can always enter the IDs manually.

## Workspace shortcuts

On macOS use **⌘** in place of **Ctrl**. The panel finder lists actions available in your current project.

| Shortcut | Action |
| --- | --- |
| Ctrl+K | Find a panel or action. Type to filter, use arrows and Enter to open, Esc to cancel. |
| Ctrl+B | Hide or restore the sidebar. |
| Ctrl+T | New chat in the current project. Switch chats with the toolbar picker. |
| F2 / Shift+F2 | Show Code, or open a separate editor window if none is open. |
| Ctrl+P | Quick Open by partial relative path, ignoring case. |
| Ctrl+Shift+F | Search the saved text of project files for a literal, case-sensitive phrase. |
| F4 / F5 / F6 | Profile usage, project progress, file review. |
| F7 | Agent activity: bundled revision, current turn, elapsed time, Stop, queue and Resume. |

The Agent panel reports this chat's work, not other processes. It never lists private drafts or review payloads. A detected adapter does not imply working provider access.

## Files & editor

1. Choose a trusted **local project folder**, then **Code** (**F2**). Drag the divider to resize. In a narrow window Code temporarily replaces chat. **Chat** or **Hide code** returns to chat without losing edits. Use **Close editor** in the panel finder to release the buffer. Browsing, finding and saving never add file contents to prompts or the transcript.
2. Select a folder or file and press **Enter**, double-click or choose **Open**. Use **Up** to return toward the project root. **Refresh** updates the list, not the current buffer. Suite checks at most the first 500 entries of one folder at a time and reports truncation.
3. Use **Ctrl+F** (**⌘+F** on Mac) for a literal, case-sensitive search in the open file. **Enter** in Find or **F3** goes to the next match and wraps. **Tab** and **Shift+Tab** move between controls. **Esc** still stops the chat turn.
4. An asterisk marks unsaved edits. Choose **Save** (**Ctrl+S** or **⌘+S**) to write. There's no autosave. Opening another file, reloading, changing projects or closing asks before discarding edits. Choose **No** to keep editing or save first. **New chat** leaves the editor alone.
5. Save checks for outside changes, including a replacement or deletion. On a conflict, the editor keeps your buffer. Copy edits you want to keep, then choose **Reload** to read the disk version. There is no forced overwrite, automatic merge or background watcher.

Use **Search** or **Quick Open**, enter a query and press Enter. Open a result to jump to the matching line. Searches are local and on demand: no index, no unsaved changes and no network traffic. They skip generated folders and stop at 200 results, 2,000 files, 200 folders, 12 levels or 32 MiB of normalized text. Partial results are labeled. Change the query or press **Stop** to cancel.

This preview edits one existing UTF-8 text file at a time, up to **256 KiB** including the optional BOM. It preserves a consistent LF, CRLF or CR convention and does not add a final newline. It refuses binary data, mixed endings and other encodings. Use a dedicated editor for files with special permissions or metadata.

Suite refuses home and system roots, links, hidden entries, common secret, key and profile paths, and recognizable credential text. These checks can miss disguised secrets or exclude ordinary files. Use only trusted projects without sensitive data. See [file boundaries and save limits](ARCHITECTURE.md#local-files).

## Review files (F6)

Ordinary chat stays text-only. A file review is a **separate, one-time message**, not permission to browse, run commands or apply changes. Use a trusted project and a provider you trust with the entire selection. The provider may retain the message.

1. Finish chat and clear the queue. Set the provider and model, then write a draft in chat **without pressing Enter**. Open a saved text file in **Code** (F2). Press **F6** from chat or the editor and choose **Add open file**. Repeat for other files, or select one and choose **Remove**. Browsing and opening files never add them automatically.
2. Choose **Preview prompt**. Check the provider and model, instructions, your draft, every relative path and the full file text. This is the message Suite gives Agent, not a preview of the provider's internal request. Agent controls the endpoint. If anything is sensitive or unexpected, **Cancel**. Otherwise check **I checked the full contents and destination**, then **Send once**. Suite checks the saved versions again. A changed file needs a fresh review. File reviews can't be queued or retried with **Retry**.
3. Treat the answer as untrusted. Select a proposal, then **Show diff**. **Reject** drops just that change. **Accept & save** writes just that file, checks the result and updates a matching clean editor. A conflict or a failed verification isn't a successful save: check the file on disk. There is no force option. Malformed or unsafe responses are discarded in full.
4. **Cancel** or **Esc** in Review drops remaining proposals or stops an active review. Closing Review also discards pending decisions. This cannot recall a sent request or undo earlier approvals. Once a save begins, wait for verification. Plain prompts queued during review are separate; finish the decisions before resuming the queue.
5. Under **Verified saves**, choose the turn and file. **Saved diff** compares the file as sent with the verified result, including if you already had local changes before sending. **Compare now** compares that result with the current file on disk. Neither uses Git HEAD, the index or unsaved editor text. The last 20 verified file changes stay in that chat's memory, even if you close Review. Closing that chat, changing projects or exiting clears them.

Use up to four files, each up to 32 KiB of normalized UTF-8 text and 1,024 line breaks, and an 8 KiB draft. The editor guards still apply. No Progress files, new paths, deletes or renames. Secret filters are extra checks, not a guarantee. **Accept & save is Linux-only** in this preview and refuses files with extended attributes or ACLs. Other platforms can preview and reject, not apply. See [review limits](ARCHITECTURE.md#confirmed-file-review).

## Project progress (F5)

Choose **Open folder** → **Progress**. This is the project's backlog, not a plan for the current prompt. A new conversation leaves it alone. Suite never creates items from chat or sends this list to the agent.

- Enter a title and press **Enter** to add it. Select a row and press **Space** to toggle completion. Type a replacement title and choose **Rename selected** to change it. **Remove** asks first.
- Choose **Original order**, **Unfinished first** or **Completed first**. **Hide completed** removes a finished item from view immediately. Neither control changes the file order. The completed count includes hidden items.
- **Save** (**Ctrl+S** or **⌘+S**) writes `devtonic-progress.json` at the project root. Add, rename or clear a pending title first. There is no autosave. The file is ordinary project text: review it before sharing the project or committing it to version control.
- Closing, switching projects or choosing **Reload** prompts before discarding work. If the file was changed, created or deleted elsewhere, Save refuses to overwrite it. Keep a copy of your edits before reloading. Unknown formats cannot be edited from Progress.

Use up to 1,000 single-line titles of 240 characters each, within the editor's 256 KiB file and privacy limits. First save needs a local filesystem with hard-link support. See [file safety](ARCHITECTURE.md#project-progress).

## Profile usage (F4)

1. Open **Usage** and check the displayed runtime profile path. Choose **Load usage** to read accounting counters from that profile's `state.db`. This is **all projects**, not just the open folder or current model. To choose a different profile, launch Suite with an absolute `HERMES_HOME`. No database is created and no chat text, settings or diagnostic logs are collected.
2. Compare **Today** or the last **7**, **14** or **30** local calendar days. Select a model for fresh input, output, cache reads, cache writes and auxiliary calls. **By day** groups by session start. **Refresh** takes another snapshot; switching ranges does not. *Unavailable* is a read problem, not an empty report. `—` indicates a missing count or inapplicable amount; `+` marks an incomplete count.
3. Optional: **Find prices** downloads the public [models.dev catalog](https://models.dev/api.json) without signing in. Suite matches provider and model IDs locally. It sends no IDs, prompts, usage or profile information. These are current base rates, not historical prices, account discounts or tiered rates. A failed or unmatched lookup keeps previous prices.
4. To work offline or override a listed rate, select a model, enter USD **per million tokens** in the relevant fields and choose **Apply rates**. Blank falls back to the listed rate; `0` explicitly prices that bucket at zero. Recorded charges and recorded estimates take priority. An unpriced amount is **Unknown**, not free. **Partial** totals omit unknowns. `≈` includes estimates, not an invoice.
5. Subscription **API equivalent** is for comparison only. It never contributes to cost or alerts. **Set alerts** checks the known cost for today, including estimates. Alerts only display a message; they don't stop calls. Zero or blank disables a threshold. Prices, overrides and alerts last only until the Usage window closes.

## Chat controls

- Press **Enter** to send, or **Shift+Enter** for a new line. While a turn is running, **Enter** or **Queue** adds a follow-up. Prompts run in order. Remove any pending prompt before it starts.
- The header shows the current prompt, whether Suite is opening the session or waiting for a reply, and elapsed minutes and seconds. There is no animated progress bar or completion estimate. Pending prompts stay in the queue until they start. Replies appear in the transcript.
- **Interrupt & send** (**Ctrl+Enter**, or **⌘+Enter** on Mac) stops the current turn and puts your new prompt ahead of earlier follow-ups. It waits for the current turn to end. It cannot undo actions already taken.
- **Stop** or **Esc** waits for the turn to exit and discards its late reply. Stop and errors leave follow-ups paused. Use **Resume queue** to continue. Queued prompts stay in memory. The project, provider and model stay locked while running or queued. Closing discards unsent prompts.
- **Retry** sends the same ordinary chat prompt again after an error or ordinary stop. It can incur another charge. It leaves your draft and any paused follow-ups alone. Starting another prompt, editing the route or resetting the conversation clears the retry. If cancellation itself fails, Suite waits for the turn to finish, discards its reply and does not offer a one-click retry.
- **New chat** opens a separate conversation. Keep up to eight chats per project in memory. Each retains its own draft, route, transcript, retry, last review answer (F6) and verified saves. Finish a turn, clear the queue and resolve any review before switching. **Close chat** discards just that chat. Switching projects or quitting asks before discarding unsent drafts. Neither action erases provider or runtime records.
- **Open folder** clears all chats to avoid carrying context between projects. Changing a provider or model starts a new Agent session on the next turn. Suite blocks common credential patterns in the composer before queueing, interrupting or sending; never rely on this to identify every secret.

## Design and roadmap

`devtonic_suite/app.py` owns the Tk window. `workspace.py` binds one project, model and provider to one session. The agent runs on a background thread; only the GUI thread changes widgets. A queue carries results back. Provider errors are deliberately not copied verbatim into the transcript. Tests inject a local adapter, so they do not spend provider credits.

See the [architecture](ARCHITECTURE.md) and [roadmap](ROADMAP.md) for the integration and installer checks. Manual editing does not enable agent tools. Chat requires the fork's `devtonic.session` module; a checkout without that adapter can still run the UI tests below.

## Tests and contributions

Run the GUI tests from the `devtonic-suite` checkout. They need Python 3.11–3.14 with Tk, but no provider account. `python -m tkinter` should open a sample window. Some Linux distributions package Tk separately as `python3-tk`.

```sh
python -m unittest discover -s tests -v
```

The Tk tests use a shared interpreter and hidden windows when a display is available. Tests use disposable projects and SQLite profiles, an injected session and a mock public catalog. On a headless Linux host use `xvfb-run -a`; on Mac or Windows set `SUITE_TEST_GUI=1` to enable GUI tests. See [Contributing](CONTRIBUTING.md) for PRs, [Issues](https://github.com/devtonic0/devtonic-suite/issues/new/choose) for tickets, and [Security](SECURITY.md) for private reports.

[MIT license](LICENSE) · [Desktop](https://github.com/devtonic0/devtonic-electron) · [Web](https://github.com/devtonic0/devtonic-web) · [Agent](https://github.com/devtonic0/devtonic-agent)
