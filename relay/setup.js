// Derive the public origin from the browser, never from a forwarded header or query.
const address = document.querySelector('input');
const copy = document.querySelector('button');
const statusLine = document.querySelector('[role=status]');
const app = document.querySelector('a');

function check() {
  if (location.protocol !== 'https:' || !window.isSecureContext || window.top !== window.self) {
    address.placeholder = 'HTTPS required';
    statusLine.textContent = 'Open the public HTTPS domain directly, not a dashboard preview or internal URL.';
    app.hidden = true;
    return;
  }
  const origin = 'wss://' + location.host;
  // This temporary room has no invitation, pairing key or application traffic.
  const socket = new WebSocket(`${origin}/v1/${crypto.randomUUID().replaceAll('-', '')}`);
  const timeout = setTimeout(() => socket.close(), 10000);
  socket.onopen = () => {
    socket.close();
    address.value = origin;
    copy.disabled = false;
    statusLine.textContent = 'Secure WebSocket connected. No phone is paired by this check.';
    statusLine.className = 'ready';
  };
  socket.onclose = () => {
    clearTimeout(timeout);
    if (address.value) return;
    address.placeholder = 'Relay unavailable';
    statusLine.textContent = 'Could not connect. Check that WebSockets are enabled and reload after deployment finishes.';
  };
}

address.onclick = () => address.select();
copy.onclick = async () => {
  try {
    await navigator.clipboard.writeText(address.value);
    statusLine.textContent = 'Copied. Paste this address in Link a phone on your computer.';
  } catch {
    address.select();
    statusLine.textContent = 'Address selected. Use your device’s Copy command.';
  }
};
check();
