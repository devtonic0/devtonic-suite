import { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { createRoot } from 'react-dom/client';
import { ArrowRight, ChevronDown, LockKeyhole, RefreshCw, ScanQrCode, Share, ShieldCheck, WifiOff } from 'lucide-react';
import { createLink } from '../link.mjs';
import { createSession } from '../session.mjs';
import { browserStorage, scanVideo, watchVisibility } from './browser.mjs';
import { Workspace, Unlink } from './workspace.jsx';
import { PhoneBuild, watchUpdates } from './updates.jsx';
import './phone.css';

function Brand() {
  return <header className="brand"><img src="./icon-180.png" alt=""/>Devtonic<span>Companion</span></header>;
}

function Devices() {
  return <div className="devices" aria-hidden="true">
    <svg viewBox="0 0 300 128" fill="none" stroke="currentColor" strokeWidth="1.55" strokeLinecap="round" strokeLinejoin="round">
      <rect className="screen" x="33" y="20" width="141" height="87" rx="9"/>
      <path className="screen" d="M21 105h165l-5 6H26z"/>
      <path d="M45 34h116M67 35v61" opacity=".22"/>
      <path d="M46 27h1m5 0h1m5 0h1M46 45h12m-12 9h8m-8 9h11" opacity=".6"/>
      <path className="stroke" d="M83 48h48m-48 9h35m-35 9h42" opacity=".6"/>
      <path className="stroke" d="M135 85h65q12 0 12-12V58q0-6 6-6h15" strokeDasharray="3 5" strokeWidth="2.4"/>
      <circle className="fill" cx="135" cy="85" r="4" stroke="none"/>
      <rect className="screen" x="225" y="9" width="51" height="99" rx="11"/>
      <path d="M244 16h13m-12 85h11" opacity=".6"/>
      <path className="stroke" d="M236 48v-7h7m15 0h7v7m0 14v7h-7m-15 0h-7v-7m8-7 4 4 9-10" strokeWidth="2.2"/>
    </svg>
  </div>;
}

function Scanner({ phone, close }) {
  const video = useRef(null);
  useEffect(() => scanVideo(video.current, raw => { close(); phone.review(raw); }, () => {
    close('Camera unavailable. Allow camera access in Safari or iPhone Settings, then try again.');
  }), [phone, close]);
  return <>
    <h1>Scan the desktop code</h1>
    <p>Fit the entire QR code inside the frame.</p>
    <div className="camera"><video ref={video} autoPlay playsInline muted aria-label="Camera preview"/></div>
    <p className="subtle">The camera stays on this device. No image is saved.</p>
    <button className="secondary" onClick={() => close()}>Cancel</button>
  </>;
}

function Welcome({ phone, state }) {
  const [scanner, setScanner] = useState(false);
  const [error, setError] = useState('');
  const standalone = navigator.standalone || matchMedia('(display-mode: standalone)').matches;
  // A status render must not reopen the camera or race a pending permission.
  const close = useRef(message => { setScanner(false); setError(message || ''); }).current;
  if (scanner) return <Scanner phone={phone} close={close}/>;
  return <>
    <Devices/>
    <div><h1>Link your computer</h1><p>Follow open windows, chat and manage workers. Enable project work on your computer only if you want this phone to use its tools.</p></div>
    <ol className="steps surface">
      <li>In Suite, open a saved workspace and go to <strong>Settings → Mobile companion</strong>.</li>
      <li>Choose <strong>Link a phone</strong> and enter the secure relay address.</li>
      <li>Scan the code and compare all six digits before approving on your computer.</li>
    </ol>
    {(error || state.notice) && <p role="alert">{error || state.notice}</p>}
    <button className="primary" onClick={() => { phone.dismiss(); setScanner(true); }}><ScanQrCode/>Scan QR code</button>
    {!standalone && <details className="install">
      <summary><Share/>Install on iPhone<ChevronDown/></summary>
      <p>In Safari, tap Share → Add to Home Screen. Turn on Open as Web App if shown, then tap Add. Open Devtonic from your Home Screen before pairing.</p>
    </details>}
    {standalone && <p className="subtle">This device stays linked until you unlink it in Settings.</p>}
  </>;
}

function Invitation({ phone, state }) {
  const [now, setNow] = useState(() => Math.floor(Date.now() / 1000));
  useEffect(() => {
    const timer = setInterval(() => setNow(Math.floor(Date.now() / 1000)), 1000);
    return () => clearInterval(timer);
  }, []);
  const review = state.status === 'review';
  const left = state.expires - now;
  return <>
    <ShieldCheck className="hero-icon"/>
    <div><h1>{review ? 'Check the relay' : 'Compare the code'}</h1>
      <p>{review ? 'Check the address you entered in Suite. This browser will remember the link until you unlink it. Only continue on a device you trust.' : 'Approve in Suite only if all six digits match. Otherwise, cancel on both devices.'}</p></div>
    <div className="surface invitation"><small>Relay host</small><bdi>{state.host}</bdi>
      {!review && (state.code ? <strong className="digits" aria-label={state.code.split('').join(' ')}>{state.code.slice(0, 3)} {state.code.slice(3)}</strong>
        : <p role="status">Connecting…</p>)}
      <p>{left > 0 ? `Expires in ${left}s` : 'Expired. Cancel and request a new code.'}</p>
    </div>
    {review && <button className="primary" disabled={left <= 0} onClick={phone.confirm}>Connect to relay<ArrowRight/></button>}
    <button className="secondary" onClick={phone.cancel}>Cancel</button>
  </>;
}

function App({ phone }) {
  const state = useSyncExternalStore(phone.subscribe, phone.read);
  const [light, setLight] = useState(false), [large, setLarge] = useState(false);
  useEffect(() => watchVisibility(phone), [phone]);
  useEffect(() => {
    document.documentElement.dataset.theme = light ? 'light' : 'dark';
    document.querySelector('meta[name=theme-color]').content = light ? '#f4f5fa' : '#101116';
  }, [light]);
  if (state.status === 'paused') return null;
  if (state.status === 'online') return <Workspace {...{ state, phone, light, setLight, large, setLarge }}/>;
  return <main className="connect"><Brand/>
    <section className="intro">
      {state.status === 'welcome' ? <Welcome {...{ phone, state }}/>
        : ['review', 'pairing'].includes(state.status) ? <Invitation {...{ phone, state }}/>
        : state.status === 'offline' ? <>
          <WifiOff className="hero-icon"/><h1>Out of reach</h1><p>{state.notice}</p>
          <button className="primary" disabled={state.retrying} onClick={phone.resume}><RefreshCw/>{state.retrying ? 'Reconnecting…' : 'Retry now'}</button>
          <Unlink phone={phone}/>
        </> : <p role="status">{state.status === 'connecting' ? 'Connecting to Suite…' : 'Removing link…'}</p>}
    </section>
    <footer><LockKeyhole/>End-to-end encrypted</footer>
    {['welcome', 'offline'].includes(state.status) && <PhoneBuild phone={phone}/>}
  </main>;
}

const root = document.getElementById('root');
if (window.top !== window.self || !window.isSecureContext) {
  root.textContent = 'Open the HTTPS link directly in Safari to connect.';
} else {
  const phone = createSession(createLink({ WebSocket, storage: browserStorage(),
    randomBytes: length => crypto.getRandomValues(new Uint8Array(length)) }));
  // Hide the previous snapshot synchronously, even if React is suspended by iOS.
  document.addEventListener('visibilitychange', () => { root.hidden = document.hidden; });
  window.addEventListener('pagehide', () => { root.hidden = true; });
  window.addEventListener('pageshow', () => { root.hidden = document.hidden; });
  createRoot(root).render(<App phone={phone}/>);
  watchUpdates();
}
