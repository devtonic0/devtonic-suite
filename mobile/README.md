# Devtonic Suite · Phone

The companion shares the selected window’s **active chat**. Switching chats on the phone also switches them on the computer. With **Allow project work**, every message uses project mode. Links without that permission remain **Chat only**. The editor, shell, credentials and tool approvals stay on the computer.

## Install the Android preview

**Web app:** Open your trusted relay's HTTPS homepage in Chrome, tap **Open phone app**, then **⋮ → Add to Home screen**. Launch the icon before pairing. No APK is required.

**Native testing APK:** Desktop releases do not contain an APK. Use the web app if you don't have a signed preview. Only install an APK obtained from the project maintainer or a published Android prerelease.

1. On Android 7 or newer (ARM64 or x86-64), check the APK against its matching `.sha256` file. Do not install a source archive, unsigned build or debug package.
2. Open the APK. If prompted, allow installation for that browser or file manager only, then turn the permission back off. Keep Play Protect enabled. The preview uses a separate app ID. It needs neither Expo Go nor a running development server.
3. Open **Devtonic Suite**. On the computer use the **Copy relay address** button on your existing relay’s HTTPS homepage. [Link your computer](#link-your-computer) by scanning the private QR inside the app. No new relay or browser installation is needed. A browser pairing doesn't transfer to the APK.

To update, install a newer preview over the old one without uninstalling or clearing storage. Android checks the signing identity. Don't uninstall to work around a signature mismatch.

## Install on iPhone

1. Open [Devtonic Companion](https://devtonic0.github.io/devtonic-suite/) in **Safari**. Check the address before scanning anything.
2. Choose **Share → Add to Home Screen**. Turn on **Open as Web App** if shown, then tap **Add**. Share may be under More.
3. Open **Devtonic** from the new icon. [Link your computer](#link-your-computer) below. Installing this version needs no Apple developer account, Expo account or TestFlight invitation. Pairing needs a separate relay.

**Pair once in the app you plan to use.** A reload, an app restart or a desktop restart does not require a new scan. Switching apps hides the workspace and disconnects. The phone asks for fresh state when it returns. Reopen the originally linked saved Suite window under the same profile. Keep your relay address stable. A temporary relay that changes hostname cannot reconnect automatically. Existing pairings never gain permissions silently: to change access, update both ends, copy unsent drafts, unlink and pair again.

The Home Screen app saves an encrypted link in this browser's IndexedDB using a non-exportable Web Crypto key. Use only a trusted device and site: scripts from the same origin can use that key. Changing browsers, switching to a different installation or site, clearing or losing site data, and private browsing can require pairing again. Safari cannot block screenshots or guarantee that iOS hides app-switcher snapshots. Use the native app when those protections matter.

Once linked, tap the **menu** at the top left to open Chat, History, Agents, Workers, Tasks, Mission or Settings. Tap **×**, tap outside the drawer or press Escape to return without losing your place. **New chat** stays at the top right of Chat and History. Scroll inside the conversation to read earlier messages, then tap **Latest** to catch up.

**Share open workspaces** adds automatic discovery to the menu. Select an open saved window in the same profile, including windows opened after pairing. This shares your phone’s permissions across those windows. The originally linked window must stay open. If two windows have the same name and number, check the short ID in the menu and launch review. Closing a target does not redirect an outstanding send or stop to another project.

**Allow project work** adds two ways to work remotely. Both can incur provider charges. Desktop permissions, including saved rules and Full access, apply. Keep **Ask first** unless you trust the project, device and host. Additional permission prompts wait on the computer.

- In **Chat**, type and send. There’s no mode switch. If the desktop blocks project tools, your draft stays on the phone until you can send it. Select a project-enabled chat on the computer first. For builds such as `make -k check`, update Suite on the computer. The computer runs Make, not the phone.
- In **Workers → New worker**, write a single prompt or use **Add stage** to build a chain. Alternatively, **Project queue** runs the selected project’s `scripts/chain/queue.mjs`. Only run trusted queues. Choose **Review launch**, check the window, chat, model and request, then **Confirm start**. Workers need a specific model rather than Auto. They can read project files and continue after disconnection. The phone confirmation starts the chain without another launch prompt on the computer.

**Workers** lists recent runs. The bar counts finished stages, not checklist items. A stage can still be waiting for verification with a full checklist. The card shows the current stage, reported activity and checklist counts when available. **Last checklist** is a snapshot, not live work. Pause after a stage, resume, recheck an external gate or confirm **Stop chain** for that run. **Stop turn** in Chat does not stop a worker. Unlinking does not stop running work. **Tasks** shows the active turn’s checklist and saved project tasks separately, with unfinished work first.

**To see what each worker is doing**, open **Settings → Mobile companion → Share worker titles** in the linked desktop window and approve the native review. It’s off by default. Links that already show Workers don’t need to pair again. This shares short titles from the first and current stage labels and one live checklist item, including for existing runs. A first line can reveal an entire short prompt. Private or unavailable titles are omitted. The phone does not receive prompt bodies, reports, file lists or the full worker checklist. On a multi-window link, the decision covers all shared windows, including ones opened later. **Hide worker titles**, changing the project in the linked window or closing it ends sharing. This cannot recall text already received.

![Switching between two open workspaces, sending a project prompt, reviewing two stages and stopping the running chain](../docs/images/phone-workspaces.png)

**Drafts** stay in memory for each open window and chat. Switching screens or reconnecting to the same window restores unsent messages and worker stages, not launch confirmations. If a chat closes or the desktop restarts, open **Settings → Review unavailable drafts** to copy or discard its drafts. They won't move to a new chat with the same name or number, even with workspace sharing off. Reloading, quitting the phone app or unlinking clears drafts.

While a project approval is open, you can still pause or stop work. Answer the prompt on the computer before sending a message or resuming a chain. **Delivery is unconfirmed** means work might already have started. Check the conversation or Workers before dismissing the warning and trying again. A worker action does not confirm message delivery.

## Build the Home Screen app

**After a redeploy**, open the relay’s root address and choose **Open phone app**. Its **Phone build** should match the number on the link screen or under **☰ → Settings**. Choose **Check for updates** and, when offered, **Reload to update**. Finish pending actions and copy or clear any unsent drafts first. Updates replace the offline app, not the saved pairing. The app also checks when it returns to the foreground. If the old version has no build number, close the app and its browser tabs, open the root once more and reopen the installed icon. Don't clear site data.

From `mobile/` with Node 22.24, run `npm ci --ignore-scripts`, `npm test`, then `npm run build:web`. Serve **only** `dist/phone/` at a trusted HTTPS URL ending in `/`. The manifest and service worker use relative paths. Only the static shell is cached. Pairing and chat need a network connection. Set the relay’s `COMPANION_ORIGIN` to the exact HTTPS **origin** (no path). Use a dedicated origin for private deployments. Do not host untrusted content there. The manual **Phone Home Screen preview** workflow publishes only the built site from `main`, not the desktop or relay.

## Native builds

Use Node 22.24 or a compatible release in `package.json`. This Expo SDK 58 app needs a **native build**, not Expo Go: the Android WebSocket redirect policy is installed at native build time. From `mobile/`:

```sh
npm ci --ignore-scripts
npm test                              # Node wire/session tests + Jest native interaction tests
npm run test:web                      # Offline navigation, touch, viewport and composer tests in installed Chrome
npm run export                        # iOS + Android Hermes bundles in ignored dist/
npm run android                       # Android Studio / JDK, emulator or authorized phone
npm run ios                           # macOS, Xcode and CocoaPods
```

The run commands generate native projects locally. Rebuild after changing native dependencies or plugins. Use `npm start` for Metro on later launches with the same development build. Real-device installation can require platform signing. The export command alone does not build an APK or IPA. Avoid sensitive projects in developer builds; do not enable remote debugging or traffic logging.

- **Android preview:** in a clean `mobile/` checkout with JDK 21 and the Android SDK, run `npm ci --ignore-scripts` then `npx --no-install expo prebuild --platform android --no-install`. From `mobile/android/` run `./gradlew -I ../preview.gradle -PreactNativeArchitectures=arm64-v8a,x86_64 :app:assembleRelease`. This produces `app/build/outputs/apk/release/app-release-unsigned.apk` with embedded JS and the separate `io.devtonic.suite.mobile.preview` ID. Never distribute Expo's default debug-signed build. Bump `android.versionCode` for each new preview. Verify alignment with `zipalign -c -P 16 4`, sign the unsigned file with `apksigner sign` and a dedicated preview key outside the checkout, and check the signed APK with `apksigner verify --verbose --print-certs`. Keep the same key for updates. Test the signed file before attaching it and its checksum to a GitHub prerelease, leaving **Latest** for the desktop updater.
- **Xcode on a Mac:** connect the iPhone, enable Developer Mode if prompted and sign in to Xcode. Run `npm run ios:device` and select your phone and signing team. If needed, open `ios/DevtonicSuite.xcworkspace` in Xcode and select the team under Signing & Capabilities. [Personal Team](https://developer.apple.com/help/account/basics/about-your-developer-account/) provisioning expires after seven days.
- **Apple Developer Program members:** use a clean checkout. In `mobile/`, sign in through the official EAS CLI, run `eas init` for your Expo project, then `eas device:create` and register the phone. Run `eas build --platform ios --profile iphone`. Authorize signing in EAS. Open the resulting [internal build](https://docs.expo.dev/build/internal-distribution/) link on the registered phone. New phones need updated provisioning. The `testflight` profile instead creates a store build. Uploading it to App Store Connect and inviting testers are separate steps.
- **CI:** the [iPhone device build](https://github.com/devtonic0/devtonic-suite/actions/workflows/iphone.yml) compiles an arm64 release without signing credentials. Its `iPhone-unsigned-not-installable` artifact verifies compilation only. It is **not** a TestFlight or device installer. Do not install unknown certificates or profiles to open it.

## Link your computer

1. Use your existing [WebSocket relay](../relay/README.md) or set one up behind trusted TLS, without redirects. Open a saved workspace and configure chat in Suite on the computer. Keep it awake.
2. In Suite settings, under **Mobile companion**, choose **Link a phone** and enter the `wss://` relay origin. On the phone tap **Scan QR code** and grant camera access. Use a phone or emulator with a camera that can see the desktop code. No gallery import, clipboard pairing, microphone or photo storage.
3. Check the complete relay host and port before tapping **Connect to relay**. Verify all six digits on both screens, then approve on the computer. The invitation lasts two minutes. Treat the QR like a password: someone who copied it and recorded the pairing exchange could recover the session. Cancel on both devices if anything differs.
4. **Chat** displays recent messages as inert text, sends up to 8,000 characters when idle, and offers Stop when Suite permits it. **History** searches this workspace’s Suite chats, not separate Electron history. **Agents** shows the active conversation, queue count and confirmed checklist, not external workers. **Mission** shows saved progress, phases and upcoming work. Both views can be truncated by the desktop. **Settings** shows the linked workspace, model and provider; display choices reset on app restart. Model setup and approvals remain on the computer.
5. Choose **Settings → Unlink phone** on either device. Desktop unlink revokes access even when the phone is offline. A connected phone also clears its saved pairing on receipt of the authenticated unlink notice. If the other device was offline or removal wasn't confirmed, unlink there too. Forgetting the saved workspace removes its desktop links. No chats are deleted by unlinking, and there is no cloud inbox.

## Privacy and connection limits

- Both devices connect outbound to the same relay. Content is encrypted with AES-256-GCM and room/direction-bound authentication. The relay can observe traffic size, timing, room IDs and network addresses. Never share or log the QR.
- In native builds, only the session URL and rotated session key are saved via Expo SecureStore, using device-only, unlocked access on iOS and Android backup exclusion. The iOS Keychain can outlive uninstall; explicitly unlink. Invitations, private codes, messages and drafts are not saved by the app. Use a trusted keyboard and device lock.
- The native app enables screen-capture protection. Both clients cover inactive screens, close the socket on backgrounding and never post notifications. Foregrounding requests a fresh snapshot. It polls every four seconds when idle; reconnecting fetches state only. Drafts stay in memory per workspace and chat. On an uncertain send, check history before manually sending again.
- Keep both clocks synchronized (60-second tolerance). For failed pairing, check the certificate and relay, create a new invitation and rescan. If the camera was denied, allow it in phone settings. No account, sign-in, push delivery, arbitrary commands, tool approvals or automatic retries of sends.

## v1 transport for integration tests

New pairings also receive `workers` and `tasks`. Worker requests use the current chat `id` and `version` plus `run` for `workerStop`, and `run` and `revision` for `workerPause` and `workerResume`. Never target a replacement run or retry an unconfirmed write automatically. A missing field means the link lacks that capability; `null` means the desktop could not load it.

`workerTitles` is an optional response-only boolean. When true, each worker may include `title` (first stage) and `stageTitle` (when past the first stage). Its optional `checklist` contains `done`, `total` and `live` for the displayed stage only, plus `current` only when live and sharing titles. Each title is one line of at most 64 Unicode code points. Neither consent nor these fields are request arguments. A checklist update need not change the run’s control revision.

If present, `work` provides `canPrompt` and `canStart` with reasons. The composer submits `work` with `text` on these links; a false `canPrompt` blocks submission rather than falling back to `send`. Links without `work` use `send`. After launch review, `workerStart` takes an ordered `steps` array and `workerQueue` takes no extra fields. All require the current chat `id` and `version`. On multi-window links, request `state` with `{ window: row.id }` from `windows`. Include the returned `window` on every mutation except link-wide `unlink`. A window ID lasts only as long as its open workspace. Never reconstruct it from a project name or slot.

Single-window snapshots include `draftScope` (32 lowercase hex characters) instead of `window` and `windows`. It survives a phone reconnect but changes when the desktop window reopens. Use it only to separate local drafts and controls, never as a request field or routing ID. Older desktops may omit it.

A `workerStart` error reply with `rejected: true` means the desktop rejected the stages before dispatch. Correct the request and review it again. A generic error after sending a prompt or launch is not proof of refusal: the action can succeed before the desktop fails to return a snapshot.

`link.mjs` imports no platform modules. Call it from Node 22 after `npm ci` in `mobile/`. The injected socket constructor must implement the WebSocket event properties (`onopen`, `onmessage` with `event.data` as text, `onclose`, `onerror`), `send(text)` and `close()`. Do not enable redirects.

```js
import { randomBytes } from 'node:crypto';
import { createLink } from './link.mjs';

const memory = new Map();
const link = createLink({
  WebSocket: globalThis.WebSocket, randomBytes,
  allowLoopback: true, // Node tests ONLY: ws://127.0.0.1:PORT/v1/<room>
  storage: {
    async getItemAsync(k) { return memory.get(k) ?? null; },
    async setItemAsync(k, value) { memory.set(k, value); },
    async deleteItemAsync(k) { memory.delete(k); },
  },
});
const { host, expires } = link.inspect(qrText); // no connection
// Confirm this host out-of-band first. Pass the six-digit string to a private comparison UI.
const snapshot = await link.pair(qrText, showCode);
const { id, version } = snapshot.chat;
const target = snapshot.window ? { window: snapshot.window } : {};
const action = snapshot.work ? 'work' : 'send';
if (snapshot.work ? snapshot.work.canPrompt : snapshot.chat.canSend) {
  const updated = await link.request(action, { ...target, id, version, text });
}
link.close();                         // cancel pending, keep saved session
const fresh = await link.resume();    // connect + state, null if not linked
const acknowledged = await link.unlink(); // clear locally even if peer unavailable
```

`randomBytes(n)` returns a `Uint8Array` synchronously. Optional `now()` returns integer Unix seconds. `inspect` throws on a bad invitation. `pair` and `resume` resolve to the initial snapshot after the encrypted `state` round trip. `request('state', {})`, `request('new', {id, version})`, `request('select', {id, version, target})`, `request('stop', {id, version})` and `request('send', {id, version, text})` return updated snapshots. Use the current desktop chat ID and version, one operation at a time. Errors reject; never automatically repeat a write, even if delivery is uncertain. `unlink()` resolves to whether the desktop acknowledged revocation; a local storage failure rejects. The app schedules foreground polls and reconnects outside the transport. `close()` is synchronous. Never log invitations, codes, storage, frames or chat contents.
