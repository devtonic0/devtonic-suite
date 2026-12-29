import React, { memo, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { ArrowLeft, ArrowUpRight, ChevronLeft, ChevronRight, FileCode2, FileImage, FileJson, FileText,
  Folder, FolderOpen, Minus, Plus, RefreshCw, Search, X } from 'lucide-react';
import { useStudio } from './bridge.js';
import { useWorkspaceSettings } from './workspace-settings.mjs';
import { breadcrumbs } from './editor-tools.mjs';
import { FOLDER_LIMIT, MATCH_LIMIT, mapLayout, mapView, PAGE_SIZE, PREVIEW_SIZE, searchSubfolders } from './map-model.mjs';
import './map.css';

// Browsing only lists the current folder and one explicit expansion.
// Never issue a project search: its hit IDs belong to the Code pane.
function useListing(call, path, revision) {
  const [listing, setListing] = useState(null);
  useEffect(() => {
    if (path == null) { setListing(null); return; }
    let current = true;
    function receive(data) {
      if (current) setListing({ path, revision, ...data });
    }
    call('files.list', { path }).then(receive, error => receive({ error: error.message }));
    return () => { current = false; };
  }, [call, path, revision]);
  return listing?.path === path && listing?.revision === revision ? listing : null;
}

function Tool({ label, children, ...props }) {
  return <button className="icon-action" aria-label={label} title={label} {...props}>{children}</button>;
}

function iconFor(item) {
  if (item.folder) return Folder;
  if (/\.(png|gif|jpe?g|svg|webp|ico)$/i.test(item.name)) return FileImage;
  if (/\.(json|ya?ml|toml|xml|csv)$/i.test(item.name)) return FileJson;
  if (/\.(?:[cm]?[jt]sx?|css|html|py|go|rs|rb|java|cpp|c|sh|vue|svelte)$/i.test(item.name)) return FileCode2;
  return FileText;
}

function box({ x, y, w, h }) {
  return { left: x, top: y, width: w, height: h };
}

const initial = { path: '', query: '', expanded: null, page: 0, file: null };
const ProjectMap = memo(function ProjectMap({ project, call, open, visible }) {
  const [view, setView] = useState(initial);
  const [history, setHistory] = useState([]);
  const [revision, refresh] = useState(0);
  const [zoom, setZoom] = useState(100);
  const [width, setWidth] = useState(0);
  const depth = useWorkspaceSettings('mapDepth');
  const pending = useRef(null);
  const [scanning, setScanning] = useState(false);
  const input = useRef(null), stage = useRef(null);
  const { path, expanded, query, file } = view;
  const listing = useListing(call, path, revision);
  const branch = useListing(call, expanded, revision);
  const searching = !!query.trim();
  const scan = view.scan?.depth === depth && view.scan.revision === revision ? view.scan : null;
  const { nodes, total, page } = mapView(listing?.entries || [], view, branch?.entries, scan?.matches);
  const parts = [{ path: '', name: project }, ...(path ? breadcrumbs(path) : [])];
  const graphWidth = Math.min(1080, Math.max(180, width));
  const graph = mapLayout(file ? [file] : nodes, graphWidth, zoom);
  const first = page * PAGE_SIZE;
  const canBack = !!(history.length || query || expanded || path);

  useLayoutEffect(() => {
    const observer = new ResizeObserver(([entry]) => {
      if (entry.contentRect.width) setWidth(Math.floor(entry.contentRect.width));
    });
    observer.observe(stage.current);
    return () => observer.disconnect();
  }, []);
  useLayoutEffect(() => { stage.current.scrollTop = 0; }, [path, page, query, file]);

  function stopScan() {
    pending.current?.abort();
    pending.current = null;
    setScanning(false);
  }
  useLayoutEffect(() => {
    const closed = event => { if (event.detail === 'map') stopScan(); };
    window.addEventListener('studio:tab-closed', closed);
    return () => { window.removeEventListener('studio:tab-closed', closed); stopScan(); };
  }, [visible, query, path, revision, depth]);
  async function searchDeeper() {
    if (!visible || pending.current) return;
    const controller = new AbortController();
    pending.current = controller;
    setScanning(true);
    const result = await searchSubfolders(call, { entries: listing.entries, branch, depth, query }, controller.signal);
    if (pending.current !== controller) return;
    pending.current = null;
    setScanning(false);
    // Keep results with this view so focus → back never starts a new scan.
    setView(current => ({ ...current, page: 0, scan: { ...result, depth, revision } }));
  }

  function focus(item) {
    setHistory(previous => [...previous.slice(-23), view]);
    // A leaf only needs its listed name. Reading it is a separate Code action.
    setView(item.folder ? { ...initial, path: item.path } :
      { ...view, file: { name: item.name, path: item.path }, query: '', scan: null });
    stage.current.focus();
  }
  function back() {
    if (query) setView({ ...view, query: '', page: 0, scan: null });
    else if (history.length) {
      setView(history.at(-1));
      setHistory(history.slice(0, -1));
    } else if (expanded) setView({ ...view, expanded: null });
    else setView({ ...initial, path: parts.at(-2)?.path || '' });
    stage.current.focus();
  }
  function search(value) {
    if (file) setHistory(history.slice(0, -1));
    setView({ ...view, query: value, page: 0, file: null, scan: null });
  }
  function openFile(item) {
    // Code is permanently mounted; it owns dirty-buffer, review and read guards.
    open('code');
    window.dispatchEvent(new CustomEvent('studio:open-file', { detail: { path: item.path } }));
  }
  function scale(delta) {
    setZoom(value => delta ? Math.max(80, Math.min(150, value + delta)) : 100);
  }
  function keys(event) {
    if (event.defaultPrevented || event.nativeEvent.isComposing) return;
    const { key, target } = event;
    const typing = target === input.current;
    const mod = event.ctrlKey || event.metaKey;
    if (canBack && (key === 'Escape' || (event.altKey && key === 'ArrowLeft'))) back();
    else if ((key === '/' && !typing) || (mod && key.toLowerCase() === 'f' && !event.shiftKey)) {
      input.current.focus(); input.current.select();
    } else if (key === 'Enter' && (typing || target === stage.current) && (file || nodes.length)) {
      if (file) openFile(file);
      else if (mod && !nodes[0].folder) openFile(nodes[0]);
      else focus(nodes[0]);
    } else if (key === 'ArrowDown' || key === 'ArrowUp') {
      const choices = [...stage.current.querySelectorAll('.map-node')];
      if (!choices.length) return;
      const index = choices.indexOf(target);
      choices[key === 'ArrowDown' ? (index + 1) % choices.length : index <= 0 ? choices.length - 1 : index - 1].focus();
    } else if (!typing && !mod && ['+', '=', '-', '0'].includes(key)) {
      scale(key === '0' ? 0 : key === '-' ? -10 : 10);
    } else return;
    event.preventDefault();
  }
  function node(item) {
    const Icon = iconFor(item);
    const active = expanded === item.path;
    const expandable = item.folder && !item.parent && !searching;
    const label = `Open ${item.path} in Code`;
    return <div key={item.path} className={`map-card${active ? ' expanded' : ''}`} style={searching ? undefined : box(item)}>
      <button className="map-node" data-path={item.path} title={item.path} aria-label={file ? label : `Focus ${item.path}`}
        onClick={e => file || !item.folder && (e.metaKey || e.ctrlKey) ? openFile(item) : focus(item)}>
        <Icon aria-hidden /><span>{searching ? item.path : item.name}</span>
      </button>
      {expandable && <Tool label={`${active ? 'Collapse' : 'Expand'} ${item.path}`} aria-expanded={active}
        onClick={() => setView({ ...view, page, expanded: active ? null : item.path })}>{active ? <Minus /> : <Plus />}</Tool>}
      {!item.folder && !file && <Tool label={label} onClick={() => openFile(item)}><ArrowUpRight /></Tool>}
    </div>;
  }
  const message = !listing ? 'Loading folder…' : listing.error || (!nodes.length &&
    (scanning ? 'Searching subfolders…' : scan ? 'No matches in the searched folders.' :
      searching ? 'No matches in the loaded folders.' : 'No visible files in this folder.'));
  const preview = expanded && !file && !searching;
  const count = branch?.entries?.length || 0;
  return <section className="panel-body studio-map" onKeyDown={keys} aria-label="Project map">
    <header className="map-tools">
      <Tool label="Back" disabled={!canBack} onClick={back}><ArrowLeft /></Tool>
      <label className="map-search"><Search size={14} />
        <input type="search" ref={input} aria-label="Search loaded files and folders" value={query} maxLength={256}
          placeholder="Find on map…" title="Search loaded names and paths (/)" onChange={e => search(e.target.value)} />
      </label>
      <Tool label="Refresh folder" onClick={() => {
        if (file) setHistory(history.slice(0, -1));
        setView({ ...initial, path }); refresh(n => n + 1);
      }}><RefreshCw /></Tool>
      <div className="map-zoom">
        <Tool label="Zoom out" disabled={zoom === 80} onClick={() => scale(-10)}><Minus /></Tool>
        <Tool label="Reset zoom" onClick={() => scale(0)}>{zoom}%</Tool>
        <Tool label="Zoom in" disabled={zoom === 150} onClick={() => scale(10)}><Plus /></Tool>
      </div>
    </header>
    <nav className="map-path" aria-label="Map location">
      {parts.map((part, i) => <React.Fragment key={part.path}>
        {i > 0 && <ChevronRight size={13} />}
        {i === parts.length - 1 ? <strong title={path || project}>{part.name}</strong> :
          <button title={part.path || project} onClick={() => focus({ ...part, folder: true })}>{part.name}</button>}
      </React.Fragment>)}
      {listing?.limited && <span>Limited listing</span>}
    </nav>
    {searching && listing?.entries?.some(item => item.folder) && <div className="map-preview">
      <span role="status">{scanning ? 'Searching…' : scan ?
        `${scan.scanned} ${scan.scanned === 1 ? 'folder' : 'folders'}${scan.limited ? ' · Partial results' : ''}` : `Up to ${depth} levels`}</span>
      <button type="button" disabled={!!expanded && !branch} onClick={scanning ? stopScan : searchDeeper}
        title={scanning ? 'Stop search' : `Up to ${depth} levels · ${FOLDER_LIMIT} subfolders, ${MATCH_LIMIT} additional matches maximum`}>
        {scanning ? 'Stop' : scan ? 'Search again' : 'Search subfolders'}
      </button>
    </div>}
    <div ref={stage} className="map-stage" tabIndex={0} role="group" aria-label="Project nodes" style={{ fontSize: `${zoom * .12}px` }}>
      {message ? <div className="map-empty" role="status">{message}
        {searching && <button className="tb-btn" onClick={() => search('')}>Clear search</button>}
      </div> : searching ? <div className="map-results">{nodes.map(node)}</div> :
        <div className={`map-graph${graph.compact ? ' compact-map' : ''}`} style={{ width: graphWidth, height: graph.height }}>
          <svg className="map-links" aria-hidden="true">{graph.nodes.map(item => <path key={item.path} d={item.link} />)}</svg>
          <div className="map-hub" style={box(graph.hub)}><FolderOpen />
            <strong title={path || project}>{file ? file.path.split('/').at(-2) || project : parts.at(-1).name}</strong>
          </div>
          {graph.nodes.map(node)}
        </div>}
      {file && <div className="map-focus"><span>{file.path}</span>
        <button className="tb-btn" onClick={() => openFile(file)}>Open in Code <ArrowUpRight size={14} /></button>
        <Tool label="Exit focus" onClick={back}><X /></Tool>
      </div>}
    </div>
    {preview && <div className="map-preview" role="status">{!branch ? 'Loading branch…' : branch.error ||
      `Showing ${Math.min(count, PREVIEW_SIZE)} of ${count}${branch.limited ? '+' : ''} items`}
      <button onClick={() => focus({ path: expanded, folder: true })}>Focus folder</button></div>}
    {!file && <footer className="map-footer">
      <span role="status">{total > PAGE_SIZE ? `${first + 1}–${Math.min(total, first + PAGE_SIZE)} of ` : ''}{total} {searching ? 'matches' : 'items'}</span>
      <span className="map-hint">{searching ? 'Enter to focus · Esc to clear' : 'Select to focus · / to search · Esc to go back'}</span>
      {total > PAGE_SIZE && <div>
        <Tool label="Previous page" disabled={!page} onClick={() => setView({ ...view, expanded: searching ? expanded : null, page: page - 1 })}><ChevronLeft /></Tool>
        <Tool label="Next page" disabled={first + PAGE_SIZE >= total} onClick={() => setView({ ...view, expanded: searching ? expanded : null, page: page + 1 })}><ChevronRight /></Tool>
      </div>}
    </footer>}
  </section>;
});

export default function MapPanel() {
  const { call, state, open, pick, visible = [] } = useStudio();
  if (!state.project) return <div className="panel-body"><div className="editor-start">
    <FolderOpen /><h2>Project map</h2><p>Open a folder to explore its files.</p>
    <button className="tb-btn" onClick={pick}>Open folder</button>
  </div></div>;
  return <ProjectMap key={state.epoch} project={state.project} call={call} open={open} visible={visible.includes('map')} />;
}
