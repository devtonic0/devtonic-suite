# Native Suite installers

Download a preview from [GitHub Releases](https://github.com/devtonic0/devtonic-suite/releases/latest). Compare the installer's SHA-256 to `SHA256SUMS` or its adjacent `.sha256` file. Checksums detect corruption; they do not replace OS publisher signatures. PR artifacts are for testing, not the update feed.

| System | Install and open | Remove |
| --- | --- | --- |
| Windows x64, WebView2 Runtime | Run `Devtonic-Suite-…-Setup.exe`. The wizard installs for the current user, adds **Devtonic Suite** to Start and offers a desktop shortcut. | Installed apps → Devtonic Suite → Uninstall |
| macOS, Apple silicon | Open the DMG, drag **Devtonic Suite.app** to Applications, eject and open the installed copy. | Move the app to Trash |
| Ubuntu 24.04+ / Debian 13 amd64, glibc 2.39+, WebKitGTK 4.1 | From the extracted directory, run `sudo apt install ./devtonic-suite_*.deb` to resolve system libraries. Open **Devtonic Suite** in the application menu or run `devtonic-suite`. | `sudo apt remove devtonic-suite` |

Windows SmartScreen or macOS Gatekeeper may block unsigned builds. These previews have no Authenticode signature, Developer ID signature or notarization. Follow your organization's policy; don't turn off platform protections.

The desktop workspace uses the OS webview and packaged local assets. No Node runtime is installed. If WebView2 is missing on Windows, install Microsoft's Evergreen WebView2 Runtime. To choose the Classic Tk workspace explicitly, start the installed launcher with `DEVTONIC_SUITE_CLASSIC=1`. Both UIs use the same Agent adapter. Existing previews can be upgraded in place; save your work and close Suite before replacing the app.

On Linux, reopen **Devtonic Suite** from the application menu after updating. If your dock still has a pinned `launch.py` shortcut, unpin it and pin **Devtonic Suite** instead.

![GNOME dock before and after the fix: a generic launch.py icon on the left and the Devtonic Suite logo on the right](images/taskbar.png)

The installer includes CPython 3.14, Tcl/Tk, the Suite window, the in-process Devtonic Agent session and its locked core dependencies. Neither an Electron app, separate Agent CLI, gateway nor system Python is required. Opening the app does not download a runtime. It does not include credentials, model weights, provider access, optional provider SDKs or the full Agent distribution. A chosen provider can receive messages. Installation and removal don't migrate or delete profiles.

**Upgrading from preview 3 or earlier:** the desktop now shows [first-launch setup](../README.md#first-launch-and-profiles). Suite uses `~/.devtonic`, not `~/.hermes` or an inherited `HERMES_HOME`. Sign in separately or choose **Continue offline**. Existing credentials and usage are not copied. **Settings → Set up chat** reopens setup. Use **Agents** (F7) to check the installed Agent revision. If a saved profile is no longer available, launch with `DEVTONIC_SUITE_PROFILE=default` to select the default explicitly.

## Automatic updates

Starting with preview 5, the installed desktop checks this repository's public `update.json` on startup and every six hours. No GitHub credentials or project data are needed. The host authenticates the manifest with its pinned Ed25519 public key, checks the version and platform, and verifies the selected file's SHA-256 and size. Downloads and preferences live in `~/.devtonic/updates`, shared by profiles. This is independent of provider access.

In **Settings → App updates**, use **Check now** or switch automatic updates off. A manual check while off can download the installer but won't apply it. A verified update is shared between your profile windows. Classic does not start checks or downloads, but it can finish a pending update if it's the last window you close normally. Source installs do not self-update.

When **Update downloaded** appears, save edits, finish or stop active work (including local model downloads), and close other Suite windows. **Restart** installs the update and reopens the same profile after the new version is verified. **Later** hides the notice for this version in this window. You can still restart from Settings or quit normally to install without reopening. If your older preview has no Restart button, use the normal quit path.

![Linux title bar before and after, with the Restart and Later notice and the same action in Settings. Versions shown are test fixtures.](images/updates.png)

Linux uses the system authorization prompt. macOS requires a writable Applications folder. Another account using a shared Linux or Mac installation can delay the update. Windows runs the per-user installer. If installation was cancelled, reopen Suite and select **Check now** to retry. If the OS blocks the upgrade, use the manual instructions above.

## Build locally

Use Node 22 with npm, Python 3.12–3.14 and Git on the target OS, plus `dpkg-deb` on Linux, Xcode Command Line Tools and `hdiutil` on macOS, or Inno Setup 6.3+ (`ISCC.exe` on PATH or in the standard location) on Windows. Use a trusted Suite source tree and local checkout of [devtonic0/devtonic-agent](https://github.com/devtonic0/devtonic-agent) with a committed `devtonic/session.py`.

```sh
npm --prefix ui ci --ignore-scripts
npm --prefix ui test
npm --prefix ui run build
python -I -B scripts/build_native.py --agent-dir ../devtonic-agent --agent-sha FULL_REVIEWED_COMMIT_SHA
```

Replace `FULL_REVIEWED_COMMIT_SHA` with the checkout's 40-character commit ID. For local development only, omitting `--agent-sha` selects that checkout's HEAD. Changes not committed in the Agent checkout are never packaged. Defaults: `--work-dir build/native` (temporary staging and reusable verified downloads), `--output dist/native` (installer and checksum). Choose a short work path on Windows. The builder only targets its host OS and architecture. Build in a clean checkout before distribution.

- The build reads the fork's `pm/lock.json` at the chosen revision. It verifies SHA-256 before unpacking Astral's `python-build-standalone` and `uv`, including on cache hits. It exports the frozen core graph from `uv.lock` and installs only hash-checked binary wheels into the bundled interpreter. The fork's `pm/pip_check.py` permits only lock-approved dependency overrides (currently including Pillow); other incompatibilities stop the build.
- The fork's `setup.py` intentionally blocks normal wheels. Instead, the builder filters `git archive` to runtime modules, necessary manifests, locales, locks and license. No editable install, copied virtual environment, checkout metadata, profile, skills collection, test server or smoke switch ships. Keep the source allowlists in `scripts/build_native.py` current when adding modules or runtime assets. The payload's `build.json` records the source revision and interpreter.
- `ui/build.mjs` creates the offline HTML and third-party license notices from the locked npm tree. Rebuild after renderer changes. The native builder copies only these two outputs; it installs the hash-pinned wxPython and NumPy wheels and, on macOS, the PyObjC Cocoa and WebKit bindings from `scripts/native/requirements.txt` alongside the Agent closure.
- The app runs the bundled interpreter with `-I -B` and disables Agent lazy installs. The launcher resolves Tcl/Tk relative to the payload on Unix. On Windows the pinned Tcl 9 DLLs contain their own script libraries; `pythonw.exe` runs without a console. Generated icons use the locked Pillow wheel.

## Verify and update CI

The external `smoke_studio.py` probe starts the installed webview, exercises actual rendered controls in `smoke_studio.js`, and verifies an Agent round trip and an on-disk progress save. Passing Classic alone is not sufficient. The two probes use separate temporary homes and never use the developer's profile.

Pull requests, pushes to `main` and **Actions → Native Suite installers → Run workflow** all use the same `AGENT_SHA` in `.github/workflows/native.yml`. To update it, review a **public** Agent commit and pin the full merged commit ID in a PR. Confirm that it is accessible without a private token, includes `devtonic/session.py` and has the intended locks. The workflow rejects branches, tags and placeholders, checks out both repositories without retaining credentials, verifies the resolved HEAD and uploads only after the platform's install and smoke pass.

Build jobs are read-only. `node scripts/release.cjs stamp` numbers CI packages by first-parent distance from the preview-4 anchor. Reruns use the same version. The package control field retains Debian's `~a` ordering; release filenames use `a`. Only a push to the current canonical `main` can publish, and only after the wheel and native matrices pass. The `desktop-updates` environment is restricted to the main branch. Its `DEVTONIC_UPDATE_SIGNING_KEY` is a base64 PKCS#8 Ed25519 key used only in the release job, not in any application or test. CI signs the manifest and compares each draft asset digest with the build before publishing. Never move a published tag. Key rotation needs an old-key-signed transition release or a manual upgrade.

Run `python -m unittest discover -s tests -v` for packaging and GUI regressions. CI separately installs the actual output: `dpkg` with an isolated root and a copy of host package metadata, `ditto` from a mounted then ejected DMG, or a silent per-user Setup run with Start shortcut verification. The Linux runner uses Xvfb; macOS and Windows need a graphical session. To repeat the smoke on an **installed copy**, run one of:

```sh
xvfb-run -a python -I -B scripts/smoke_native.py --install /
python -I -B scripts/smoke_native.py --install '/Applications/Devtonic Suite.app'
```

```powershell
python -I -B scripts/smoke_native.py --install "$env:LOCALAPPDATA\Programs\Devtonic Suite"
```

For a private Linux install root, replace `/` with the directory containing `opt/` and `usr/`. The harness starts the unmodified launcher and checks it stays running, then uses the installed interpreter and window factory for a hidden GUI test. It uses disposable home, profile and project directories, not provider credentials. It checks profile ID loading, the bundled revision, panel search, opening a match, switching views without losing edits and saving a disposable file. A loopback HTTP fixture checks the requested model and exact conversation history as two chats with different models alternate turns. It holds the next request for **Stop**, then verifies the cancelled exchange never appears in the follow-up and that switching projects clears the transcript and history. The test also checks that Suite, `devtonic.session`, `run_agent`, OpenAI's client and Tk loaded from the installed payload without changing the host session ID. The probe blocks non-loopback Python connections and subprocess launches. This verifies local integration, not real accounts, model quality, signing or store distribution.
