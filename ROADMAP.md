# Native Suite roadmap

The first milestone is an installable developer preview. A working chat window alone is not parity with Desktop. Keep [Electron](https://github.com/devtonic0/devtonic-electron) available while these workflows are brought over.

## Installable preview

- [x] Native project picker, provider/model selection, serialized background turns and a queue with remove, interrupt, pause and resume.
- [x] Verify a two-turn conversation against the packaged in-process [Agent adapter](https://github.com/devtonic0/devtonic-agent) without a CLI or external daemon. The Linux installed-copy test also checks Stop, a follow-up and a project change with a loopback provider.
- [ ] Build and launch the [native installers](docs/packaging.md) from clean runners: Linux x64 DEB, Windows x64 Setup and macOS arm64 DMG. Require each installed copy to pass the bundled runtime smoke before artifact upload.
- [ ] Provide first-run provider discovery and a safe handoff for unconfigured profiles. Keep credentials out of the prompt and logs.

## Workspace

- [ ] Show running and queued work with meaningful, accessible progress, explicit wait states and a separate final reply.
- [ ] Add a project-scoped file browser, text editor and safe save/reload with external-change detection.
- [ ] Support project-scoped read and edit tools with explicit approvals, denial, cancellation and review of resulting changes. Never silently enable unrestricted tools.
- [ ] Add usage and pricing, project progress, file search and per-run Git review; verify the same workflows in packaged builds.
- [ ] Validate the integrated workspace from a clean installation on each supported OS. Document limitations and migration before recommending replacement of Desktop.

Mark a milestone complete only when its tests and user-visible result are verified. Note anything requiring a separate decision, such as code-signing credentials, rather than weakening platform protections.
