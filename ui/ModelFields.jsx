import React, { useEffect, useId, useRef, useState, useSyncExternalStore } from 'react';
import { Check, ChevronDown, RefreshCw } from 'lucide-react';
import { useStudio } from './bridge.js';
import { connected, createCatalog, idText, modelOptions, validEndpoint, validModel } from './model-options.mjs';
import './setup.css';

const catalog = createCatalog();
export const resetCodex = catalog.resetCodex;
export function useCatalog() {
  const { call } = useStudio();
  const snapshot = useSyncExternalStore(catalog.subscribe, catalog.getSnapshot);
  useEffect(() => { catalog.load(call); }, [call]);
  return snapshot;
}

export function CatalogNotice({ error, disabled }) {
  const { call } = useStudio();
  return error ? <div role="alert" className="model-warning">{error} <button type="button" className="tb-btn"
    disabled={disabled} onClick={() => catalog.load(call)}>Retry catalog</button></div>
    : <p role="status">Loading built-in providers…</p>;
}

export function openSetup(draft) {
  window.dispatchEvent(new CustomEvent('studio:setup', { detail: draft }));
}

export function modelDraft(entry, setup, chat) {
  return { provider: entry?.id || '', model: modelOptions(entry, setup, chat)[0] || '',
    endpoint: setup.endpoint || 'http://127.0.0.1:11434/v1' };
}

// Expand in the scroll area, not a portal: dock panes clip overlays and native
// modal dialogs make content outside the dialog inert. Focus stays on the input.
function Combo({ label, options, value, onChange, disabled, custom = false, onOpen, revision }) {
  const id = useId();
  const input = useRef(null);
  const active = useRef(null);
  const [expanded, expand] = useState(false);
  const [query, setQuery] = useState(null);
  const [index, setIndex] = useState(-1);
  const [invalid, setInvalid] = useState(false);
  const selected = options.find(item => item.id === value);
  const matches = query ? options.filter(item => `${item.label} ${item.id}`.toLowerCase().includes(query.toLowerCase())) : options;
  const open = expanded && !disabled;
  useEffect(() => { if (open) onOpen?.(); }, [open, onOpen]);
  // An arriving list must not shift a highlighted row under the Enter key.
  useEffect(() => { setIndex(-1); }, [revision]);
  const current = open && matches[index];
  const warning = invalid ? 'Use public IDs only, not keys or URLs.' : custom && value && !validModel(value) ? 'Complete the model ID.' : '';
  useEffect(() => { active.current?.scrollIntoView({ block: 'nearest' }); }, [index, open]);
  function close() {
    expand(false);
    setQuery(null);
    setIndex(-1);
  }
  function choose(item) {
    onChange(item.id);
    setInvalid(false);
    close();
  }
  function edit(text) {
    // Provider search is not a free-form provider ID. Clear the previous
    // destination while typing, so Enter cannot submit an unrelated route.
    if (!idText(custom ? text : text.replace(/ /g, ''))) {
      onChange('');
      close();
      setInvalid(true);
      return;
    }
    setInvalid(false);
    onChange(custom ? text : '');
    setQuery(text);
    expand(true);
    setIndex(custom ? -1 : 0);
  }
  function keyDown(e) {
    if (e.nativeEvent.isComposing) return;
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      expand(true);
      if (matches.length) setIndex(e.key === 'ArrowDown' ? (index + 1) % matches.length : index <= 0 ? matches.length - 1 : index - 1);
    } else if (open && (e.key === 'Escape' || e.key === 'Enter')) {
      e.preventDefault();
      e.stopPropagation();
      if (current && e.key === 'Enter') choose(current);
      else close();
    }
  }
  return <div className="model-field">
    <label htmlFor={id}>{label}</label>
    <div className="model-search">
      <input ref={input} id={id} role="combobox" aria-label={label} aria-expanded={open} aria-autocomplete="list"
        aria-controls={open ? id + '-list' : undefined} aria-activedescendant={current ? `${id}-${index}` : undefined}
        aria-invalid={!!warning} autoComplete="off" autoCapitalize="none" spellCheck={false} disabled={disabled}
        placeholder={custom ? 'Search or type a model ID' : 'Search providers'} value={query ?? selected?.label ?? value}
        onFocus={e => e.target.select()} onClick={() => expand(true)} onChange={e => edit(e.target.value)}
        onKeyDown={keyDown} onBlur={close} />
      <button type="button" tabIndex={-1} disabled={disabled} aria-label={`Show ${custom ? 'models' : 'providers'}`}
        onMouseDown={e => e.preventDefault()} onClick={() => { input.current.focus(); if (open) close(); else expand(true); }}>
        <ChevronDown size={15} aria-hidden />
      </button>
    </div>
    {open && <div className="model-list" role="listbox" id={id + '-list'} aria-label={custom ? 'Models' : 'Providers'}>
      {matches.map((item, i) => <div key={item.id} id={`${id}-${i}`} role="option" aria-selected={value === item.id}
        ref={index === i ? active : null} data-active={index === i} data-value={item.id} title={item.id}
        onMouseDown={e => e.preventDefault()} onClick={() => choose(item)}>
        <span>{item.label}</span>{item.detail && <small>{item.detail}</small>}{value === item.id && <Check size={13} aria-hidden />}
      </div>)}
      {!matches.length && <div role="status">{custom ? 'Type the exact ID to use a custom model.' : 'No matching providers.'}</div>}
    </div>}
    {warning && <span className="model-warning" role="alert">{warning}</span>}
  </div>;
}

