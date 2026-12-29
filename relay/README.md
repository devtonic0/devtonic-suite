# Devtonic Link relay

Run one small relay on an always-on host with a DNS name and a TLS certificate trusted by both devices. The laptop and phone both dial out. Do not forward a port to Suite, expose a desktop bridge, or run the relay in place of an authenticated shell.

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
