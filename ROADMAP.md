# Native Suite roadmap

The first milestone is an installable developer preview. A working chat window alone is not parity with Desktop. Keep [Electron](https://github.com/devtonic0/devtonic-electron) available while these workflows are brought over.

## Installable preview

- [x] Native project picker, provider/model selection, serialized background turns and a queue with remove, interrupt, pause and resume.
- [x] Verify a two-turn conversation against the packaged in-process [Agent adapter](https://github.com/devtonic0/devtonic-agent) without a CLI or external daemon. The Linux installed-copy test also checks Stop, a follow-up and a project change with a loopback provider.
- [x] Build and launch the [native installers](docs/packaging.md) from clean runners: Linux x64 DEB, Windows x64 Setup and macOS arm64 DMG. Each [installed copy](https://github.com/devtonic0/devtonic-suite/actions/runs/52141265896) passed the bundled runtime smoke before artifact upload. These previews are unsigned.
- [ ] Provide first-run provider discovery and a safe handoff for unconfigured profiles. Keep credentials out of the prompt and logs.
  - Optional launch-supplied IDs, explicit **Use profile model**, manual overrides and an offline Agent setup guide. The installed probe loads a disposable profile. Account discovery and live provider verification are not part of this preview.

## Workspace

- [x] Bring the Desktop sidebar, dock, light/dark themes, pane movement, command finder and CodeMirror editor to the native system webview. Keep the Tk fallback for Classic users.

- [ ] Show running and queued work with meaningful, accessible progress, explicit wait states and a separate final reply.
  - F7 reports the bundled Agent revision, current turn, elapsed time and queued work. Tests cover paused follow-ups, stop and route-bound retry. No remote worker or tool-event stream yet.
- [x] Add keyboard panel navigation, a collapsible sidebar, a resizable chat/editor split and independent in-memory chats with separate routes, drafts and sessions.
- [x] Add a project-scoped file browser, text editor and safe save/reload with external-change detection.
  - Local preview: one existing UTF-8 file at a time, literal in-file Find, explicit save and discard guards. Verified with disposable projects and native Tk on Linux. Packaged cross-platform validation remains separate.
- [x] Support explicit file sharing, review, rejection, cancellation and verified per-file saves in Suite without granting the agent tools.
  - Local preview: F6 uses one-shot text sessions. Linux Tk with injected sessions and disposable projects; approval writes require Linux permission checks. The installed Agent and provider integration remain separate gates.
- [x] Add opt-in profile usage and local pricing estimates, with subscription equivalents separate from spend.
  - Local preview: Linux Tk, synthetic SQLite profiles and a mock public catalog. No live account, bill or catalog verification.
- [x] Add project Progress with stable completed-item views and explicit, conflict-checked saves.
  - Local preview: Linux Tk and disposable project files. This backlog is independent of current-turn progress.
- [x] Add bounded, on-demand project text search and Quick Open, including fresh validation before jumping to a result.
- [ ] Add per-run Git review. Verify usage and project progress in native packaged builds.
  - F6 stores verified per-turn file diffs separately from current disk comparisons. It does not scan repositories, inspect HEAD or the index, or attribute unrelated changes.
- [ ] Validate the integrated workspace from a clean installation on each supported OS. Document limitations and migration before recommending replacement of Desktop.

Mark a milestone complete only when its tests and user-visible result are verified. Note anything requiring a separate decision, such as code-signing credentials, rather than weakening platform protections.