export function ProviderField({ entries, value, disabled, onChange }) {
  const { state: { setup } } = useStudio();
  const options = entries.map(entry => ({ id: entry.id, label: entry.label || entry.id,
    detail: entry.kind === 'local' ? 'Local' : connected(entry, setup) ? entry.kind === 'codex' ? 'Signed in' : 'Key saved'
      : entry.kind === 'codex' ? 'Sign in' : 'API key' }));
  return <Combo label="Provider" options={options} value={value} disabled={disabled} onChange={onChange} />;
}

export function ModelField({ entry, value, disabled, onChange }) {
  const { state: { setup, chat }, call } = useStudio();
  const source = entry?.kind === 'key' ? 'public' : entry?.kind === 'codex' && setup.codex ? 'codex' : null;
  const status = useCatalog()[source];
  const refresh = React.useCallback(() => { if (source) catalog.refresh(call, source); }, [call, source]);
  const options = modelOptions(entry, setup, chat).map(id => ({ id, label: id,
    detail: entry.id === setup.provider && id === setup.model ? 'Default' : entry.id === chat.provider && id === chat.model ? 'In use' : '' }));
  return <>
    <Combo key={entry?.id} label="Model ID" options={options} value={value} disabled={disabled || !entry}
      revision={entry?.models} onOpen={refresh} onChange={onChange} custom />
    {source && <div className="model-refresh">
      <span role="status">{status.error || (status.loading ? 'Checking models…' :
        `${source === 'codex' ? 'ChatGPT account' : 'models.dev'} · ${status.updated ? 'Refreshed ' + new Date(status.updated).toLocaleTimeString() : 'Refreshes when opened'}`)}</span>
      <button type="button" className="tb-btn" data-action="refresh-models" disabled={disabled || status.loading}
        onClick={() => catalog.refresh(call, source, true)}><RefreshCw size={13} />Refresh models</button>
    </div>}
  </>;
}

export function EndpointField({ value, disabled, onChange }) {
  const invalid = !validEndpoint(value);
  return <label className="model-field">Local endpoint
    <input aria-label="Local endpoint" spellCheck={false} autoComplete="off" autoCapitalize="none" disabled={disabled}
      aria-invalid={invalid} value={value} onChange={e => onChange(e.target.value)} placeholder="http://127.0.0.1:11434/v1" />
    <span className={invalid ? 'model-warning' : 'model-hint'}>Use http:// with localhost, 127.0.0.1 or [::1], a port and /v1.</span>
  </label>;
}
