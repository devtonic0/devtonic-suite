import React, { useEffect, useRef, useState } from 'react';
import { ArrowRight, Clock3, Globe, Monitor, ShieldCheck, X } from 'lucide-react';
import { useStudio } from './bridge.js';
import { address, previewBox, remember } from './browser.mjs';
import './browser.css';

const ports = [3000, 5173, 8000, 8080];

function Preview({ end }) {
  const { call, visible } = useStudio();
  const surface = useRef(null);
  const active = visible.includes('browser');
  useEffect(() => {
    if (!active) return;
    const element = surface.current;
    let last, frame;
    function place() {
      // A dock move can change position without triggering ResizeObserver.
      // Keep the native child out of the way of splitters and modal controls.
      const dock = element.closest('.dock-layout');
      const covered = !element.isConnected || !dock || document.body.classList.contains('dock-dragging')
        || getComputedStyle(element).visibility !== 'visible'
        || !!document.querySelector('dialog[open], html[data-review], .dock-dropdown:not(.dock-dropdown-hidden)');
      const clips = [], toasts = [], updates = [];
      if (!covered) {
        // Minimum pane sizes can overflow the dock at high zoom. The native
        // child doesn't inherit its clipping or that of the nested panes.
        clips.push(dock.getBoundingClientRect());
        for (let node = element.parentElement; node !== dock; node = node.parentElement) {
          if (getComputedStyle(node).overflow !== 'visible') clips.push(node.getBoundingClientRect());
        }
        for (const node of document.querySelectorAll('.layout-toast, .update-notice')) {
          const notices = node.classList.contains('update-notice') ? updates : toasts;
          notices.push(node.getBoundingClientRect());
        }
      }
      const box = previewBox(element.getBoundingClientRect(), window.innerWidth, window.innerHeight, covered,
        { clips, toasts, updates });
      const key = box?.join(',') || '';
      if (last !== key) {
        last = key;
        call('browser.place', { box }).catch(() => { if (last === key) last = undefined; });
      }
      frame = requestAnimationFrame(place);
    }
    place();
    return () => {
      cancelAnimationFrame(frame);
      call('browser.place', { box: null }).catch(() => {});
    };
  }, [active, call]);

  return <div className="panel-body browser-preview">
    <div className="browser-slot" ref={surface} aria-label="Web preview" />
    <footer><span><ShieldCheck size={14}/> Isolated preview</span>
      <button className="icon-action" onClick={end} title="Close the page and clear its site data"><X size={14}/> End preview</button>
    </footer>
  </div>;
}

export default function Browser() {
  const { call } = useStudio();
  const [bar, setBar] = useState('');
  const [recent, setRecent] = useState([]);
  const [opening, setOpening] = useState(false);
  const [error, setError] = useState('');
  const [preview, setPreview] = useState(false);
  const current = useRef(null);

  function end() {
    if (current.current) call('browser.close').catch(() => {});
    current.current = null;
    setOpening(false);
    setPreview(false);
    setBar('');
  }

  useEffect(() => {
    function closed(event) {
      if (event.detail !== 'browser') return;
      end();
      setRecent([]);
      setError('');
    }
    window.addEventListener('studio:tab-closed', closed);
    return () => {
      window.removeEventListener('studio:tab-closed', closed);
      if (current.current) call('browser.close').catch(() => {});
      current.current = null;
    };
  }, [call]);

  async function open(raw) {
    if (current.current) return;
    const url = address(raw);
    if (!url) return setError('Enter an HTTP or HTTPS address without a username or password.');
    const request = {};
    current.current = request;
    setOpening(true);
    setError('');
    setBar(url);
    try {
      if (!await call('browser.open', { url })) throw Error('Could not open this preview.');
      if (current.current !== request) return;
      setRecent(items => remember(items, url));
      setPreview(true);
    } catch (reason) {
      if (current.current !== request) return;
      current.current = null;
      setError(reason.message);
    } finally {
      if (!current.current || current.current === request) setOpening(false);
    }
  }

  if (preview) return <Preview end={end}/>;
  return <div className="panel-body studio-browser">
    <form className="browser-bar" onSubmit={event => { event.preventDefault(); open(bar); }}>
      <label><Globe size={15} />
        <input aria-label="Web address" placeholder="localhost:3000 or https://…" value={bar}
          autoComplete="off" autoCapitalize="off" spellCheck={false} inputMode="url" maxLength={2048}
          onChange={event => { setBar(event.target.value); setError(''); }} />
      </label>
      <button type="submit" className="send-btn" disabled={!bar.trim() || opening}>
        {opening ? 'Opening…' : 'Open'} <ArrowRight size={15} />
      </button>
    </form>
    {error && <div role="alert">{error}</div>}
    <p>Preview a site in this tab. Pages can’t access the Suite bridge.</p>
    <h3><Monitor size={15} />Local servers</h3>
    <div className="browser-targets">{ports.map(port => <button key={port} className="tb-btn" disabled={opening}
      onClick={() => open(`http://localhost:${port}/`)}>localhost:{port}</button>)}</div>
    <h3><Clock3 size={15} />This session
      {recent.length > 0 && <button className="icon-action" onClick={() => setRecent([])}>Clear</button>}
    </h3>
    {!recent.length && <p>No addresses opened from this tab yet.</p>}
    {recent.map(url => <button key={url} className="icon-action browser-recent" disabled={opening}
      title={url} onClick={() => open(url)}><span>{url}</span><ArrowRight /></button>)}
  </div>;
}
