# Native Suite roadmap

The first milestone is an installable developer preview. A working chat window alone is not parity with Desktop. Keep [Electron](https://github.com/devtonic0/devtonic-electron) available while these workflows are brought over.

## Installable preview

- [x] Native project picker, provider/model selection, serialized background turns and a queue with remove, interrupt, pause and resume.
- [x] Verify a two-turn conversation against the packaged in-process [Agent adapter](https://github.com/devtonic0/devtonic-agent) without a CLI or external daemon. The Linux installed-copy test also checks Stop, a follow-up and a project change with a loopback provider.
- [x] Build and launch the [native installers](docs/packaging.md) from clean runners: Linux x64 DEB, Windows x64 Setup and macOS arm64 DMG. Each [installed copy](https://github.com/devtonic0/devtonic-suite/actions/runs/52141265896) passed the bundled runtime smoke before artifact upload. These previews are unsigned.
- [x] Provide first-run provider discovery and a safe handoff for unconfigured profiles. Keep credentials out of the prompt and logs.
  - The desktop wizard supports offline use, local models, a native API key prompt and separate ChatGPT / Codex sign-in. Searchable model IDs combine offline suggestions with public and account-specific discovery. The installed probe sets up a disposable local profile; it does not verify live accounts.
- [x] Recommend local models from machine resources, confirm Ollama downloads, show progress and load a model before saving the route.

## Workspace

- [x] Bring the Desktop sidebar, dock, light/dark themes, pane movement, command finder and CodeMirror editor to the native system webview. Keep the Tk fallback for Classic users.

- [x] Show running and queued work with meaningful, accessible progress, explicit wait states and a separate final reply.
  - F7 shows live activity, elapsed time, route and queue. The installed probe holds a turn, edits and moves waiting messages, removes them, checks the reply and restores drafts by chat. No remote worker or tool-event stream yet.
- [x] Add keyboard panel navigation, a collapsible sidebar, a resizable chat/editor split and independent chats with separate routes, drafts and sessions.
- [x] Restore remembered projects in independent desktop windows without resuming work or replaying prompts automatically.
- [x] Offer project tools with native prompts for reads, changes, commands and sharing command output. Keep Chat only and one-shot review available.
- [x] Add Gmail and Google Calendar panels with a separate profile sign-in and native action confirmations.
- [ ] Verify Google sign-in and read/write flows with an authorized live test account.
- [x] Add a project-scoped file browser, text editor and safe save/reload with external-change detection.
  - One UTF-8 file at a time, explicit save and discard guards. The desktop editor also has project-scoped recent files, reveal-by-path, go to line and word wrap.
- [x] Support explicit file sharing, review, rejection, cancellation and verified per-file saves in Suite without granting the agent tools.
  - Local preview: F6 uses one-shot text sessions. Linux Tk with injected sessions and disposable projects; approval writes require Linux permission checks. The installed Agent and provider integration remain separate gates.
- [x] Add opt-in profile usage and local pricing estimates, with subscription equivalents separate from spend.
  - Local preview: Linux Tk, synthetic SQLite profiles and a mock public catalog. No live account, bill or catalog verification.
- [x] Add project Progress with stable completed-item views and explicit, conflict-checked saves.
  - Local preview: Linux Tk and disposable project files. This backlog is independent of current-turn progress.
- [x] Add bounded, on-demand project text search and Quick Open, including fresh validation before jumping to a result.
- [x] Add a project map with search, focus, zoom and return, plus split Markdown notes.
- [x] Share Desktop project tasks, phases and notes, browse architecture and features, and link project-specific Electron chat history read-only.
- [x] Add profile Config, opt-in model tiers, current-turn checklists, workspace preferences, isolated web preview and native project variable prompts on supported Linux systems.
- [ ] Verify preview isolation and protected variable editing on other native backends before enabling unsupported paths.
- [x] Verify usage counters and project progress in the installed desktop with a loopback provider and a disposable project.
- [x] Add a Git workspace with staged and unstaged diffs, commits, history, local branches, and synchronization. Linux preview tested against a disposable local origin.
- [x] Open recorded before/after comparisons from desktop chat and worker reports separately from the F8 working tree. These show a time interval, not authorship. F6 retains verified per-file saves.
- [ ] Verify the GitHub account, pull request creation and squash-merge flows against an authorized sandbox repository. Account and service tests currently use offline fixtures.
- [x] Add native approval, a Workers panel and stage-by-stage handoff controls for Suite chains. Linux installer checks cover declining launch without dispatch. Handoff, stop, gate and recovery tests use stand-ins, not a live project queue.
- [ ] Verify a live worker run with an authorized test account and project, including recovery and platform installers. Managing unrelated external processes and a docked terminal remain separate work.
- [ ] Close the remaining Desktop panel gaps: docked Terminal, Servers and Processes, Schedules, Database, Notion and Alerts, and Flow. Compare each workflow with Desktop, including how it handles project changes and permissions, before treating the apps as interchangeable.
- [ ] Validate the integrated workspace from a clean installation on each supported OS. Document limitations and migration before recommending replacement of Desktop.

Mark a milestone complete only when its tests and user-visible result are verified. Note anything requiring a separate decision, such as code-signing credentials, rather than weakening platform protections.
