## Devtonic Suite developer preview

Choose `amd64.deb` on Ubuntu 24.04+ or Debian 13 x64, `darwin-arm64.dmg` on Apple silicon, or `win32-x64-Setup.exe` on Windows x64 with WebView2. The installer includes the desktop, Python and Devtonic Agent. No separate Agent installation is needed.

Save work and close Suite before upgrading. On older builds, install this release once to enable automatic updates. **Settings → App updates** shows the installed version and update controls. Updates download in the background and install when you quit the last window. Linux DEB installations need system authorization.

Compare the installer with `SHA256SUMS` before opening it. The updater authenticates `update.json` with its embedded public key. These preview builds do not have Windows publisher certificates, Apple Developer ID signing or notarization. Do not disable operating system protections. See [installation and troubleshooting](https://github.com/devtonic0/devtonic-suite/blob/main/docs/packaging.md).
