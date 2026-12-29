# Devtonic Suite · Phone

Native iOS and Android companion for one open Suite window. The phone shares its **active chat**. New chat and switching chats also change the selection on the computer. Phone prompts run in **Chat only**, without local tools, file access or permission approvals. The desktop's configured provider receives your turn.

## Build and try it

Use Node 22.24 or a compatible release in `package.json`. This Expo SDK 58 app needs a **native build**, not Expo Go: the Android WebSocket redirect policy is installed at native build time. From `mobile/`:

```sh
npm ci --ignore-scripts
npm test                              # Node wire/session tests + Jest native interaction tests
npm run export                        # iOS + Android Hermes bundles in ignored dist/
npm run android                       # Android Studio / JDK, emulator or authorized phone
npm run ios                           # macOS, Xcode and CocoaPods
```

The run commands generate native projects locally. Rebuild after changing native dependencies or plugins. Use `npm start` for Metro on later launches with the same development build. Real-device installation can require platform signing. The export command alone does not build an APK or IPA. Avoid sensitive projects in developer builds; do not enable remote debugging or traffic logging.

1. Set up an [owner-operated WebSocket relay](../relay/README.md) behind trusted TLS, without redirects. Open a workspace and configure chat in Suite on the computer. Keep it awake.
2. In Suite settings, under **Mobile companion**, choose **Link a phone** and enter the `wss://` relay origin. On the phone tap **Scan QR code** and grant camera access. Use a phone or emulator with a camera that can see the desktop code. No gallery import, clipboard pairing, microphone or photo storage.
3. Check the complete relay host and port before tapping **Connect to relay**. Verify all six digits on both screens, then approve on the computer. The invitation lasts two minutes. Treat the QR like a password: someone who copied it and recorded the pairing exchange could recover the session. Cancel on both devices if anything differs.
4. **Chat** displays recent messages as inert text, sends up to 8,000 characters when idle, and offers Stop when Suite permits it. **History** searches this workspace’s Suite chats, not separate Electron history. **Agents** shows the active conversation, queue count and confirmed checklist, not external workers. **Mission** shows saved progress, phases and upcoming work. Both views can be truncated by the desktop. **Settings** shows the linked workspace, model and provider; display choices reset on app restart. Model setup and approvals remain on the computer.
5. Choose **Settings → Unlink phone** to forget the session. Keep the app open until Suite confirms removal. If the phone reports local removal only, also choose **Unlink phone** in desktop Settings. That can happen if the connection drops or you background the app during unlinking. Switching workspaces, closing the linked window or quitting invalidates the session; remove the old phone link and scan again. There is no persistent cloud inbox.

## Privacy and connection limits

- Both devices connect outbound to the same relay. Content is encrypted with AES-256-GCM and room/direction-bound authentication. The relay can observe traffic size, timing, room IDs and network addresses. Never share or log the QR.
- Only the session URL and rotated session key are saved via Expo SecureStore, using device-only, unlocked access on iOS and Android backup exclusion. The iOS Keychain can outlive uninstall; explicitly unlink. Invitations, private codes, messages and drafts are not saved by the app. Use a trusted keyboard and device lock.
- The app enables native screen-capture protection, covers inactive screens, closes the socket on backgrounding and never posts notifications. Foregrounding requests a fresh snapshot. It polls every four seconds when idle; reconnecting fetches state only. Drafts stay in memory per workspace and chat. On an uncertain send, check history before manually sending again.
- Keep both clocks synchronized (60-second tolerance). For failed pairing, check the certificate and relay, create a new invitation and rescan. If the camera was denied, allow it in phone settings. No account, sign-in, push delivery, arbitrary commands, tool approvals or automatic retries of sends.

## v1 transport for integration tests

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
const updated = await link.request('send', { id, version, text });
link.close();                         // cancel pending, keep saved session
const fresh = await link.resume();    // connect + state, null if not linked
const acknowledged = await link.unlink(); // clear locally even if peer unavailable
```

`randomBytes(n)` returns a `Uint8Array` synchronously. Optional `now()` returns integer Unix seconds. `inspect` throws on a bad invitation. `pair` and `resume` resolve to the initial snapshot after the encrypted `state` round trip. `request('state', {})`, `request('new', {id, version})`, `request('select', {id, version, target})`, `request('stop', {id, version})` and `request('send', {id, version, text})` return updated snapshots. Use the current desktop chat ID and version, one operation at a time. Errors reject; never automatically repeat a write, even if delivery is uncertain. `unlink()` resolves to whether the desktop acknowledged revocation; a local storage failure rejects. The app schedules foreground polls and reconnects outside the transport. `close()` is synchronous. Never log invitations, codes, storage, frames or chat contents.
