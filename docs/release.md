## Devtonic Suite developer preview

Open the same project folder you use in Devtonic Desktop. **Mission** reads `devtonic.config.json` for phases, architecture and features. Save shared tasks in **Progress** and Markdown in **Notes**. **History → Link Electron history** is optional, read-only and scoped to the matching project. Linking doesn't sign you in or send old chats to a model.

Use **Config** for task planning, personalities and opt-in Auto model selection. **F9** shows the current checklist. **F10** opens Browser controls on supported systems. Enter requested project variables only in the native masked dialog, not in chat. Protected variable writes are currently Linux-only.

Inspect local Git changes with F8. Rename or find a chat, edit and reorder waiting prompts, and follow the active turn in Agents. Search and focus the project Map, write Markdown beside its preview in Notes, or open a system terminal at the project folder. Git is read-only and requires a local Git installation.

Choose `amd64.deb` on Ubuntu 24.04+ or Debian 13 x64, `darwin-arm64.dmg` on Apple silicon, or `win32-x64-Setup.exe` on Windows x64 with WebView2. The installer includes the desktop, Python and Devtonic Agent. No separate Agent installation is needed.

Save work and close Suite before upgrading. On older builds, install this release once to enable automatic updates. **Settings → App updates** shows the installed version and update controls. Updates download in the background and install when you quit the last window. Linux DEB installations need system authorization.

Compare the installer with `SHA256SUMS` before opening it. The updater authenticates `update.json` with its embedded public key. These preview builds do not have Windows publisher certificates, Apple Developer ID signing or notarization. Do not disable operating system protections. See [installation and troubleshooting](https://github.com/devtonic0/devtonic-suite/blob/main/docs/packaging.md).
