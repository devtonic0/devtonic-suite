# Devtonic Link relay

The relay forwards encrypted messages between one phone and a Suite window. Both devices connect outbound. Do not forward a port to Suite or publish a desktop bridge.

## Deploy with a provider

Choose **Settings → Mobile companion → Create your own relay** or follow one of these links. Sign in on the provider's site, not in Suite. Check the plan, spending limits and region before confirming. Use **one instance in one region**: both connections must reach the same process. Sleeping plans can take time to wake up.

[See the provider choices in Suite](../docs/images/relay-setup.png)

| Provider | Deploy | Find your address |
| --- | --- | --- |
| [Render](https://render.com/deploy?repo=https://github.com/devtonic0/devtonic-suite) | Review the Blueprint in `render.yaml` and deploy the web service. It requests the free plan with automatic deploys off. | Open the **onrender.com** URL at the top of the service. |
| [Koyeb](https://app.koyeb.com/deploy?type=git&repository=github.com%2Fdevtonic0%2Fdevtonic-suite&branch=main&name=devtonic-relay&builder=dockerfile&ports=8080%3Bhttp%3B%2F) | Review the prefilled Dockerfile, one instance and HTTP port `8080` routed at `/`, then deploy. | Open the **koyeb.app** public domain. |
| [Railway](https://railway.com/new) | [Fork Suite](https://github.com/devtonic0/devtonic-suite/fork) first. Choose **GitHub**, sign in, select your fork and deploy from the repository root. Railway detects the Dockerfile. | Go to **Settings → Networking → Public Networking → Generate Domain** and open the **railway.app** domain. If asked for the target port, use the service's `PORT` (default `8080`). |

1. **Computer:** open the service's public HTTPS URL (not the provider dashboard). The setup page checks a disposable WebSocket connection. Choose **Copy relay address**, then **Settings → Mobile companion → Link a phone** in Suite. Paste the `wss://` address or the site's HTTPS root. Never paste a dashboard URL, token, invitation, `/phone/` or `/health`.
2. **Phone:** If you installed the [Android preview](../mobile/README.md#install-the-android-preview), open it directly. For the web app, open the same public URL and tap **Open phone app**. In Chrome on Android choose **⋮ → Add to Home screen**. In Safari on iPhone choose **Share → Add to Home Screen → Add**. Launch the new icon. Use the web app from **your deployment**: an icon installed from another domain won't work by default.
3. Scan the private code in Suite using the companion. Match the hostname and all six digits before approving. After restarting Suite, open the same saved workspace window to reconnect. Leave this computer awake.

### Updating a hosted companion

The relay image includes the phone app. Restarting the same image does not update it. If deploying from a fork, first sync it with `devtonic0/devtonic-suite` on `main`. Deploy the latest commit from the repository root, keeping the same HTTPS domain. The Render Blueprint has automatic deploys off by default.

Open the public root, not an old bookmark to `/phone/`. Check **Phone build**, choose **Open phone app**, then compare that number with the one on the link screen or under **☰ → Settings**. Choose **Check for updates** and **Reload to update** if offered. If only the app is old, close existing tabs and reopen the installed app. If the root page has no build number, check which commit your provider actually built. Do not clear site storage to update; doing so removes your pairing.

**Trust and cost:** only use a web app from a host you control. A server that provides the phone code can change it. Use the independently built native app if you don't trust the relay with client delivery. The relay is public and does not require a hosting login to forward data; other people can consume your quota. Review provider access logging, spending limits and auto-deploy settings. Keep the image updated. Unlinking a phone does **not** stop charges: remove the service in your provider dashboard when finished.

### Other Docker hosts

Build from the repository root with `docker build -t devtonic-relay .`. Run `docker run --rm -p 127.0.0.1:8787:8080 devtonic-relay` behind a TLS proxy that forwards the entire site, including WebSocket upgrades. The image uses `node server.mjs --hosted`, listens on `0.0.0.0:$PORT` **inside the container** and serves only the public setup page, built `/phone/` assets, `/health` and the relay protocol. No database, app account or provider keys are needed. Keep the original Host and Origin headers intact. The public address page needs HTTPS and tests connectivity, not ownership or authorization.

## Relay only, without a hosted phone app

Use this option with a native client or a separately hosted phone app. Run one small relay on an always-on host with a DNS name and a TLS certificate trusted by both devices.

1. Use Node 22 or newer. In `relay/` run `npm ci --ignore-scripts`, `npm test`, then `npm start`. The process listens on `127.0.0.1:8787` only. Set `PORT` to change it. `GET /health` returns 204.
   To accept the iPhone Home Screen preview, start with `COMPANION_ORIGIN=https://devtonic0.github.io npm start`. For your own build, substitute its exact HTTPS origin (include a nonstandard port, but **no path or trailing slash**). This is opt-in and does not authorize any desktop action. Use a dedicated origin you trust: browser origins do not distinguish separate sites under one hostname. Never use a wildcard. Keep the proxy's original Host and Origin headers intact.
2. Put a WebSocket-aware HTTPS proxy on the same machine. For example, a Caddy site with public DNS and ports 80 and 443 reachable:

   ```caddyfile
   link.example.org {
       reverse_proxy /v1/* 127.0.0.1:8787
   }
   ```

   Replace the example name. Use a dedicated domain. Disable request URL, body and WebSocket logging, including at the CDN. Preserve the original Host and Upgrade headers. Don't redirect `/v1/` or strip its prefix. Allow idle connections for at least 90 seconds.
3. Enter `wss://link.example.org` in the computer's phone settings. No path, query or credentials. Scan the temporary QR in the Devtonic phone app and verify the same code on both screens. The computer must remain awake with that workspace open. Unlink on the computer to revoke access.

## Operational limits

This is a self-hosted preview, not a managed service. The relay accepts connections without an account. Restrict upgrade rates and IPs at the proxy; a private mesh with trusted TLS is preferable for a single team. Use one process: there is no cross-node room registry. An untrusted relay can observe timing, IPs, size and room IDs, drop traffic, or deny service, but the protocol sends the message content encrypted. Don't publish or record the QR. The relay stores no backlog or session keys. Empty rooms disappear when sockets close. A reconnect does not replay missing sends.

The relay caps room count, peers, frame size, queued bytes and message rate. Each room is two peers, not a broadcast channel. This is not a general WebSocket proxy. Do not reuse other applications' domains or cookies here.
