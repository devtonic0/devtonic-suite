## Devtonic Suite developer preview

**Full access for Workers and Git:** In a trusted project, enable **Settings → Danger zone → Full access**. This tab can start and change chains, run worker gates, commit, push, publish and merge without repeated Suite prompts. With project tools on, **Review chain** and **Review saved queue** become **Start chain** and **Start saved queue**. GitHub account changes still ask. Required reviews, checks and queue receipts still apply. Switch it off to restore prompts for subsequent actions.

**Edit an active chain:** In Workers or desktop Chat, add instructions to the current or remaining stages, or replace an unstarted custom stage. Check the exact change before sending. New desktop workers pick it up at a checkpoint without restarting. Existing actions and saved-queue gates are unchanged.

**Pull requests:** Desktop Chat can work with feature branches and PRs in existing GitHub repositories. Opt into a branch and PR per stage at launch or from the next unstarted stage. Each stage waits for diff review, successful checks, required approvals and verified `main` before the next begins.

**Skills & Tools:** Open Workspace → Skills & Tools and enable learning for a trusted project. Desktop Chat and locally started workers can reuse and improve procedures, remember preferences and save tested commands. Review or remove entries in the panel. Global sharing is separate. Automatic review may add a billed model request; turn it off to learn only during normal turns.

**Project tabs:** Choose **+ New tab** above Chat to open another folder without closing your editor or interrupting a conversation. Switch with Ctrl+Tab or Ctrl+Shift+Tab. Return to a tab marked **Review** to answer its prompt. You can still open a separate window.

**Workers on your phone:** The Android and browser apps show the current stage and checklist counts when available. On the linked computer, choose **Settings → Mobile companion → Share worker titles** to also see a short description and the current task. Sharing is off by default. Existing links with Workers don’t need a new pairing for this option.

**Git setup from Chat:** Ask Suite to initialize Git, write a root `.gitignore`, stage named files or create the first commit. For a new private GitHub repository, specify the owner and name. GitHub publication needs GitHub CLI sign-in and a checked initial commit on `main`.

**New project** creates a folder with `devtonic.config.json` and opens it. For an existing folder, choose **Scan project** to preview Mission phases and Progress tasks locally before saving. Scan again in Mission to add suggestions without replacing existing work. Desktop Chat with **Project access** can now read and update saved tasks and phase status. Use **Chat only** to disable tools.

**Make from your phone:** Update Suite on the computer. Project-enabled phone Chat, phone-started workers and saved queues now support `make`, `make -k check` and `make -j2 test` in the project root. Make runs project code on the computer. Review it there unless an exact rule or Full access applies. A failed build shows the exit code instead of a generic failure. The phone cannot approve commands or request a general shell.

Desktop Chat and custom workers started on the computer can run your own shell commands, including `blood build` and `make`. Review the exact script before it runs. **Settings → Danger zone → Full access** runs commands as your user without further Suite prompts in this project tab, including while it’s in the background. Only enable it for trusted projects and models. Enter a sudo password only in the system dialog, never in chat.

