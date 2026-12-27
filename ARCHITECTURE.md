# Native workspace

`devtonic_suite.app.App` creates the Tk window and owns widget state. The main thread accepts prompts, renders the queue and reads completed results via `after`. It never waits synchronously for a provider response.

## First run

`devtonic_suite.runtime` accepts only two opt-in launch hints: `DEVTONIC_SUITE_PROVIDER` and `DEVTONIC_SUITE_MODEL`. The pair is validated together, not combined with guesses from other sources. ID fields restrict length and characters and reject common credential prefixes. This is a guard against mistakes, not secret detection for arbitrary text. Suite does not inspect account files, enumerate environment variables, import the agent to discover settings or probe provider access. **Agent setup** is a static, local handoff to the Agent profile's provider settings, not a credential form or link launcher.

When using the default factory, one top-level `devtonic` module lookup can warn that the package is missing. Presence alone does not prove a working adapter or configured provider. Only a sent turn exercises the actual import and session. Import, access and other failures use fixed guidance, never exception contents.

## Turn lifecycle

`devtonic_suite.workspace.Workspace` binds a session to a resolved project folder, model and provider. It admits one foreground turn at a time. A worker thread constructs the adapter lazily, calls `ask`, and writes a terminal result to a thread-safe queue. Only the GUI thread can select the next prompt. Stop requests cancellation and holds follow-ups until Resume; a priority replacement waits for the old turn to exit. Late answers are discarded.

An event marks entry into `ask`. The existing Tk poll reads this flag, cancellation state and a monotonic clock. It updates text only when changed; there is no animation, parallel timer, tool stream or inferred task list. The prompt preview comes from the admitted prompt, not the mutable draft or the next queue item. Each admitted turn resets the clock. Terminal replies and sanitized outcomes go to the transcript, not the progress header.

Errors and ordinary stops retain one in-memory retry candidate. Retry rechecks the resolved folder, model and provider before starting; it does not dequeue anything or unpause follow-ups. A priority replacement can interrupt a retry without resuming the paused queue. Success, replacement, uncertain cancellation, a new turn, a route edit or a reset clears the previous candidate. Route observers are removed when their Tk fields are destroyed.

`open_session` imports `devtonic.session.Session` from the matching Devtonic Agent fork. This is an in-process Python interface, not a subprocess or gateway API. The app can open without the adapter but cannot answer a prompt without a configured runtime. Provider credentials belong in the runtime profile, not in the project, GUI settings or chat. Project selection is a context boundary, not a filesystem sandbox.

## Local files

`App.choose` validates the selected root before replacing the current project. Selection records a directory identity but does not list files. **Files & editor** creates one non-modal Tk `Toplevel` using the existing interpreter. `editor.Editor` has no session or prompt interface. It sends one listing, read or explicit save at a time to a thread. A per-window queue and `after` callback deliver the result to Tk. Leaving the project cancels the poll, so a late read cannot populate a new editor. Close and project changes wait for the user to retry after an in-flight save. A failed open, reload or save leaves the buffer intact. The app's close guard also holds queued turns during the discard decision.

`project.Project` owns the filesystem boundary. It rejects filesystem roots, home and its ancestors, common system and profile paths and linked components. The `HERMES_HOME` launch path is an exclusion, not a profile lookup. Listing is shallow, stops after checking 500 entries and never reads file bodies. Direct operations repeat the portable name and path checks. Hidden entries, common credentials and runtime state, traversal, drive-qualified child paths, device names, alternate streams, symlinks, reparse points, cross-device descendants, multiply linked files and special files are excluded. POSIX operations walk with no-follow directory descriptors. Windows uses component and file identity checks without descriptor-relative operations.

Opening validates the size before and during the read, rejects binary, non-UTF-8, mixed-ending and credential-like text, and records the relative path, normalized text, BOM, line ending and file version. The widget's synthetic trailing newline is never saved. Save compares the full snapshot, not just timestamps. Unchanged text causes no write. Changed text is encoded and bounded again, staged exclusively in the same directory, flushed and synced. On POSIX the original group and mode are preserved for writable, user-owned files without special mode bits. The project and file are rechecked before `os.replace`, then the result is read back. There is no direct truncation or force-save fallback.

