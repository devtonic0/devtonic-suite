import { useEffect, useState } from 'react';

// The installed app may be foregrounded much more often than it navigates.
// Never reload a pairing flow, live chat or draft on controllerchange.
export function watchUpdates() {
  const workers = navigator.serviceWorker;
  if (!workers) return;
  workers.register('./sw.js', { updateViaCache: 'none' }).then(registration => {
    const refresh = () => {
      if (!document.hidden) registration.update().catch(() => {});
    };
    document.addEventListener('visibilitychange', refresh);
    window.addEventListener('online', refresh);
  }).catch(() => {}); // The online companion can run without a service worker.
}

export function PhoneBuild({ phone, busy = false }) {
  const build = document.querySelector('meta[name="companion-build"]')?.content;
  const [status, setStatus] = useState('');
  useEffect(() => {
    const workers = navigator.serviceWorker;
    if (!build || !workers) return;
    const ask = () => workers.controller?.postMessage('companion-build');
    function receive(event) {
      if (event.source === workers.controller && event.data?.type === 'companion-build'
        && /^[a-f0-9]{20}$/.test(event.data.build) && event.data.build !== build) setStatus('ready');
    }
    workers.addEventListener('message', receive);
    workers.addEventListener('controllerchange', ask);
    ask();
    return () => {
      workers.removeEventListener('message', receive);
      workers.removeEventListener('controllerchange', ask);
    };
  }, [build]);
  if (!build) return null;
  async function check() {
    setStatus('checking');
    try {
      const registration = await navigator.serviceWorker.getRegistration();
      if (!registration) throw Error();
      await registration.update();
      const worker = registration.installing || registration.waiting;
      if (worker) await new Promise((resolve, reject) => {
        const timeout = setTimeout(reject, 12000);
        const done = () => {
          if (['activated', 'redundant'].includes(worker.state)) clearTimeout(timeout);
          if (worker.state === 'activated') resolve();
          if (worker.state === 'redundant') reject();
        };
        worker.addEventListener('statechange', done);
        done();
      });
      navigator.serviceWorker.controller?.postMessage('companion-build');
      setStatus(value => value === 'ready' ? value : 'current');
    } catch { setStatus('error'); }
  }
  const blocked = busy || phone.hasDrafts();
  return <div className="phone-build">
    <span>Phone build {build.slice(0, 8)}</span>
    {status === 'ready' ? <button disabled={blocked} onClick={() => { if (!phone.hasDrafts()) location.reload(); }}>Reload to update</button>
      : navigator.serviceWorker && <button disabled={status === 'checking'} onClick={check}>
        {status === 'checking' ? 'Checking…' : 'Check for updates'}</button>}
    <span role="status">{status === 'error' ? 'Could not check for updates. Try again when online.'
      : status === 'current' ? 'Up to date on this site.'
        : status === 'ready' && blocked ? 'Finish pending actions and save or clear your drafts before reloading.' : ''}</span>
  </div>;
}
