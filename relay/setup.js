// Derive the public origin from the browser, never from a forwarded header or query.
const address = document.querySelector('input');
const copy = document.querySelector('button');
const statusLine = document.querySelector('[role=status]');
const app = document.querySelector('a');

// This page is outside /phone/ and can read the actual deployed build even
// when an older companion still serves every request from its own cache.
async function checkPhone() {
  const label = document.getElementById('phone-build');
  try {
    const response = await fetch('/phone/index.html', { cache: 'no-store' });
    if (!response.ok) throw Error();
    const build = (await response.text()).match(/name="companion-build" content="([a-f0-9]{20})"/)?.[1];
    if (!build) throw Error();
    label.textContent = `Phone build ${build.slice(0, 8)}`;
    const registration = await navigator.serviceWorker?.getRegistration('/phone/');
    if (registration?.scope === app.href) {
      await registration.update();
      const next = registration.installing || registration.waiting;
      if (next) await new Promise(resolve => {
        const done = () => {
          if (['activated', 'redundant'].includes(next.state)) resolve();
        };
        next.addEventListener('statechange', done);
        done();
      });
    }
  } catch {
    label.textContent = 'Could not verify the phone update. Check your deployment and reload.';
  }
}

function check() {
  if (location.protocol !== 'https:' || !window.isSecureContext || window.top !== window.self) {
    address.placeholder = 'HTTPS required';
    statusLine.textContent = 'Open the public HTTPS domain directly, not a dashboard preview or internal URL.';
    app.hidden = true;
    return;
  }
  const origin = 'wss://' + location.host;
  const ready = checkPhone();
  app.addEventListener('click', async event => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    await Promise.race([ready, new Promise(resolve => setTimeout(resolve, 5000))]);
    location.assign(app.href);
  });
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