These are accident guards for trusted local filesystems, not a sandbox. Name and content filters are heuristic. There is no portable compare-and-swap between the final check and rename, no protection against a hostile concurrent writer, and no guarantee of preserving ACLs or extended attributes. Use a separate tool for such files.

`tests/test_project.py` exercises disposable files and portable path rules. `tests/test_workspace.py` uses disposable project folders and an injected adapter to test control flow and the real Tk widgets. These tests are distinct from verifying the actual runtime and from launching an installed native package. See [the roadmap](ROADMAP.md) for the remaining gates.

## Project progress

`progress_view.ProgressWindow` owns an editable list for the chosen `Project`. It has no session, prompt or queue access. The original document and items are immutable snapshots. `progress.visible_indices` filters and stably sorts **indices**, so toggling or removing one of two identical titles still edits the correct item. The view settings aren't saved. The only supported file is `devtonic-progress.json` at the root, for example:

```json
{"version": 1, "items": [{"title": "Check keyboard navigation", "done": false}]}
```

Missing means an empty, unsaved backlog. Duplicate keys, unknown fields, malformed values and private text (including escaped titles) are refused, not converted. Only Save writes. Existing files use the editor's full conflict and replacement guards. The editor and Progress serialize writes on the same `Project`. For first creation, Suite stages a complete, synced file, rechecks the project and staging identity, links it to the final name **without replacement**, removes its temporary name and verifies the result. Unsupported filesystems fail closed. The trusted-filesystem limitations [above](#local-files) still apply.

`widgets.WindowJob` runs file, database and public catalog operations for the new windows off Tk. Each operation has a fresh result queue. Only Tk's `after` poll holds the UI callback. Closing a window cancels delivery, not an in-flight system call. A refresh also retires any late price results. A project switch or close cannot discard a pending Progress save. Failed reloads keep the previous buffer.

## Profile accounting

`usage_view.UsageWindow` shows one launch profile before the user opts in. `usage.usage_path` prefers `HERMES_HOME`, otherwise the platform default (`~/.hermes` or Windows local app data `hermes`) with `HERMES_DATA_DIR_SUFFIX`. There is no profile enumeration, log fallback, Agent import or background refresh. Only **Load usage** or **Refresh** opens that profile's `state.db`. No credentials, endpoint URLs, session names, messages or tool records are queried.

`usage.read_usage` rejects linked paths and unexpected schemas. It uses a read-only SQLite URI, query-only mode, an untrusted schema, bound time parameters and a single transaction. An idle standalone database uses `immutable=1` with file checks before and after to avoid creating WAL sidecars. When both WAL and shared memory already exist, normal SQLite read locking keeps committed WAL rows visible; SQLite may update shared-memory reader marks. Incomplete sidecar sets, a busy/changed database or an oversized report can require a refresh. No database copy or migration is made.

Sessions count on their **local start date**, from midnight 29 days ago through the snapshot time. `session_model_usage` main rows replace `sessions` counters; auxiliary rows count once even for a legacy session with no main rows. IDs are used only for joins and task names only to test for auxiliary use. Reasoning is not added again. Before returning to Tk the worker groups by day, normalized provider and model, charge type and which unpriced token buckets are used. This keeps recorded amounts separate from unpriced tokens, including on the same route and day. The window derives period, daily and per-model totals from that snapshot.

Actual charges win, including an explicit actual zero. A bare zero default isn't a charge. Included rows and legacy `openai-codex` usage without an actual charge use a separate API-equivalent total. Positive recorded equivalents and ordinary recorded estimates win over recalculation. Otherwise each used bucket needs a valid manual or listed rate. Database input is fresh input; cache reads and writes are separate, not subtracted. Older schemas without cache columns use their recorded input/output only. Invalid or null counters in existing columns remain incomplete. Daily alerts compare known costs for the snapshot's current day only.

`prices` makes one direct HTTPS GET to `models.dev/api.json` **only on Find prices**, with a socket timeout, bounded body, no redirects, authentication, cookies or query parameters. The network function takes no arguments. The local matcher uses exact provider/model keys, explicit provider aliases and limited direct-provider ID variants. It does not guess a bare model on a router. Only matching base rates stay in window memory. `tests/test_usage.py`, `test_prices.py`, `test_progress.py` and the shared Tk tests use synthetic profiles and projects; they do not verify a live bill, account or catalog.