**Android:** See the [phone installation guide](https://github.com/devtonic0/devtonic-suite/blob/main/mobile/README.md#install-the-android-preview). The desktop assets below are not Android installers.

**Mobile companion** remembers a phone across app and desktop restarts. Update both devices and pair once in a saved workspace. Reopen that window to reconnect; use **Settings → Mobile companion → Unlink phone** to revoke access. Keep the same relay address. If hosting the app, deploy the latest commit and compare **Phone build** on the relay page and in the companion’s Settings.

**Already linked?** With **Allow project work**, every phone message now uses project mode without a switch. Links without it stay chat-only. To add permissions, copy unsent drafts, unlink and pair again. Choose **Allow project work** for project tools and worker launches or **Share open workspaces** to switch between open saved windows. Both are optional. Keep the linked window open. Project work follows desktop permissions, including Full access, and can incur charges. Approve tools only on the computer.

In the phone menu, open **Workers → New worker**. Enter one prompt, add stages for a chain or choose a trusted project queue. Review and confirm on the phone. **Stop turn** in Chat also cancels a model’s pending request to start workers, even in a background tab. Once a chain starts, use **Workers** to pause, resume or stop it. **Tasks** shows the current checklist and saved project progress.

**Workspace model and reasoning effort:** Set your profile model with **Save as default** and effort in **Config → Agent**. Choose a different model or effort in Chat to pin it to the current workspace. Saved workspaces restore pins on reopen. Each setting can follow the profile again independently. A running worker keeps its launch settings.

The sidebar starts with **Workspace** expanded and **Google** and **Project** collapsed. Toggle any heading to remember a different layout.

**Project access** now handles non-private reads, text edits, selected inspections and sharing checked output automatically. Commands that run project code or discard work still use desktop permissions. Enable **Config → Agent → Review routine tools** to ask first, or **Chat only** to disable tools.

**Workers → Saved project queue** starts with the first unverified assignment, including a blocked one. On Linux and macOS, Suite can request a full diagnostic or repair gate on the computer. Only run trusted scripts. A ready handoff skips a duplicate worker turn. The next stage still requires a verified receipt.

**Workers → Current chain** stays visible while you look through old reports. Select **View current chain** to get back to the live stage. Chat launch messages show the status of the matching run. A missing `scripts/chain/queue.mjs` no longer creates an empty failed attempt. It isn’t required for custom chains.

**Draft recovery in Chat** prepares an editable request to check the selected run against the project, mark only verified work done and propose the remaining steps. Review and send it when ready. It does not submit a message or launch a chain by itself. With **Review routine tools** enabled, sharing worker status has its own permission, separate from reading files. A new run in another window invalidates an earlier status check for launching work.

Chat and workers no longer add automatic credential notices to tool results or reports. Custom stages can skip private inputs and continue without reading them. Common Blood and Rust method calls are readable even when a variable has a name like `token`. Sensitive values stay out of shared previews and logs.

Workers can correct failed focused checks within the same stage. A compiler rejecting a reserved identifier is not a permission denial. After a Blood workspace load error, a matching pass or a clean workspace test run can verify the fix. Suite can ask once more within the remaining model budget without restarting the chain. A custom worker can check approved files for a missing prerequisite, reconcile its checklist and continue when verified. If it can’t resolve the blocker, the report keeps the reason. Missing required evidence, denied approvals and gate requirements still apply.

Custom workers and saved stages with an assigned report have separate budgets for reading files, saving changes and running commands. **Config → Max turns per message** still limits each stage. After a failed or interrupted desktop custom chain, choose **Open report → Review remaining stages** in the original project tab and chat. Check the saved work and edit the new draft before approving it. Full instructions aren’t saved across restarts. For older reports, enter just the remaining stages. Suite won’t retry a billable stage automatically.

**Workspaces** can remember your chats, drafts, panes, file and cursor locally. Use **New window** for a parallel session. Review saved context before including it in a new prompt. Queued work and approvals never restart. **Gmail** and **Google Calendar** share a separate sign-in; see [Google setup](https://github.com/devtonic0/devtonic-suite/blob/main/docs/google-workspace.md).

Open the same project folder you use in Devtonic Desktop. **Mission** reads `devtonic.config.json` for phases, architecture and features. Save shared tasks in **Progress** and Markdown in **Notes**. **History → Link Electron history** is optional, read-only and scoped to the matching project. Linking doesn't sign you in or send old chats to a model.

Use **Config** for task planning, personalities and opt-in Auto model selection. **F9** shows the current checklist. **F10** opens Browser controls on supported systems. Enter requested project variables only in Suite’s masked field, not in chat. Protected variable writes are currently Linux-only.

**Workspace → Git** (F8) and desktop Chat can now create a local branch at HEAD without losing staged, unstaged or untracked work. Use **Branches → Create from HEAD** or ask Chat for a local recovery branch. This works in the primary checkout even with other worktrees registered. Switching to an existing branch and starting a managed stage still require a clean checkout. Pulls are fast-forward only. GitHub accounts and pull requests use the optional GitHub CLI. Git must be installed locally.

Rename or find a chat, edit and reorder waiting prompts, and follow the active turn in Agents. Search and focus the project Map, write Markdown beside its preview in Notes, or open a system terminal at the project folder.

Choose `amd64.deb` on Ubuntu 24.04+ or Debian 13 x64, `darwin-arm64.dmg` on Apple silicon, or `win32-x64-Setup.exe` on Windows x64 with WebView2. The installer includes the desktop, Python and Devtonic Agent. No separate Agent installation is needed.

The title bar keeps minimize and maximize beside Close on Linux, including Wayland. A tinted strip above the message box separates access, saved context and other chat controls from the conversation.

Once the new client has downloaded a verified update, choose **Restart** to install and reopen, or **Later** to keep working. Save edits and close other Suite windows first. **Settings → App updates** keeps the restart control after dismissal. Normal quit still installs automatic updates after the last window closes. Linux DEB installations need system authorization.

Compare the installer with `SHA256SUMS` before opening it. The updater authenticates `update.json` with its embedded public key. These preview builds do not have Windows publisher certificates, Apple Developer ID signing or notarization. Do not disable operating system protections. See [installation and troubleshooting](https://github.com/devtonic0/devtonic-suite/blob/main/docs/packaging.md).
