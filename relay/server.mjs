// An ephemeral, two-peer ciphertext relay. No request logging, persistence or offline delivery.
import { createServer } from 'node:http';
import { pathToFileURL } from 'node:url';
import { WebSocket, WebSocketServer } from 'ws';

const MAX_FRAME = 524288;
const envelope = /^(?:[0-9a-f]{2})+$/;

export function createRelay({ maxRooms = 256, burst = 24, webOrigin } = {}) {
  // No cross-origin browser client by default. Keep the exact public app
  // origin separate from the relay's Host header and from the room URL.
  if (webOrigin !== undefined && (typeof webOrigin !== 'string' || !URL.canParse(webOrigin)
      || !webOrigin.startsWith('https://') || new URL(webOrigin).origin !== webOrigin)) {
    throw new Error('COMPANION_ORIGIN must be a single HTTPS origin, without a path');
  }
  const rooms = new Map();
  const connections = new WebSocketServer({ noServer: true, perMessageDeflate: false, maxPayload: MAX_FRAME });
  const server = createServer({ headersTimeout: 10000, requestTimeout: 15000 }, (req, res) => {
    res.writeHead(req.method === 'GET' && req.url === '/health' ? 204 : 404, { 'Cache-Control': 'no-store' });
    res.end();
  });
  server.maxConnections = 2 * maxRooms + 16;
  server.on('upgrade', (req, socket, head) => {
    const reject = code => socket.end(`HTTP/1.1 ${code} Rejected\r\nConnection: close\r\nContent-Length: 0\r\n\r\n`);
    const path = req.url;
    if (!/^\/v1\/[a-f0-9]{32}$/.test(path)) return reject(404);
    // Some native WebSocket stacks add the equivalent HTTPS origin.
    const origin = req.headers.origin;
    if (origin !== undefined && origin !== `https://${req.headers.host}` && origin !== webOrigin) return reject(403);
    const peers = rooms.get(path) ?? new Set();
    if (!peers.size && rooms.size >= maxRooms) return reject(503);
    if (peers.size >= 2) return reject(409);
    connections.handleUpgrade(req, socket, head, ws => {
      rooms.set(path, peers);
      peers.add(ws);
      let rate = burst, last = performance.now();
      ws.alive = true;
      ws.on('pong', () => { ws.alive = true; });
      ws.on('error', () => ws.terminate());
      ws.on('close', () => {
        peers.delete(ws);
        if (!peers.size) rooms.delete(path);
      });
      ws.on('message', (data, binary) => {
        const now = performance.now();
        rate = Math.min(burst, rate + (now - last) / 250) - 1;
        last = now;
        if (rate < 0 || binary || data.length < 58 || !envelope.test(data.toString())) {
          ws.close(1008);
          return;
        }
        for (const other of peers) {
          if (other === ws || other.readyState !== WebSocket.OPEN) continue;
          if (other.bufferedAmount > MAX_FRAME * 2) other.terminate();
          else other.send(data, { binary: false });
        }
      });
    });
  });
  const heartbeat = setInterval(() => {
    for (const ws of connections.clients) {
      if (!ws.alive) ws.terminate();
      else if (ws.readyState === WebSocket.OPEN) {
        ws.alive = false;
        ws.ping();
      }
    }
  }, 30000);
  heartbeat.unref();
  server.shutdown = () => {
    clearInterval(heartbeat);
    for (const ws of connections.clients) ws.terminate();
    connections.close();
    server.close();
  };
  return server;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const port = Number(process.env.PORT ?? '8787');
  if (!Number.isInteger(port) || port < 1 || port > 65535) throw new Error('Invalid PORT');
  const server = createRelay({ webOrigin: process.env.COMPANION_ORIGIN });
  server.listen(port, '127.0.0.1', () => console.info(`Link relay: 127.0.0.1:${port} (TLS proxy required)`));
  process.once('SIGINT', server.shutdown);
  process.once('SIGTERM', server.shutdown);
}
