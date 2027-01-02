# Devtonic Suite

> [!IMPORTANT]
> Devtonic Suite is in early development. We may release several updates in a single day. You can turn off automatic updates in **Settings → App updates**.

Open a trusted project, edit files and chat with Devtonic Agent in one desktop window. The editor works offline without an account. For chat, choose a provider and model. The editor and Agent run in the same process, without a separate CLI, browser server or Electron shell.

This **developer preview** uses the [Devtonic Desktop](https://github.com/devtonic0/devtonic-electron) workspace design in your system webview. The installers include the offline UI, Python, Agent and a Classic Tk fallback. They do not include credentials or model weights. Suite opens a system terminal rather than an embedded shell. Open **Workspace → Git** to review, commit and sync changes. Agents shows the foreground turn and Suite’s background workers, not unrelated processes.

![Chat and Code side by side in a sample Python project, with a test for the trail distance limit](docs/images/chat.png)

*Screenshots show the installed Linux app with a sample project and example conversation.*

## Platforms

The [native installer workflow](https://github.com/devtonic0/devtonic-suite/actions/workflows/native.yml) targets **Windows x64** with WebView2 (Setup.exe), **macOS on Apple silicon** with WKWebView (DMG) and **Ubuntu 24.04+ / Debian 13 x64** with WebKitGTK 4.1 (DEB). Download only an artifact from a trusted successful run. CI installs each package and drives both the default workspace and Classic with a local test provider before upload. Preview builds are unsigned and not notarized. See [installation, verification and removal](docs/packaging.md).

## First launch and profiles

Install from [GitHub Releases](https://github.com/devtonic0/devtonic-suite/releases/latest). **Settings → App updates** shows your version, **Check now** and the automatic update switch. The installed desktop checks at launch and every six hours. Once a verified download is ready, choose **Restart** to install and reopen, or **Later** to dismiss the notice for that version in this window. Save changes, finish active work and close other Suite windows first. Restart remains available in Settings. Automatic updates still install on normal exit from the last window. Debian packages require system authorization. Older previews may need one manual upgrade. Classic can finish a pending update but never checks for one. Source installs do not self-update.

If no signed release is published, Check now cannot determine whether you're current. Try again after publication. A missing installer, a connection issue or a failed authenticity check is reported separately. Do not install an unverified download.

Upgrading from a previous preview? Suite now starts with its own profile in `~/.devtonic` (on Windows, `%USERPROFILE%\.devtonic`). **It does not reuse your Hermes sign-in, Codex CLI session or shell API keys.** No migration is required. Choose one of the following on first launch, or reopen the wizard from **Settings → Set up chat**:

- **Connect ChatGPT / Codex** opens the system browser for a separate sign-in. Use a ChatGPT account with Codex access. Allow the return to `localhost:1455` on this machine. Close any other Codex sign-in if that port is busy. This is separate from OpenAI API billing.
- **Use an API key** lets you search for a provider. Enter the key only in Suite’s masked key field. Keys are saved locally by Agent, not verified with a test request. Never enter one in Chat or a model field.
- **Use a local model** opens the Ollama library. If Ollama isn't running, use **Start Ollama** or follow **Get Ollama** to install it, then refresh. **Custom server** keeps the manual OpenAI-compatible setup: enter a loopback HTTP address with an explicit port and `/v1`, then the exact model ID.
- **Continue offline** opens the workspace without connecting anything. **Import model IDs from Hermes** is optional and reads only the public provider and model pair from the standard profile. It does not copy authentication or server addresses.

![First launch: connect ChatGPT, enter an API key, use a local model or continue offline](docs/images/setup.png)

Open the model list in setup, Chat or Settings for current suggestions, or type an exact ID. **Refresh models** checks again immediately. API providers use public [models.dev](https://models.dev) suggestions, not a guarantee of access. The request contains no key, provider choice, project or messages. ChatGPT / Codex asks ChatGPT separately using this profile’s sign-in, so restricted models and extended context options depend on your account. Refresh failures keep previous suggestions. Public IDs are cached locally; account-specific results stay in the window. Offline, the bundled list and saved choices still work.

**Save & use** makes this the default for the profile and the current chat. In [Chat's model picker](docs/images/providers.png), **Use for this chat** leaves the default alone. Switching models or replacing credentials can start a fresh Agent session; the visible conversation stays in the window.

### Run a local model

1. Open **Settings → Set up chat → Use a local model** or choose **Browse local models** on the local route. The library checks system RAM, CPU threads and free space on the home drive locally. The recommendation is an estimate for a 64K context, not a GPU or speed guarantee. An existing Ollama service may store models on another drive.
2. Select **Download & run** for a suggested model, or **Run model** for an installed tag. Confirm downloads in Suite. Ollama fetches weights from its registry and manages them outside Suite; other profiles and applications can use them. **Stop** interrupts the active request. A retry can reuse partially downloaded files. Starting Ollama requires confirmation and leaves the loopback service running after closing Suite.
3. Suite loads the model without sending a chat and checks the running context. Confirm the model with **Save & use**. If it cannot load, check free memory, try a smaller model, or update Ollama and set its context to at least 64K. The optional library uses `127.0.0.1:11434` only. No model or inference server is bundled with the app.

Click the profile name in Chat or open **Settings → New profile**. Use a lowercase name such as `work` or `personal-2`. Opening a profile starts a separate window and selects it for the next launch, without changing existing windows. Each named profile lives under `~/.devtonic/accounts/` with its own defaults, Agent credential store and usage. A new profile starts with the wizard. Keep this folder private; `auth.json` can contain usable credentials. Uninstalling the app does not delete these files.

## Desktop workspace

Choose **New project** next to the folder button or from **Ctrl+K**. Enter a folder name, then choose its parent directory. Suite creates a new folder with `devtonic.config.json` at its root and opens it. Mission starts with Plan, Build, Verify and Ship. Progress starts empty. Suite won't reuse an existing folder.

For an existing project, choose **Open folder**. If there's no config, choose **Scan project** to preview phases, tasks and project details from local files. Review the suggestions, then choose **Create project config**. The scan doesn't run your code or call a model. Cancel leaves the folder alone. You can also create a starter config without scanning, dismiss the offer, or scan again from **Mission**. A repeat scan offers additions, not replacements for your edits or completed work.

[See New project, the scan preview and the resulting Mission](docs/images/project-setup.png)

Drag a tab or sidebar tool onto the edge of a pane to split it, or drop in the middle to group tabs. Use the dotted handle to move an entire pane. The corner arrows maximize and restore it. **Ctrl+K** → **Reset workspace layout** restores the side-by-side view. Undo is available after moves. The bottom of the sidebar switches light/dark themes.

**Workspace** starts expanded; **Google** and **Project** start collapsed. Toggle any of the three headings or use its chevron in the compact sidebar. Suite remembers your choices. Hiding a group leaves its tabs open. **Ctrl+K** (⌘K on Mac) still finds every panel.

**Workspaces** remembers a folder only after you agree. The desktop reopens the last saved workspace on startup: layout, open file and cursor, recent paths, chat titles, selected models, recent messages and drafts. These are local copies in the Suite profile, not in the project or browser storage. Choose **Use temporarily** to skip saving this workspace. Save file edits yourself. Close the folder in every window before using **Forget** to remove its saved state.

Choose **+ New tab** (**Ctrl+Shift+T**) above the panes, then open a folder, create a project or pick a recent workspace. Up to eight projects can stay open per window. **Ctrl+Tab** and **Ctrl+Shift+Tab** cycle through them. **Ctrl+W** closes the current tab when another is open. Each tab keeps its editor, draft and running chat. Switch back to a tab marked **Review** to answer a pending request. Use **New window** (**Ctrl+Shift+N**) if you want a separate window.

![Logbook is active while a second project waits for review](docs/images/project-tabs.png)

Tabs and windows have separate chat histories, drafts, one-time approvals and layouts. Choose a numbered window under **Recent workspaces** to return to its saved session. If you open the same folder twice, both sessions share the files on disk. Reload or reconcile changes instead of overwriting them. Stopped or queued work does not restart. **Review saved context** lets you choose whether to include recent complete exchanges with your next prompt to the same model. Reopening alone never sends them.

Set your profile model with **Save as default** and your default reasoning effort in **Config → Agent**. In Chat choose **Pin to workspace** for a model, or pick an effort from the **Pin to workspace** group beside it. Each setting is independent. New chats in that tab inherit the workspace choices; other tabs keep theirs. Saved windows remember the pins when reopened, even for two windows of one folder. Temporary windows keep them only until you leave.

Choose **Use profile default for workspace** to unpin the model, or use the **Use profile default** group to unpin effort. A pinned **Default** effort lets the model choose even if the profile specifies a level. **Use for this chat** overrides the model just for one conversation until you choose **Follow workspace**. Switching models starts a fresh session without sending the previous transcript. Saved context and project permissions sit above the message box. **Full access** is a status, not part of your message. To change permissions, open **Settings**.

**Project access** is the default in a project chat. The selected model can search and read non-private files, create and edit project text, inspect Git status and diff metadata, check JavaScript syntax and receive checked output without repeated prompts. Check the folder and model before sending. **Chat only** disables project tools for that chat. For stricter review, enable **Config → Agent → Review routine tools** and save. Classic and one-time file reviews do not get these tools.

Commands that execute project code, show source lines (including `git diff --check`) or discard work still go through desktop review. Tests and builds can run arbitrary code as your OS user. Approve once, press **Esc** to decline, or use **Always allow** when offered. Rules are separate for file reads, worker status, edits, exact command arguments, output and saved context, for this folder, Suite profile, provider and actual model across windows and restarts. **Settings → Agent permissions → Forget rules** revokes saved rules. It does not disable automatic project access. Folders without reliable creation times require one-time decisions.

Switching to **Chat only** cancels any saved context selected for your next message. To include it, choose **Review saved context** again and approve the preview. This does not remove the visible transcript.

**Settings → Danger zone → Full access** lets every model with project tools in this tab start and change worker chains, run worker gates and take Git actions without another prompt. That includes commits, pushes, publishing to GitHub and merging pull requests. Desktop Chat and custom workers started here can also run arbitrary shell commands as you. Commands can use the network or damage files outside this project. Workers and reviews may incur charges.

Full access is off by default. Confirm once on the computer for a trusted project. It applies in the background, but not in other tabs or Chat only. Turn it off to restore prompts for subsequent requests. Changing folders or closing the tab also turns it off. It does not bypass file protections, version checks, output checks, required reviews or queue verification. GitHub account changes, Google actions and OS authorization remain separate.

### Skills & Tools

[Compare the sidebar before and after, with an example library](docs/images/learning.png)

Open **Workspace → Skills & Tools** in a trusted project and enable learning. It starts off. In the confirmation, check which folder and models can use your library. The setting covers project Chat and workers started on the computer, including saved queues. It does not enable learning in Chat only, Classic, file reviews or phone-initiated work.

- **Skills** are reusable instructions. Try “Save our release verification steps as a skill.” In a new chat ask to check the release. The model sees an index, can open the matching procedure and can patch it when a step changes.
- **Memory** is for durable facts, preferences and conventions. Try “Remember that this project uses pnpm, not npm.” Keep milestones in Progress instead. A short selection of relevant memories goes into each eligible request; the model can look up the rest.
- **Tools** are named commands. Try “Build a helper script for our bundle checks, run it, and save the successful command as a tool.” The agent must see a successful exit before registering the exact command. Project scripts stay in the project. Later workers can inspect the saved command and request it through the normal terminal rules. Saving does not run anything, grant shell access or verify that a script will stay unchanged.

Project entries are private to this folder and Suite profile, not committed to Git. **Global** entries are for reuse across folders within this profile. Turn on global sharing separately in each project that should use them. A model needs a separate desktop decision to save globally or change an entry you maintain. Workers can update their own project knowledge, not global or user-maintained entries.

Automatic review can make one extra billed request to the selected model after complex work or feedback. It can save a project skill or memory or improve an existing one. It cannot run tools. Turn review off to keep the library and manual learning without the extra request. Inspect, edit, disable or delete entries in the panel. Disabling learning stops future access without deleting your notes. Already shared text cannot be recalled. The portable CLI memory presets in Config are separate.

### Run a build from desktop Chat

Ask for the command you normally use, for example `blood build --offline`, `make verify` or `cd client && npm run build`. Review the **entire** command on the computer. Choose **Run once**, **Always allow** for that exact text, or **Decline**. Full access skips this review. A saved command can run different code if a script, tool or environment changes.

Each command starts at the project root with your home directory and an executable search path that includes `~/.blood/bin`, `~/.local/bin` and `~/.cargo/bin`. Use `/bin/sh` syntax on Linux and macOS, or one `cmd.exe` command line on Windows. Shell startup files are not sourced. If an installed compiler isn't found, use its absolute path or add its directory to the desktop launch environment and reopen Suite. A missing tool or failed build is different from declining permission.

For administrator work on Linux or macOS, start a separate command with `sudo`. Suite uses `sudo -A` so the OS decides whether to ask for a password. Enter it only in the system dialog, never in Chat. Without a graphical askpass helper, use a system terminal for interactive authorization. Suite never starts as root on your behalf.

### Special commands and remote work

With **Allow project work**, phone Chat and phone-started workers can now request `make`, `make -k check`, `make -j2 test` or `make --version` on the computer. Saved project queues support the same commands. Use literal target names, `-k` and up to 32 parallel jobs. Use desktop Chat for variable assignments, other flags, subdirectories or shell pipelines. A failed build shows its exit code; **Unsupported command** means it never ran.

Make must be installed on the computer. Suite checks the first project-root `GNUmakefile`, `makefile` or `Makefile` in that order and shows the chosen file in the argument list. Review the command on the computer unless a matching rule or **Full access** applies. Recipes, includes and other programs can run arbitrary code as you. Make does not count as a queue gate.

Automatic Git status and diff summaries use an isolated view of a standalone local SHA-1 checkout. They ignore repository configuration and filters. Linked worktrees and unsupported repositories are refused rather than falling back to that configuration.

Two higher-impact commands have specific warnings: `npm ci` replaces dependencies and can run install scripts; `git restore -- path` discards unstaged changes to one existing file. Restore requires read and command consent. The path must also match a single regular file in the Git index, not a directory, link or unresolved conflict.

Phone work, phone-started workers and saved project queues retain a narrower command set, including `python -m unittest`, `pytest`, `node --test`, `npm test` and `npm run build`. Node accepts a single literal test or syntax target, e.g. `node --test scripts/chain/queue.test.mjs` or `node --check scripts/chain/queue.mjs`. Test files must have a test/spec name or live under `test` or `tests`. Suite also supports `node gui/test.js` and `node scripts/chain/queue.mjs` with `--list`, `--next` or `--ready 01-baseline` (substitute the actual stage ID). A saved-queue worker can check readiness only for its assigned stage. A successful readiness check does not advance the queue.

For Rust projects, request `cargo check`, `cargo build` or `cargo test`. A complete read of a workspace `Cargo.toml` also checks for literal member manifests, including package names hidden by the token filter. This reports presence, not file contents. For trusted projects on Linux and macOS, saved queues can request `bash scripts/setup-vendor.sh --check` and the diagnostic `bash scripts/gate.sh`. The latter does not promote a stage.

Desktop shell commands have 30 minutes. Verbose shell and phone Make builds keep running past 32 KiB of output, but only the exit status is returned. Restricted commands use a temporary home and a two-minute timeout. On Linux and macOS, restricted Make recipes also search the user tool directories listed above, not your shell profile. On Windows, restricted Make looks for `GnuWin32/bin/make.exe` or `Git/usr/bin/make.exe` under Program Files. For approved focused checks in a saved queue, Suite can report just the exit status when the output exceeds 32 KiB. Output above 1 MiB stops that check. Full gates may run for up to two hours. Use a separate terminal for interactive commands.

If a command finishes but its log contains private data, terminal colors or invalid text, Suite can share the confirmed exit status without sharing the log. Exit 0 means the process succeeded, not that Suite saw a particular test count. A timeout, an unresolved nonzero exit or a denied output request still stops the worker. Queue selectors and diagnostic gates still need their actual evidence.

[See the in-app permission review](docs/images/access.png)

### Background worker chains

Open a trusted folder, choose a connected model in Chat and enable project tools. Open **Workspace → Workers** below **Agents**, or find **Workers** with **Ctrl+K**. Opening the panel does not start a chain.

By default, Suite asks you to confirm each launch, live change, full gate and Git action. With **Full access**, **Review chain** and **Review saved queue** become **Start chain** and **Start saved queue**. These buttons and eligible requests from Chat take effect immediately. Keep this tab open for the worker to use its permissions. A worker can keep running after you close it, but cannot get new approvals from a closed tab.

[Compare the Workers buttons and Git status with Full access enabled](docs/images/full-access.png)

**Current chain** stays visible above older reports. Choose **View current chain** to return to the live stage and its controls. A launch message in Chat follows its own run, not the most recent attempt. **No active chain in this project** refers to this folder and Suite profile, not unrelated background processes. **Status unavailable** means Suite could not check.

[Compare the old and new Workers views with a failed report selected](docs/images/worker-history.png)

With **Project access**, desktop Chat can check this project’s recent run IDs, status, stage counts, available controls and whether the saved queue script exists. This doesn’t send stage instructions or reports. With **Review routine tools** on, an existing file-read rule doesn’t cover worker status. If a different run starts or finishes after Chat checks, ask it to check again before launching more work.

**Change a running chain.** Open the current run in Workers or ask Chat, for example, “Add an empty-input test to the current stage” or “Use pnpm for all remaining stages.” Check the run, stage and exact change before sending. The worker reads updates between tool batches and before handoff, within the same limits. Queued does not mean completed. Already issued commands aren’t undone. When a stage stops accepting input, target a later stage instead. You can replace a future custom stage, including the next stage while paused, but not a saved queue assignment. New desktop launches support this; phone launches and older processes don’t.

**A branch and PR per stage.** Start with a clean primary checkout on `main` matching `origin/main`, a GitHub `origin`, Git identity, GitHub CLI sign-in and working checks. Choose the PR workflow when starting a chain or enable it for the next unstarted stage. Full access does not select this option for you. If an earlier stage left edits, [create a recovery branch](#git-and-pull-requests) and integrate them first. Suite checks `main`, creates a feature branch, commits, pushes and opens a PR. The model reviews the diff in a fresh session without tools. The worker can make one correction pass and submit the result for another review. Reviews and additional worker turns may incur charges.

For a saved queue, keep `docs/chain/status/*.md.gate` untracked and ignored in `.gitignore`. Verify and integrate any existing report awaiting its gate before requesting a managed chain. Suite checks this before creating the branch. It never stages gate receipts or lets a worker change them. The selector must still confirm the stage after a wait, a correction and a merge.

If the PR is waiting, resolve outstanding checks, discussions and required reviews on GitHub, then recheck in Workers. Rechecking is not a merge override. Suite verifies the PR again before a squash merge and verifies updated `main` before continuing. Saved queue gates still apply. An unsafe, inconsistent or unverified result stops advancement. Check the actual branch and PR before retrying; stopping the chain does not roll back a commit, push or merge.

![Workspace before and after folding Google and Project, with the Workers tab open](docs/images/workers-sidebar.png)

- **Custom stages**: enter a goal and check for each stage. Choose **Add stage** to add another, then **Review chain**. Each stage starts a fresh session with its own instructions and the previous public handoff, not your chat. You can enter 1–32 stages, up to 4,000 characters each and 100 KB total. A missing handoff, blocked result or unresolved tool failure stops the chain. Completion is model-reported.
- **Review saved queue**: approve a trusted project’s `scripts/chain/queue.mjs` selector. Its `--list` starts with `N/M gated` followed by ordered `state  01-id: Title` lines. Its `--next` must contain one matching `## 01-id: Title` assignment. Suite assigns a blocked stage for repair instead of skipping it. A ready report goes straight to verification, without paying for another worker turn.

Chat and workers omit sensitive values without adding automatic credential notices. A private filename encountered during a custom stage does not stop the chain or grant access to the file. A worker can read a preview of ordinary source with a sensitive assignment omitted, but cannot edit from that preview. Common method calls and environment lookups are code, not stored keys.

A missing optional file or unavailable preview need not stop a custom stage. Some files still can’t be shared, and a hidden path doesn’t mean the file is missing. A saved-queue worker can use other permitted evidence for an unavailable lookup, then save its own stage report and request verification. If a required input is missing, the worker must report the blocker instead.

Each custom worker and each saved stage with an assigned report has separate limits: 256 reads, listings and searches, 100 file edits or writes, and 100 commands. A long inventory cannot use up the calls needed to update files or run final checks. Workers get warnings as they approach each limit. **Config → Max turns per message** separately limits model rounds per stage, including the final handoff. Suite never retries a billable stage automatically.

**When a check fails**, Suite asks the worker to fix it or explain what failed, what was saved and what you can do next. If the first handoff still needs attention, Suite can ask once more in the same session, using up to four remaining model rounds. This can use billable tokens. It doesn’t restart the chain or automatically run a command.

If a custom worker thinks a prerequisite is missing, the agent can look for fresh evidence in approved files, such as `HANDOFF.md`. A directory listing or another claim of success isn’t enough. If the handoff says the work is done but the checklist still shows work in progress, Suite can ask the agent to reconcile it without repeating project actions. It does not mark every item complete automatically. A missing required input still stops the chain with a reason.

An error from a compiler is not a declined permission. For example, if a reserved identifier prevents Blood from loading a test, the worker can rename it and verify the fix in the same stage. A later passing run of the same check counts. A clean workspace test run can also resolve a load error that occurred before any tests ran. It does not clear a failed assertion or an unrelated failure. A worker can also correct an unsupported option on a local dependency map or use `list_files` after trying to read a folder.

Failed edits, timeouts and declined approvals still block completion. For disposable gates, make sure `docs/chain/status` exists and is not a link. A report alone never advances the queue.

**Recover a failed or interrupted chain.** Open the report for the run you want. If a newer attempt never completed a stage, **Previous progress** links to an earlier unfinished run; check its ID. Choose **Draft recovery in Chat** and review the request before sending it. The agent can check the run counts, compare the project plan and handoff with the files and tests, mark verified work done in Progress, and propose just the unfinished stages. If the original instructions are missing, supply them rather than guessing from shortened titles. This never changes the old report. A new launch uses this tab’s current permissions.

For the latest desktop custom chain, **Review remaining stages** copies the first unfinished stage and the ones after it into a new draft. Nothing runs yet. Check the files already changed, edit the first goal to cover only unfinished work and add any needed context. The previous chain’s handoff is not sent. Save open editor changes, then choose **Review chain** or, with Full access, **Start chain**.

Keep the original project tab, chat and model available. The original custom instructions live only in memory. Live edits are held in the private worker record during the run and removed when it ends. For edited or PR-managed chains, older reports, a restart or a phone launch, review the work and enter the remaining stages manually rather than reusing a stale draft. Use **Review saved queue** only for a project with `scripts/chain/queue.mjs`. A missing selector won’t replace an earlier report with a failed launch. Custom chains don’t need that script.

[Example: a three-stage report and a draft with just the two unfinished stages](docs/images/worker-recovery.png)

When the selector reports **needs gate** or **needs recheck**, Suite checks `--ready ID` before running `bash scripts/gate.sh --repair ID` on Linux and macOS. Only the coordinator chooses that ID. Full access skips **Run full gate once**, not the gate itself. On success, the selector must confirm exactly one new passed stage. No legacy dispatcher, manual receipt or automatic retry. If the gate is declined or unavailable, run it externally in a safe checkout and choose **Recheck gate**. A failed gate stops the run: repair the cause and start the saved queue again.

**Protect existing data.** A checkout with `.devnet*` or `scripts/devnet.sh` uses a disposable Git copy with current tracked and non-ignored source files, a temporary home, the existing vendor link and installed tools. It requires a conventional Git index and the `docs/chain/status/repair-ID.md.gate` protocol. Only the gate-produced receipt is imported, after a successful exit, matching readiness and unchanged inputs. Other gates run in the selected checkout. An in-place gate must publish its receipt atomically only after all checks succeed: a future launch trusts the selector’s recorded passes. Neither mode is a sandbox. Inspect the scripts, vendor target and test ports before approving. Do not run a second gate or use live services for testing.

You can also ask a tool-capable model in desktop Chat to start a chain. Launching allows project reads and may incur model charges. Edits, commands, Git actions and sharing output use the originating tab’s permissions.

One chain can run per project and profile. Use **Workers** to see progress, pause after the current stage, resume or **Stop chain**. A pause or gate wait expires after 24 hours. Chat’s Stop is separate. Stopping does not undo changes. The original chat receives the outcome if retained. The profile keeps up to 12 recent reports per folder, including temporary workspaces. Reopening a project never launches, retries or resumes a worker.

Finish or stop running chains before saving Config, replacing a connection or changing the profile default, even from another window. You can still pin the model or effort for subsequent chats. A running chain keeps the model and reasoning effort it had at launch.

### Link a phone (developer preview)

On Android, use the [Android companion guide](mobile/README.md#install-the-android-preview). For the web app, open your relay's HTTPS homepage in Chrome and choose **Open phone app → ⋮ → Add to Home screen**. Native testing APKs are separate from desktop updates.

Need a relay address? In **Settings → Mobile companion → Create your own relay**, choose [Render, Koyeb or Railway](relay/README.md#deploy-with-a-provider). Sign in on the provider's site and review its pricing. Open the deployed service's public HTTPS URL and choose **Copy relay address**. The root Dockerfile builds the relay and the phone web app, not the desktop.

On iPhone, open **that same URL** in Safari, tap **Open phone app**, then **Share → Add to Home Screen → Add**. Launch it from the new icon before pairing. Only install from a host you control and trust. This is a Home Screen web app, not a TestFlight download. See [native builds and other install options](mobile/README.md).

Open a remembered workspace on the computer and select **Settings → Mobile companion → Link a phone**. In the side panel, enter your [secure WebSocket relay](relay/README.md) origin. Scan the temporary QR in the companion. Compare all six digits and select **Codes match · Link phone** on the computer only if they match. No permanent relay is bundled. Never share the QR or a screenshot of it. Full access is not required. If the controls are unavailable, follow the message beside them to finish a turn, queue, review or save first.

While comparing codes, choose either or both of these options on the computer. Both start off. To add them to an existing link, update both apps, copy unsent drafts, unlink and pair again.

- **Share open workspaces** adds a switcher to the phone menu. It finds open, remembered windows in the same profile, including windows opened later. Your phone permissions apply to all of them. Keep the originally linked window open. Temporary projects and other profiles are not shared.
- **Allow project work** puts every phone message in project mode and adds **New worker** in Workers. If the desktop blocks project tools, the phone keeps your draft and shows why it can’t send. Use **New worker** for a background prompt, add stages for a chain, or select **Project queue** to run a trusted saved queue. Review the workspace, chat, model and request before confirming on the phone. There is no second launch prompt on the computer. Workers can read project files. Desktop permissions, including saved rules and Full access, apply. Requests for additional permissions must be answered on the computer. Work can incur charges and continue after disconnection.

Open the top-left menu to switch views. **Workers** shows recent chains, stages completed and the current stage’s checklist counts when available. To see what each stage is doing, choose **Settings → Mobile companion → Share worker titles** on the linked computer. This can share a short prompt and the current checklist item. It applies to all workspaces shared with this phone until you hide titles, close the linked tab or change its project. Switching between open tabs does not end the link. No new pairing is needed to toggle titles.

If a model asks to start a chain in desktop Chat, you can use **Stop turn** on the phone to cancel the pending request, even when another project tab is open. Only the computer can approve that request. Once the chain starts, use **Workers → Stop chain** instead. You can also pause after a stage, resume or recheck an external gate.

**Tasks** separates the active checklist from saved project tasks. You can also start a chat, switch conversations and read Mission. Links without **Allow project work** remain **Chat only**, even with Full access. The phone has no editor, direct shell, raw configuration, mailbox or tool approval controls.

**Pair once.** Closing the phone app, restarting Suite or changing the originally linked window’s project pauses the connection. Reopen that saved window under the same profile to reconnect automatically. Keep the computer awake and use a stable relay address. Choose **Unlink phone** in Settings to revoke access. If one device is offline, remove the pairing on both. Forgetting a workspace also removes its saved links. Stop active work separately; unlinking does not cancel it.

![Mobile companion settings showing a linked phone and the Unlink phone button](docs/images/phone-linked.png)

### Desktop tools

**Gmail** and **Google Calendar** share a separate Google sign-in for the current Suite profile. See [Google setup and permissions](docs/google-workspace.md). Sending an email or creating an event requires confirmation in Suite. Neither panel makes your account available to the model.

**Chat** follows new replies, activity and worker reports as they grow. Scroll up to pause, then choose **Latest** or scroll to the bottom to follow again. A new turn resumes following. Each chat keeps its own draft and conversation. Search open chats by title or rename one in the header. Use the pencil and arrows to edit and reorder waiting prompts. The original stays queued until you save. If the queue changes first, your edit stays in its chat for copying rather than changing a different prompt. **Agents** shows this turn's route, elapsed time, wait state and queue count. **Progress** is a separate, explicitly saved project checklist.

**Tasks** (F9) shows the current turn’s checklist and separate worker checklists for the most recent chain. The chat list resets on the next turn. Add unfinished chat items to Notes to keep working on them. In **Workers**, select a run and expand a stage to revisit its checklist. A list appears only when that worker reports tasks. A task marked complete isn't proof the project gate passed.

**Secrets** lists variable names on request. A model can request a name, never a value. Confirm the project and enter the value only in Suite’s masked field. Writes to `.env` or `.env.local` require verified private permissions (Linux only); restart your own server as needed. No value goes back to Chat. Resume a paused queue explicitly.

**Config** controls the current profile's chat settings, personalities, planning and display. **Auto** is off until enabled for a provider. Set tier model IDs you can access; check the preview in Chat. A model change starts a fresh model context, even though earlier messages stay visible. Portable presets are for copying into another client: they don't enable CLI tools, memory, voice or integrations here. **Settings** also controls scale, editor preferences, Git refresh while Chat works, and Map search depth.

**Mission** reads the selected folder's `devtonic.config.json`. Save phases in Mission, tasks in Progress and Markdown in Notes. Explore architecture layers and feature flows; select a file reference to jump to Code. **Add summary to draft** includes just the saved active phase and up to six open tasks. Without a shared file, Notes is a temporary scratchpad. **Create shared config** copies saved Suite tasks; for an older `.hermes/mission.json`, use **Copy legacy config** instead. Originals stay in place. Nothing migrates on open.

![Mission shows the active phase alongside the same project's saved Progress checklist in light mode](docs/images/mission.png)

**History → Link Electron history** asks once per Suite profile. Open the same local folder to list saved conversations, last active first. Use Refresh to pick up more messages, or Disconnect to stop reading them. This is read-only, not a session transfer. Chats without a matching project path, tool records and detected private data are excluded. Search covers loaded messages. **Add to draft** copies one visible message to Chat for review; nothing is sent automatically. No sign-ins are imported.

**Map** starts with the selected folder. Press `/` to search loaded names, use **Search subfolders** to look deeper, select a node to focus or press Esc to return. **Open in Code** respects unsaved-file checks. **Notes** has a Markdown toolbar and split preview. Links ask before opening outside Suite.

**Browser** (F10) opens HTTP(S) sites and running local servers inside its dock pane. Enter an address or choose a local port. Switching tabs hides the page without reloading it. **End preview** clears its site data and returns to the address shortcuts. Closing Browser or changing projects also ends the session. Pages have no workspace bridge. Browser doesn't start servers. Use the external arrow for sign-in or downloads in the system browser. If the system cannot create an isolated view, the page stays closed.

### Git and pull requests

Open the repository root and choose **Workspace → Git** or press **F8**. Install Git on your system path and configure your commit name and email. Suite supports primary SHA-1 checkouts with their own `.git` directory, including those with other registered worktrees. Open the primary folder, not a linked worktree with a `.git` file. A branch reserved by another worktree is unavailable here. You can also initialize Git in a folder without a repository. Configure an `origin` with Git before syncing.

**Recover uncommitted work.** Save the editor and ask desktop Chat, “Create a local recovery branch called `recovery/my-work` at the current HEAD, keep my changes and verify Git status.” Or choose **Branches → Create from HEAD**. Confirm the source and new name. Staged changes stay staged, including partially staged files. Unstaged, untracked and ignored files stay in place. Nothing is stashed, committed or pushed. The branch points at the same commit; review and commit the changes separately to save them in history.

[Compare the old refusal and the recovered working tree](docs/images/branch-recovery.png)

Chat normally checks `main` and the new branch name against `origin`. Local recovery (`git_create_branch` with `localOnly: true`) also works offline, from another branch or a detached HEAD. It does not check whether the name exists remotely. Review the destination before pushing. For managed delivery, finish integrating the recovery branch and return to clean, up-to-date `main` before resuming.

With **Full access** and project tools on, Git actions in Chat, Workers and the Git panel run without confirmation. Check your destination and account before requesting a push, publication or merge. The Git panel shows **Full access** when this applies. Signing in, switching accounts and signing out still require confirmation.

In a new project-enabled Chat message you can ask Suite to initialize `main`, create or update the root `.gitignore`, stage named files and make the first commit. This works from a linked phone with **Allow project work** too. For a new private GitHub repository, explicitly provide the owner and repository name. Sign in with GitHub CLI first. Suite checks the initial commit and verifies the remote after publishing. Workers and queued follow-ups do not receive these setup tools.

For an existing repository, ask desktop Chat to create or switch a branch, fast-forward `main`, push a feature branch, open a GitHub PR, review its diff or check its status. To merge, ask explicitly. Even with Full access, Suite needs a review of that exact PR and commit pair in this turn, passing checks and required approvals. GitHub permissions still come from the signed-in account, not a skill or a saved command.

1. Select a staged, unstaged or untracked path to see the saved diff. Refresh after editing outside Suite. Large, private, linked and unsupported items may be omitted; check full status in Git when a comparison is incomplete.
2. Use **+** or **−** on a file, or stage and unstage visible files together. Review the staged list and type a commit message before committing. A commit includes **only the index**, not all your edits. Finish active work and save the editor before making changes in Git. Local commits do not run hooks or sign commits; use your normal Git client if your project requires either.
3. Switching to an **existing** branch requires a clean checkout. If you have detached commits that aren't on a local branch, use **Create from HEAD** first. **Fetch** updates local knowledge of `origin` without changing your files. **Push** publishes the current branch. **Pull** fast-forwards a clean checkout. **Sync** pulls, then pushes. Resolve divergence in a terminal; Suite doesn't automatically rebase, force push or delete a branch.
4. For a GitHub repository, install [GitHub CLI](https://cli.github.com/) (`gh`). Sign in through the browser, switch accounts or sign out from Git. Git's transport credentials are separate. Push your branch before opening a pull request. Choose a base, review the title and description, then create a draft or open PR. Review the exact PR and head commit before confirming a squash merge.

Staging respects repository line-ending rules, including `-text` in `.gitattributes`. Chat and managed workers use the repository’s `core.autocrlf` setting when fast-forwarding `main`, not a machine-wide default. They don’t change your Git settings. If a clean Windows checkout appears modified in Suite, check your repository’s line-ending rules before starting a chain. Use your normal Git client for custom filters such as Git LFS, encoding conversions, `ident`, external attribute files, large branch changes, or switching between a file and a directory at the same path. Suite doesn't load your global Git configuration for local file conversions.

If a refresh fails or the repository, branch, origin or GitHub account changes, check **Unsent drafts**. Copy the text you need or discard each draft separately. These drafts stay in memory in this workspace, not on disk. A replacement checkout cannot submit a previous checkout's drafts, even if the branch and host look identical.

AI drafting is optional. Choose a specific connected model in a project-enabled chat. Suite sends branch names, commit subjects and file statistics to that model. With Full access this skips the preview and may incur charges. Drafting doesn't publish anything; review the result and add your actual test results.

**Review changes** on a chat reply or worker report opens a saved comparison for that run. Other edits made during the same interval may appear. A missing comparison never falls back to the current checkout. Choose **Working tree** or press **F8** for current changes. Use **F6** for individual verified file saves. Temporary chats retain up to 16 comparisons in memory. Saved chats and worker runs share a limit of 64 recent comparisons in the local profile.

**Terminal** opens a separate system window in the selected folder after you confirm the path. It does not send a command. **Ctrl+K → Reveal project in file manager** opens the same folder. Use only projects you trust; your own shell may have startup hooks.

## Setup from source (Classic)

Use the [native build instructions](docs/packaging.md#build-locally) for the Desktop-style UI. A Python wheel or `python -m devtonic_suite` runs Classic. Set `DEVTONIC_SUITE_CLASSIC=1` to use Classic from a native installer without uninstalling anything.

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

1. Choose **Agent setup** or press **F1** for the local guide. If the adapter is missing, check that Suite and the matching Agent fork are installed together. Classic uses the same isolated Suite profile. Use the standard installer's first-launch wizard to configure the account; the Classic guide does not sign you in.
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
| F1 / F2 | Help / Code. Classic also supports Shift+F2 for a separate editor. |
| Ctrl+P | Quick Open by partial relative path, ignoring case. |
| Ctrl+Shift+O | Recent files in the current project (desktop editor only). |
| Ctrl+G | Go to line or `line:column` (desktop editor). |
| Alt+Z | Toggle line wrapping without changing the file (desktop editor). |
| Ctrl+Shift+F | Search the saved text of project files for a literal, case-sensitive phrase. |
| F4 / F5 / F6 | Profile usage, project progress, file review. |
| F7 | Agent activity: bundled revision, current turn, elapsed time, Stop, queue and Resume. |
| F8 | Open the Git working tree (desktop). |
| F9 / F10 | Current tasks / Browser (desktop). |
| Ctrl+, | Agent Config (desktop). |
| Ctrl+backtick | Open the project in the system terminal (desktop). |

The Agent panel reports this chat's work, not other processes. It never lists private drafts or review payloads. A detected adapter does not imply working provider access.

## Files & editor

1. Choose a trusted **local project folder**, then **Code** (**F2**). Drag the divider to resize or maximize a pane for a narrow window. Browsing, finding and saving never add file contents to prompts or the transcript.
2. Expand a directory and click a file to open it. **Refresh** updates the list, not the current buffer. Suite checks at most the first 500 entries of one folder at a time and reports truncation.
3. Use **Ctrl+F** (**⌘+F** on Mac) for search in the open file. **F3** goes to the next match and wraps.
4. A dot marks unsaved edits. Choose **Save** (**Ctrl+S** or **⌘+S**) to write. There's no autosave. Opening another file, reloading, changing projects or closing asks before discarding edits. Choose **Cancel** to keep editing or save first. **New chat** leaves the editor alone.
5. Save checks for outside changes, including a replacement or deletion. On a conflict, the editor keeps your buffer. Copy edits you want to keep, then choose **Reload** to read the disk version. There is no forced overwrite, automatic merge or background watcher.

Use **Search** or **Quick Open**, enter a query and press Enter. Open a result to jump to the matching line. Searches are local and on demand: no index, no unsaved changes and no network traffic. They skip generated folders and stop at 200 results, 2,000 files, 200 folders, 12 levels or 32 MiB of normalized text. Partial results are labeled. Changing or clearing the query retires old results.

In the desktop editor, click a breadcrumb to reveal that folder or file in the tree. **Recent files** remembers up to ten paths per workspace, not file contents. Reopening still checks for unsaved changes and review locks.

The language beside the cursor position is detected from the file name and, for unknown paths, the first part of the file. Type to see local suggestions from the language and nearby identifiers. Use ↑/↓ to select, **Tab** to accept, **Escape** to dismiss or **Ctrl+Space** to request suggestions. Without a selected suggestion, Tab indents. No model or network is needed.

Click an error marker for details or the error count to jump to the next problem. Checks cover strict JSON and parser-detected syntax errors in JavaScript/JSX, TypeScript/TSX, Python, Rust, C++, CSS, HTML, XML/SVG and SQL. They don't run code, resolve imports or check types. Some detected languages and dialects have no syntax checks. Hover the language name to see whether checks are enabled.

This preview edits one existing UTF-8 text file at a time, up to **256 KiB** including the optional BOM. It preserves a consistent LF, CRLF or CR convention and does not add a final newline. It refuses binary data, mixed endings and other encodings. Use a dedicated editor for files with special permissions or metadata.

Suite refuses home and system roots, links, hidden entries, common secret, key and profile paths, and recognizable credential text. These checks can miss disguised secrets or exclude ordinary files. Use only trusted projects without sensitive data. See [file boundaries and save limits](ARCHITECTURE.md#local-files).

## Review files (F6)

A file review is a **separate, one-time message**, not permission to browse, run commands or apply changes. Use a trusted project and a provider you trust with the entire selection. The provider may retain the message.

1. Finish chat and clear the queue. Set the provider and model, then write a draft in chat **without pressing Enter**. Open a saved text file in **Code** (F2). Press **F6** from chat or the editor and choose **Add open file**. Repeat for other files, or select one and choose **Remove**. Browsing and opening files never add them automatically.
2. Choose **Preview prompt**. Check the provider and model, instructions, your draft, every relative path and the full file text. This is the message Suite gives Agent, not a preview of the provider's internal request. Agent controls the endpoint. If anything is sensitive or unexpected, **Cancel**. Otherwise check **I checked the full contents and destination**, then **Send once**. Suite checks the saved versions again. A changed file needs a fresh review. File reviews can't be queued or retried with **Retry**.
3. Treat the answer as untrusted. Select a proposal, then **Show diff**. **Reject** drops just that change. **Accept & save** writes just that file, checks the result and updates a matching clean editor. A conflict or a failed verification isn't a successful save: check the file on disk. There is no force option. Malformed or unsafe responses are discarded in full.
4. **Cancel** or **Esc** in Review drops remaining proposals or stops an active review. Closing Review also discards pending decisions. This cannot recall a sent request or undo earlier approvals. Once a save begins, wait for verification. Resolve or cancel the review before sending another chat message.
5. Under **Verified saves**, choose the turn and file. **Saved diff** compares the file as sent with the verified result, including if you already had local changes before sending. **Compare now** compares that result with the current file on disk. Neither uses Git HEAD, the index or unsaved editor text. The last 20 verified file changes stay in that chat's memory, even if you close Review. Closing that chat, changing projects or exiting clears them.

Use up to four files, each up to 32 KiB of normalized UTF-8 text and 1,024 line breaks, and an 8 KiB draft. The editor guards still apply. No Progress files, new paths, deletes or renames. Secret filters are extra checks, not a guarantee. **Accept & save is Linux-only** in this preview and refuses files with extended attributes or ACLs. Other platforms can preview and reject, not apply. See [review limits](ARCHITECTURE.md#confirmed-file-review).

## Project progress (F5)

Choose **Open folder** → **Progress**. This is the project's backlog, not a plan for the current prompt. A new conversation leaves it alone. With **Project access**, Suite asks desktop Chat to read the tracker before building, add and rename tasks and phases as scope changes, reopen regressions and mark verified work complete. Removing an entry requires confirmation on this computer. Mission and Progress follow saved changes while work is running. Unsaved drafts stay in place.

Tracker tools don't share Notes or the raw config. Choose **Chat only** to disable tools, or enable **Config → Agent → Review routine tools** to ask first. Live checklists in **Tasks** aren't copied into Progress.

- Enter a title and press **Enter** to add it. Toggle the checkbox to change completion. Use the pencil to edit the title. **Remove** asks first.
- Choose **Original order**, **Unfinished first** or **Completed first**. **Hide completed** removes a finished item from view immediately. Neither control changes the file order. The completed count includes hidden items.
- **Save** (**Ctrl+S** or **⌘+S**) writes the file shown in Progress. The desktop prefers `todos` in `devtonic.config.json` and creates that config on the first save in a folder without a tracker. An existing Suite-only backlog stays separate until you choose to copy it. When both files exist, **Open Suite-only tasks** switches to `devtonic-progress.json`. Classic uses the separate file. Manual edits aren't autosaved. Review the file before sharing it.
- Closing, switching projects or choosing **Reload** prompts before discarding work. If the file was changed, created or deleted elsewhere, Save refuses to overwrite it. Keep a copy of your edits before reloading. Unknown formats cannot be edited from Progress.

Use up to 1,000 single-line titles of 240 characters each (4,096 in shared config), within the editor's 256 KiB file and privacy limits. First save needs a local filesystem with hard-link support. See [file safety](ARCHITECTURE.md#project-progress).

## Profile usage (F4)

1. After a Chat or Review turn, open **Usage** and choose **Load usage**. Suite saves reported counters in the selected profile's `usage.db`, not in your project. This covers **all projects in that profile**. No prompts, replies, credentials or paths are stored in this database. It does not import old Hermes usage. A fresh profile may have no database until its first measured turn.
2. Compare **Today** or the last **7**, **14** or **30** local calendar days. Select a model for fresh input, output, cache reads and cache writes. **By day** groups by local turn completion date. **Refresh** takes another snapshot; switching ranges does not. *Unavailable* is a read problem, not an empty report. `—` indicates a missing count or inapplicable amount; `+` marks an incomplete count.
3. Optional: **Find prices** downloads the public [models.dev catalog](https://models.dev/api.json) without signing in. Suite matches provider and model IDs locally. It sends no IDs, prompts, usage or profile information. These are current base rates, not historical prices, account discounts or tiered rates. A failed or unmatched lookup keeps previous prices.
4. To override a listed price, enter **USD per million tokens**, not token counts, then choose **Apply rates**. For example, enter `0.40` for a cache read price of $0.40 per million. Manual prices must be between $0 and $10,000 per million. Blank uses the listed rate; `0` means free. **Reset manual rates** clears the selected model’s overrides in the desktop. Recorded amounts take priority. **Unknown** is not free; **partial** totals omit unknowns. `≈` marks an estimate, not an invoice.
5. Subscription **API equivalent** is for comparison only. It never contributes to cost or alerts. **Set alerts** checks the known cost for today, including estimates. Alerts only display a message; they don't stop calls. Zero or blank disables a threshold. Prices, overrides and alerts last only until the Usage window closes.

## Chat controls

- Press **Enter** to send, or **Shift+Enter** for a new line. While a turn is running, **Enter** or **Queue** adds a follow-up. Prompts run in order. Remove any pending prompt before it starts.
- The header shows the current prompt, whether Suite is opening the session or waiting for a reply, and elapsed minutes and seconds. There is no animated progress bar or completion estimate. Pending prompts stay in the queue until they start. Replies appear in the transcript.
- **Interrupt & send** (**Ctrl+Enter**, or **⌘+Enter** on Mac) stops the current turn and puts your new prompt ahead of earlier follow-ups. It waits for the current turn to end. It cannot undo actions already taken.
- **Stop** or **Esc** waits for the turn to exit and discards its late reply. Stop and errors leave follow-ups paused. Use **Resume queue** to continue. Queued prompts stay in memory. The project, provider and model stay locked while running or queued. Closing discards unsent prompts.
- **Retry** sends the same ordinary chat prompt again after an error or ordinary stop. It can incur another charge. It leaves your draft and any paused follow-ups alone. Starting another prompt, editing the route or resetting the conversation clears the retry. If cancellation itself fails, Suite waits for the turn to finish, discards its reply and does not offer a one-click retry.
- **New chat** opens a separate conversation. Keep up to eight chats per workspace. Retries, review answers (F6) and verified saves stay in memory only. Finish a turn, clear the queue and resolve any review before switching. **Close chat** discards just that chat. It does not erase provider or runtime records.
- **Open folder** switches to the other project's own chats. Changing a provider or model starts a new Agent session on the next turn. Suite blocks common credential patterns in the composer before queueing, interrupting or sending; never rely on this to identify every secret.

## Design and roadmap

`devtonic_suite/desktop.py` hosts the offline UI. `studio.py` routes requests to Python controllers. `app.py` owns the Classic Tk window. Both use `workspace.py` to bind one project, model and provider to one session. The Agent runs on a background thread. Provider errors are not copied verbatim into the transcript. Tests do not spend provider credits.

See the [architecture](ARCHITECTURE.md) and [roadmap](ROADMAP.md) for the integration and installer checks. Manual editing does not enable agent tools. Chat requires the fork's `devtonic.session` module; a checkout without that adapter can still run the UI tests below.

## Tests and contributions

Run the GUI tests from the `devtonic-suite` checkout. They need Python 3.11–3.14 with Tk, but no provider account. `python -m tkinter` should open a sample window. Some Linux distributions package Tk separately as `python3-tk`.

```sh
python -m unittest discover -s tests -v
```

The Tk tests use a shared interpreter and hidden windows when a display is available. Tests use disposable projects and SQLite profiles, an injected session and a mock public catalog. On a headless Linux host use `xvfb-run -a`; on Mac or Windows set `SUITE_TEST_GUI=1` to enable GUI tests. See [Contributing](CONTRIBUTING.md) for PRs, [Issues](https://github.com/devtonic0/devtonic-suite/issues/new/choose) for tickets, and [Security](SECURITY.md) for private reports.

[MIT license](LICENSE) · [Desktop](https://github.com/devtonic0/devtonic-electron) · [Web](https://github.com/devtonic0/devtonic-web) · [Agent](https://github.com/devtonic0/devtonic-agent)
