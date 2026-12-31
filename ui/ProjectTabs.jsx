import React, { useEffect, useRef, useSyncExternalStore } from 'react';
import { Folder, Plus, X } from 'lucide-react';
import { useStudio } from './bridge.js';
import './project-tabs.css';

// A workspace change remounts App, not the native strip's snapshot. Only
// the foreground WebView gets updates, including a fresh one on selection.
let snapshot = { items: [], active: null };
const subscribe = callback => {
  window.addEventListener('studio:project-tabs', callback);
  return () => window.removeEventListener('studio:project-tabs', callback);
};
window.showProjectTabs = next => {
  snapshot = next;
  window.dispatchEvent(new Event('studio:project-tabs'));
};

export default function ProjectTabs() {
  const { act, notify } = useStudio();
  const { items, active } = useSyncExternalStore(subscribe, () => snapshot);
  const current = useRef(null);
  useEffect(() => {
    current.current?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }, [active, items.length]);
  useEffect(() => {
    window.projectTabError = notify;
    return () => { delete window.projectTabError; };
  }, [notify]);
  useEffect(() => {
    function shortcut(event) {
      if (event.defaultPrevented || event.altKey || event.isComposing || document.querySelector('dialog[open]')
          || !(event.ctrlKey || event.metaKey)) return;
      const key = event.key.toLowerCase();
      if (key === 't' && event.shiftKey) {
        if (!event.repeat) act('tabs.new');
      } else if (items.length > 1 && key === 'tab') {
        const index = items.findIndex(item => item.id === active);
        const next = (index + items.length + (event.shiftKey ? -1 : 1)) % items.length;
        if (!event.repeat) act('tabs.select', { id: items[next].id });
      } else if (items.length > 1 && key === 'w' && !event.shiftKey) {
        if (!event.repeat) act('tabs.close', { id: active });
      } else return;
      event.preventDefault();
    }
    window.addEventListener('keydown', shortcut);
    return () => window.removeEventListener('keydown', shortcut);
  }, [act, items, active]);
  if (!items.length) return null;
  return <nav className="project-tabs" aria-label="Project tabs">
    <div className="project-tabs-scroll">
      {items.map(({ id, label, dirty, busy, attention }) => {
        const selected = id === active;
        const name = items.some(item => item.id !== id && item.label === label) ? `${label} · ${id}` : label;
        const title = [name, attention ? 'Needs review' : busy && 'Working', dirty && 'Unsaved changes'].filter(Boolean).join(' · ');
        return <div key={id} className="project-tab" data-selected={selected} ref={selected ? current : null}>
          <button className="project-tab-select" aria-current={selected ? 'page' : undefined} title={title} aria-label={title}
            onClick={() => !selected && act('tabs.select', { id })}>
            <Folder size={14} /> <span>{name}</span>
            {dirty && <i className="unsaved" aria-hidden="true" />}
            {attention ? <small>Review</small> : busy && <i className="working" aria-hidden="true" />}
          </button>
          {items.length > 1 && <button className="project-tab-close" aria-label={`Close project tab ${name}`}
            title={`Close project tab ${name}`} onClick={() => act('tabs.close', { id })}><X size={13} /></button>}
        </div>;
      })}
    </div>
    <button className="project-tab-new" title="New project tab (Ctrl/Cmd Shift T)" aria-label="New project tab"
      onClick={() => act('tabs.new')}><Plus size={16} />{items.length === 1 && 'New tab'}</button>
  </nav>;
}
