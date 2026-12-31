import React, { forwardRef, memo, useCallback, useEffect, useImperativeHandle, useLayoutEffect, useRef, useState } from 'react';
import { ChevronDown, ChevronRight, FileCode2, FileSearch, FolderOpen, History, LockKeyhole, PanelLeft,
  RefreshCw, RotateCcw, Save, Search, TriangleAlert, WrapText, X } from 'lucide-react';
import { Compartment, EditorState } from '@codemirror/state';
import { EditorView, drawSelection, highlightActiveLine, highlightActiveLineGutter,
  highlightSpecialChars, keymap, lineNumbers, tooltips } from '@codemirror/view';
import { defaultKeymap, history, historyKeymap, indentWithTab } from '@codemirror/commands';
import { closeBrackets, closeBracketsKeymap } from '@codemirror/autocomplete';
import { bracketMatching, defaultHighlightStyle, foldGutter, foldKeymap, indentOnInput, indentUnit,
  syntaxHighlighting } from '@codemirror/language';
import { findNext, findPrevious, highlightSelectionMatches, openSearchPanel, searchKeymap } from '@codemirror/search';
import { oneDark } from '@codemirror/theme-one-dark';
import { diagnosticCount } from '@codemirror/lint';
import { useStudio } from './bridge.js';
import { useWorkspaceSettings, workspace } from './workspace-settings.mjs';
import { currentLanguage, editorLanguage } from './editor-language.mjs';
import { predictions } from './editor-completions.mjs';
import { errorLimit, inspectError, nextError } from './editor-diagnostics.mjs';
import { breadcrumbs, cursorPosition, editorSnapshot, lineAnchor, rememberFile, restoreOffset } from './editor-tools.mjs';
import './code.css';

const palette = new Compartment();
const access = new Compartment();
const preferences = new Compartment();
export function editorOptions({ tabSize, indentSize, wrap, lineNumbers: numbers }) {
  return [EditorState.tabSize.of(tabSize), indentUnit.of(' '.repeat(indentSize)),
    wrap ? EditorView.lineWrapping : [], numbers ? lineNumbers() : []];
}
const colors = theme => theme === 'dark' ? oneDark : syntaxHighlighting(defaultHighlightStyle);
const permissions = locked => [EditorState.readOnly.of(locked), EditorView.editable.of(!locked), predictions(locked)];

function lock(view, locked) {
  if (view && view.state.readOnly !== locked) {
    view.dispatch({ effects: access.reconfigure(permissions(locked)) });
  }
}

function syncDirty(buffer, doc) {
  const dirty = !doc.eq(buffer.saved);
  if (dirty === buffer.dirty) return;
  buffer.dirty = dirty;
  buffer.studio.markDirty('code', dirty);
}

function rememberEditor(buffer) {
  clearTimeout(buffer.cursorTimer);
  if (!buffer.file || !buffer.studio.state.workspace.slot || !buffer.view) return;
  const cursor = buffer.view.state.selection.main.head;
  buffer.studio.saveView({ editor: editorSnapshot(buffer.file, cursor, buffer.recent) });
}

// Replacing the entire state resets undo history between files. A theme change,
// a verified save or a dock switch must never replace the editor's live text.
function display(buffer, parent, data, needle) {
  const { path, text, line } = data;
  const state = EditorState.create({ doc: text, extensions: [
    preferences.of(buffer.options), highlightSpecialChars(), history(), foldGutter(), drawSelection(),
    highlightActiveLine(), highlightActiveLineGutter(), highlightSelectionMatches(),
    indentOnInput(), bracketMatching(), closeBrackets(), editorLanguage(path, text),
    tooltips({ position: 'absolute', tooltipSpace: view => view.dom.getBoundingClientRect() }),
    keymap.of([indentWithTab, ...closeBracketsKeymap, ...defaultKeymap, ...searchKeymap,
      ...historyKeymap, ...foldKeymap]),
    palette.of(colors(buffer.studio.theme)), access.of(permissions(!!buffer.studio.state.review.locked)),
    EditorView.contentAttributes.of({ 'aria-label': path, tabindex: '0' }),
    EditorState.changeFilter.of(tr => !tr.startState.readOnly),
    EditorView.updateListener.of(update => {
      if (update.docChanged) syncDirty(buffer, update.state.doc);
      if (update.selectionSet || update.docChanged || diagnosticCount(update.startState) !== diagnosticCount(update.state)) {
        buffer.cursor.current?.update(update.state);
      }
      if (update.selectionSet || update.docChanged) {
        clearTimeout(buffer.cursorTimer);
        buffer.cursorTimer = setTimeout(() => rememberEditor(buffer), 350);
      }
    }),
  ] });
  if (buffer.view) buffer.view.setState(state);
  else buffer.view = new EditorView({ parent, state });
  const view = buffer.view;
  view.scrollDOM.scrollTop = view.scrollDOM.scrollLeft = 0;
  if (line != null) {
    // Use editor offsets (UTF-16), not Python character counts.
    const row = state.doc.line(line);
    const anchor = row.from + row.text.indexOf(needle);
    view.dispatch({ selection: { anchor, head: anchor + needle.length },
      effects: EditorView.scrollIntoView(anchor, { y: 'center' }) });
  } else buffer.cursor.current?.update(state);
  return state.doc;
}

// List only expanded folders. Don't redraw hundreds of rows on each keystroke
// in the search box or the chat composer in the adjacent pane.
const Directory = memo(function Branch({ path = '', depth = 0, reveal, ...tree }) {
  const { call, notify, refresh, selected, blocked, onOpen } = tree;
  const target = useRef(null);
  const [data, setData] = useState(null);
  const [expanded, setExpanded] = useState(new Set());
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let current = true;
    call('files.list', { path }).then(reply => {
      if (current) setData(reply);
    }).catch(error => {
      if (!current) return;
      setData({ error: error.message });
      notify(error.message);
    });
    return () => { current = false; };
  }, [path, refresh, retry, call, notify]);

  // Follow just the requested branch as its listings arrive. Revealing a
  // breadcrumb never opens a file or changes the editor's revision.
  useLayoutEffect(() => {
    if (!reveal || !data) return;
    const child = data.entries?.find(item => item.path === reveal.path || reveal.path.startsWith(item.path + '/'));
    if (!child) {
      reveal.done();
      if (!data.error) notify('Path not visible in the tree. Try refreshing files.');
      return;
    }
    if (child.folder) setExpanded(previous => new Set(previous).add(child.path));
    if (target.current) {
      if (document.activeElement === reveal.source) target.current.focus({ preventScroll: true });
      target.current.scrollIntoView({ block: 'nearest', inline: 'nearest' });
      reveal.done();
    }
  }, [data, reveal, notify]);

  function toggle(child) {
    setExpanded(previous => {
      const next = new Set(previous);
      if (next.has(child)) next.delete(child);
      else next.add(child);
      return next;
    });
  }

  if (!data) return <div className="tree-hint">Reading folder…</div>;
  if (data.error) return <div className="tree-hint">{data.error}
    <button className="tb-btn" onClick={() => setRetry(n => n + 1)}>Retry</button></div>;
  return <>
    {data.entries.map(item => {
      const open = expanded.has(item.path);
      const Arrow = open ? ChevronDown : ChevronRight;
      return <React.Fragment key={item.path}>
        <button className={`ft-item${selected === item.path ? ' sel' : ''}`} data-path={item.path}
          ref={reveal?.path === item.path ? target : null}
          style={{ paddingLeft: 10 + depth * 14 }} title={item.path}
          aria-expanded={item.folder ? open : undefined} aria-current={selected === item.path || undefined}
          disabled={!item.folder && blocked} onClick={() => item.folder ? toggle(item.path) : onOpen({ path: item.path })}>
          {item.folder ? <Arrow size={12} aria-hidden /> : <span className="tree-indent" />}{item.name}
        </button>
        {item.folder && open && <Directory path={item.path} depth={depth + 1} {...tree}
          reveal={reveal?.path.startsWith(item.path + '/') ? reveal : null} />}
      </React.Fragment>;
    })}
    {!data.entries.length && !data.limited && <div className="tree-hint">No visible files</div>}
    {data.limited && <div className="tree-hint">Only the first 500 entries were checked.</div>}
  </>;
});

const Explorer = memo(forwardRef(function Explorer({ visible, opening, ...tree }, ref) {
  const { call, notify, blocked, onOpen } = tree;
  const input = useRef(null);
  const active = useRef(null);
  const sequence = useRef(0);
  const [refresh, setRefresh] = useState(0);
  const [reveal, setReveal] = useState(null);
  const [request, setRequest] = useState({ query: '', names: false, seq: 0 });
  const [result, setResult] = useState(null);
  const [index, setIndex] = useState(0);
  const { query, names, seq } = request;
  const searching = !!query.trim();

  function change(value, mode = names, immediate = false) {
    if (opening) return;
    setRequest({ query: value, names: mode, seq: ++sequence.current, immediate });
    setResult(null);
    setIndex(0);
  }
  function focus(mode) {
    if (opening) return;
    if (mode !== names) change('', mode);
    requestAnimationFrame(() => { input.current?.focus(); input.current?.select(); });
  }
  useImperativeHandle(ref, () => ({ focus, refresh: () => setRefresh(n => n + 1), reveal(path) {
    if (opening) return;
    if (query) change('');
    setReveal({ path, source: document.activeElement, done: () => setReveal(null) });
  } }));

  useEffect(() => {
    if (!searching) return;
    let current = true;
    const timer = setTimeout(async () => {
      try {
        const data = await call('files.search', { seq, query, names });
        if (current && seq === sequence.current) setResult(data);
      } catch (error) {
        if (!current || seq !== sequence.current) return;
        setResult({ error: error.message });
        notify(error.message);
      }
    }, request.immediate ? 0 : names ? 140 : 300);
    return () => { current = false; clearTimeout(timer); };
  }, [request]);

  useEffect(() => { active.current?.scrollIntoView({ block: 'nearest' }); }, [index, result]);
  function select(i) {
    if (!blocked && seq === sequence.current && result?.hits?.[i]) {
      onOpen({ search: result.search, index: i }, { needle: query });
    }
  }
  function navigate(event) {
    if (event.nativeEvent.isComposing || opening) return;
    const count = result?.hits?.length;
    if (event.key === 'Escape') change('');
    else if (event.key === 'Enter' && searching) {
      if (count) select(index);
      else change(query, names, true);
    } else if (count && (event.key === 'ArrowDown' || event.key === 'ArrowUp')) {
      setIndex(i => (i + (event.key === 'ArrowDown' ? 1 : -1) + count) % count);
    } else return;
    event.preventDefault();
    event.stopPropagation();
  }

  const mode = names ? 'Search code (Ctrl+Shift+F)' : 'Quick Open (Ctrl+P)';
  const hint = names ? 'Quick Open · relative path, ignore case' : 'Search saved files · literal text, match case';
  return <aside className="file-tree" hidden={!visible} aria-label="Project files">
    <div className="tree-search">
      <button className="tree-mode" title={mode} aria-label={mode} disabled={opening} onClick={() => focus(!names)}>
        {names ? <FileSearch size={14} /> : <Search size={14} />}
      </button>
      <input ref={input} value={query} aria-label={names ? 'Quick Open' : 'Search code'} title={hint}
        placeholder={names ? 'Quick Open…' : 'Search code…'} readOnly={opening} spellCheck={false} autoComplete="off"
        onChange={event => change(event.target.value)} onKeyDown={navigate} />
      {query ? <button className="icon-action" aria-label="Clear search" title="Clear search" disabled={opening}
        onClick={() => { change(''); input.current.focus(); }}><X /></button>
        : <button className="icon-action" aria-label="Refresh files" title="Refresh files"
          onClick={() => setRefresh(n => n + 1)}><RefreshCw /></button>}
    </div>
    <div className="tree-scroll" hidden={searching}>
      <Directory refresh={refresh} reveal={reveal} {...tree} />
    </div>
    {searching && <div className="tree-scroll">
      {!result ? <div className="tree-hint" role="status">Searching saved files…</div>
        : result.error ? <div className="tree-hint">{result.error}
          <button className="tb-btn" disabled={opening} onClick={() => change(query, names, true)}>Retry</button></div>
        : <>
          <div className="hits-count" role="status">{result.hits.length || 'No'} {result.hits.length === 1 ? 'result' : 'results'}</div>
          {result.limit && <div className="tree-hint">Limit: {result.limit}</div>}
          {result.skipped && <div className="tree-hint">Some items skipped</div>}
          {result.hits.map((hit, i) => <button key={i} ref={index === i ? active : null}
            className={`ft-item hit-item${index === i ? ' sel' : ''}`} disabled={blocked}
            data-path={hit.path} title={hit.path} onClick={() => { setIndex(i); select(i); }}>
            <span className="hit-file">{hit.path}{hit.line != null && `:${hit.line}`}</span>
            {hit.preview && <span className="hit-text">{hit.preview}</span>}
          </button>)}
        </>}
    </div>}
  </aside>;
}));

// Keep cursor updates local: moving through the document shouldn't render
// the explorer, toolbar or the workspace on every keystroke.
const LineControl = forwardRef(function LineControl({ view, opening }, ref) {
  const [position, setPosition] = useState(() => cursorPosition(view.state));
  const language = currentLanguage(view.state);
  const count = diagnosticCount(view.state);
  const errors = `${count}${count === errorLimit ? '+' : ''} ${count === 1 ? 'error' : 'errors'}`;
  const [visible, setVisible] = useState(false);
  const [invalid, setInvalid] = useState(false);
  const input = useRef(null);
  function show() {
    if (opening || view.composing) return;
    setVisible(true);
    input.current?.focus();
    input.current?.select();
  }
  function close() {
    setVisible(false);
    setInvalid(false);
    view.focus();
  }
  useImperativeHandle(ref, () => ({ show, update: state => setPosition(cursorPosition(state)) }));
  useLayoutEffect(() => {
    if (opening) { setVisible(false); setInvalid(false); }
  }, [opening]);
  function jump(event) {
    event.preventDefault();
    const anchor = lineAnchor(view.state.doc, input.current.value);
    if (anchor == null) {
      setInvalid(true);
      input.current.focus();
      return;
    }
    view.dispatch({ selection: { anchor }, effects: EditorView.scrollIntoView(anchor, { y: 'center' }) });
    close();
  }
  return <>
    <span className="code-language" title={`Detected language · ${language.checked ? 'Local syntax checks' : 'No syntax checks'}`}>
      {language.name}</span>
    {count > 0 && <button className="code-problems" aria-label={`${errors} · Go to next error`}
      title="Go to next error" disabled={opening} onClick={() => nextError(view)}>
      <TriangleAlert size={12} aria-hidden />{errors}</button>}
    <button className="code-position" aria-label={`Go to line, line ${position.line}, column ${position.column}`}
      title="Go to line (Ctrl/Cmd+G)" aria-keyshortcuts="Control+g Meta+g" disabled={opening}
      aria-expanded={visible} onClick={show}>Ln {position.line}, Col {position.column}</button>
    {visible && <form className="code-goto" onSubmit={jump} onKeyDown={event => {
      if (event.key === 'Escape' && !event.nativeEvent.isComposing) {
        event.preventDefault(); event.stopPropagation(); close();
      }
    }}>
      <label>Go to line<input ref={input} autoFocus spellCheck={false} autoComplete="off"
        placeholder="Line:column" aria-invalid={invalid} defaultValue={`${position.line}:${position.column}`}
        onFocus={event => event.target.select()} onChange={() => setInvalid(false)} /></label>
      <button className="tb-btn" type="submit">Go</button>
      <button className="icon-action" type="button" aria-label="Close Go to line" onClick={close}><X /></button>
      {invalid && <small role="alert">Enter a line from 1 to {view.state.doc.lines}, optionally followed by :column.</small>}
    </form>}
  </>;
});

function RecentFiles({ dialog, paths, current, onOpen, clear }) {
  function navigate(event) {
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
    event.preventDefault();
    const items = Array.from(dialog.current.querySelectorAll('.recent-file'));
    const index = items.indexOf(document.activeElement);
    const step = event.key === 'ArrowDown' ? 1 : -1;
    items[(index + step + items.length) % items.length]?.focus();
  }
  return <dialog className="code-recents" ref={dialog} aria-label="Recent files" onKeyDown={navigate}
    onClick={event => { if (event.target === dialog.current) dialog.current.close(); }}>
    <header><History size={15} aria-hidden />Recent files
      <button className="tb-btn" aria-label="Clear recent files" onClick={() => { dialog.current.close(); clear(); }}>Clear</button>
      <button className="icon-action" aria-label="Close recent files" onClick={() => dialog.current.close()}><X /></button>
    </header>
    <div>{paths.map(path => <button key={path} className="recent-file" data-path={path} title={path}
      aria-current={path === current || undefined} onClick={() => { dialog.current.close(); onOpen({ path }); }}>
      <FileCode2 size={14} aria-hidden /><span>{path}</span>{path === current && <small>Current</small>}
    </button>)}</div>
  </dialog>;
}

export default function Code() {
  const studio = useStudio();
  const { state, pick, theme, dirty } = studio;
  const locked = !!state.review.locked;
  const host = useRef(null);
  const explorer = useRef(null);
  const cursor = useRef(null);
  const recentDialog = useRef(null);
  const buffer = useRef({ dirty: false, operation: '', cursor }).current;
  // App is keyed by the project epoch, even for two folders with the same name.
  const initial = useRef(state.workspace.view.editor);
  const revision = useRef(`${state.chat.filesVersion}:${state.gitVersion}`);
  const [recent, setRecent] = useState(() => initial.current?.recent || []);
  const { fontSize, tabSize, indentSize, wrap, lineNumbers } = useWorkspaceSettings();
  const toggleWrap = () => workspace.update({ wrap: !wrap });
  const [file, setInfo] = useState(null);
  const [treeOpen, setTreeOpen] = useState(true);
  const [busy, setBusy] = useState('');
  const [failure, setFailure] = useState('');
  const [reload, setReload] = useState(null);
  const blocked = locked || !!busy;

  useLayoutEffect(() => { buffer.studio = studio; });
  useLayoutEffect(() => {
    buffer.studio.setFile(null);
    return () => { clearTimeout(buffer.cursorTimer); buffer.view?.destroy(); buffer.view = null; };
  }, []);
  useEffect(() => {
    buffer.recent = recent;
    if (file) rememberEditor(buffer);
  }, [buffer, file, recent]);
  useLayoutEffect(() => {
    buffer.view?.dispatch({ effects: palette.reconfigure(colors(theme)) });
  }, [theme]);
  useLayoutEffect(() => { lock(buffer.view, locked || buffer.operation === 'open'); }, [locked]);
  useLayoutEffect(() => {
    if (blocked) recentDialog.current?.close();
  }, [blocked]);
  useLayoutEffect(() => {
    buffer.options = editorOptions({ tabSize, indentSize, wrap, lineNumbers });
    buffer.view?.dispatch({ effects: preferences.reconfigure(buffer.options) });
  }, [buffer, tabSize, indentSize, wrap, lineNumbers]);
  useLayoutEffect(() => { buffer.view?.requestMeasure(); }, [buffer, fontSize]);

  const operation = useCallback(value => {
    buffer.operation = value;
    setBusy(value);
  }, [buffer]);
  const publish = useCallback(({ path, revision, encoding, newline }, saved, justSaved) => {
    buffer.file = { path, revision, encoding, newline, justSaved };
    buffer.saved = saved;
    setInfo(buffer.file);
    setFailure('');
    buffer.studio.setFile({ path, revision });
    syncDirty(buffer, buffer.view.state.doc);
  }, [buffer]);

  const load = useCallback(async (args, { force = false, background = false, needle = '', line, offset } = {}) => {
    const { call, confirm, notify, state } = buffer.studio;
    if (!state.project) return notify('Open a project folder first.');
    if (state.review.locked) return notify('Finish the review before opening a file.');
    if (buffer.operation) return notify('Wait for the current file operation to finish.');
    function jump() {
      if (!Number.isSafeInteger(line) || line < 1) return;
      const view = buffer.view;
      if (line > view.state.doc.lines) return notify('This line is no longer in the file.');
      const anchor = view.state.doc.line(line).from;
      view.dispatch({ selection: { anchor }, effects: EditorView.scrollIntoView(anchor, { y: 'center' }) });
    }
    if (!force && args.path && buffer.file?.path === args.path) {
      jump();
      return buffer.view.focus();
    }
    if (background && buffer.dirty) return;
    const previous = buffer.view?.state.doc;
    const focused = document.activeElement;
    operation('open');
    try {
      if (buffer.dirty && !await confirm('Discard unsaved edits? Cancel to keep editing or save first.')) return;
      if (!host.current || buffer.studio.state.review.locked) return;
      if (previous !== buffer.view?.state.doc || buffer.view?.composing) {
        return notify('Edits changed. Finish typing and open the file again.');
      }
      // Freeze only while Python advances the open revision. A failed read
      // leaves the existing editor, undo history and dirty flag intact.
      lock(buffer.view, true);
      const refresh = background && force;
      const data = await call(refresh ? 'files.reload' : 'files.open', args);
      if (!host.current) return;
      if (refresh && (buffer.dirty || buffer.file?.revision !== args.revision || previous !== buffer.view?.state.doc)) return;
      if (background && buffer.file?.path === data.path && buffer.file.revision === data.revision) return;
      const doc = display(buffer, host.current, data, needle);
      publish(data, doc, false);
      if (Number.isSafeInteger(offset)) {
        const anchor = restoreOffset(doc, offset);
        buffer.view.dispatch({ selection: { anchor }, effects: EditorView.scrollIntoView(anchor, { y: 'center' }) });
      }
      jump();
      if (!background) setRecent(paths => rememberFile(paths, data.path));
      if (!background) requestAnimationFrame(() => {
        if (buffer.file?.revision !== data.revision || !host.current?.getClientRects().length) return;
        if (document.activeElement === focused || document.activeElement === document.body) buffer.view.focus();
      });
    } catch (error) {
      if (host.current) notify(error.message || 'Could not open this file. Try again.');
    } finally {
      if (host.current) {
        lock(buffer.view, !!buffer.studio.state.review.locked);
        operation('');
      }
    }
  }, [buffer, operation, publish]);

  useEffect(() => {
    const saved = initial.current;
    if (saved) load({ path: saved.path }, { background: true, offset: saved.cursor });
  }, [load]);

  useEffect(() => {
    const next = `${state.chat.filesVersion}:${state.gitVersion}`;
    if (revision.current === next) return;
    revision.current = next;
    explorer.current?.refresh();
    if (buffer.file && !buffer.dirty) setReload(buffer.file);
  }, [buffer, state.chat.filesVersion, state.gitVersion]);

  async function save() {
    const { call, markWriting, notify, state } = buffer.studio;
    if (!buffer.dirty || !buffer.view || buffer.operation || state.review.locked) return;
    const { path, revision } = buffer.file;
    const snapshot = buffer.view.state.doc;
    operation('save');
    markWriting('code', true);
    try {
      const data = await call('files.save', { path, revision, text: snapshot.toString() });
      // Edits made while saving belong to the *next* save, not this ack.
      if (host.current) publish(data, snapshot, true);
    } catch (error) {
      if (!host.current) return;
      setFailure(error.message);
      notify(error.message);
    } finally {
      markWriting('code', false);
      if (host.current) operation('');
    }
  }

  const showSearch = useCallback(names => {
    if (!explorer.current) return buffer.studio.notify('Open a project folder first.');
    if (buffer.operation === 'open') return;
    setTreeOpen(true);
    explorer.current.focus(names);
  }, [buffer]);
  useEffect(() => {
    const quick = () => showSearch(true);
    const search = () => showSearch(false);
    const clearRecent = () => {
      recentDialog.current?.close();
      setRecent([]);
      buffer.studio.notify('Recent files cleared.');
    };
    const open = event => {
      const path = event.detail?.path;
      if (typeof path === 'string' && path) load({ path }, { line: event.detail.line });
    };
    const refresh = event => {
      if (buffer.file && event.detail?.path === buffer.file.path && !buffer.dirty) setReload(buffer.file);
    };
    window.addEventListener('studio:quick-open', quick);
    window.addEventListener('studio:clear-recent-files', clearRecent);
    window.addEventListener('studio:search', search);
    window.addEventListener('studio:open-file', open);
    window.addEventListener('studio:reload-file', refresh);
    return () => {
      window.removeEventListener('studio:quick-open', quick);
      window.removeEventListener('studio:clear-recent-files', clearRecent);
      window.removeEventListener('studio:search', search);
      window.removeEventListener('studio:open-file', open);
      window.removeEventListener('studio:reload-file', refresh);
    };
  }, [buffer, load, showSearch]);
  // The review event may precede React's unlock render. Pin the exact buffer.
  const reloadBlocked = blocked || Object.values(studio.writing).some(Boolean);
  useEffect(() => {
    if (!reload || reloadBlocked) return;
    setReload(null);
    if (buffer.file === reload && !buffer.dirty) load({ path: reload.path, revision: reload.revision }, {
      force: true, background: true, offset: buffer.view.state.selection.main.head,
    });
  }, [reload, reloadBlocked, buffer, load]);

  function showRecent() {
    if (blocked || !recent.length) return;
    const dialog = recentDialog.current;
    dialog.showModal();
    (dialog.querySelector('.recent-file:not([aria-current])') || dialog.querySelector('.recent-file'))?.focus();
  }
  function shortcut(event) {
    if (event.defaultPrevented || event.nativeEvent.isComposing || recentDialog.current?.open) return;
    const mod = event.ctrlKey || event.metaKey;
    const key = event.key.toLowerCase();
    if (mod && key === 'g' && !event.shiftKey && file) cursor.current.show();
    else if (event.altKey && !mod && !event.shiftKey && (key === 'z' || event.code === 'KeyZ') && file) {
      if (!event.repeat) toggleWrap();
    } else if (event.altKey) return;
    else if (mod && key === 'o' && event.shiftKey && file) showRecent();
    else if (mod && key === 's' && !event.shiftKey) save();
    else if (mod && key === 'p' && !event.shiftKey) showSearch(true);
    else if (mod && key === 'f' && (event.shiftKey || !buffer.view)) showSearch(false);
    else if (mod && key === 'f') openSearchPanel(buffer.view);
    else if (key === 'f3' && buffer.view) {
      if (!(event.shiftKey ? findPrevious : findNext)(buffer.view)) studio.notify('No match in this file.');
    } else return;
    event.preventDefault();
    event.stopPropagation();
  }

  if (!state.project) return <div className="panel-body studio-code">
    <div className="editor-start">
      <FileCode2 size={30} strokeWidth={1.4} />
      <h2>Open a folder</h2>
      <p>Choose a project folder to browse and edit its files.</p>
      <button className="tb-btn" onClick={() => pick()}><FolderOpen size={14} />Open folder</button>
    </div>
  </div>;

  const path = file?.path ?? state.project;
  const toggle = treeOpen ? 'Collapse tree' : 'Expand tree';
  const reread = () => load({ path }, { force: true });
  return <div className="panel-body studio-code" onKeyDownCapture={shortcut} onDropCapture={event => {
    // CodeMirror's default file-drop handler would read unguarded local files.
    if (!event.dataTransfer?.files?.length) return;
    event.preventDefault();
    event.stopPropagation();
    studio.notify('Open files from the project tree.');
  }}>
    <div className="code-path">
      <button className="tree-toggle" title={toggle} aria-label={toggle} aria-expanded={treeOpen}
        onClick={() => setTreeOpen(value => !value)}><PanelLeft size={14} /></button>
      {file ? <>
        <button className="icon-action code-recent-toggle" aria-label="Recent files" aria-haspopup="dialog"
          title="Recent files (Ctrl/Cmd+Shift+O)" aria-keyshortcuts="Control+Shift+o Meta+Shift+o"
          disabled={blocked || !recent.length} onClick={showRecent}><History /></button>
        <nav className="code-path-text code-crumbs" aria-label="File path" title={path}>
          <div>{breadcrumbs(path).map(crumb => <React.Fragment key={crumb.path}>
            <button data-crumb={crumb.path} disabled={busy === 'open'} title={`Reveal ${crumb.path} in tree`}
              aria-current={crumb.path === path ? 'page' : undefined}
              onClick={() => { setTreeOpen(true); explorer.current.reveal(crumb.path); }}>{crumb.name}</button>
            {crumb.path !== path && <ChevronRight size={12} aria-hidden />}
          </React.Fragment>)}</div>
        </nav>
      </> : <span className="code-path-text" title={path}>{path}</span>}
      {dirty.code && <span className="dirty-dot" role="img" aria-label="Unsaved changes" title="Unsaved changes" />}
      {busy === 'open' && <span role="status">Opening…</span>}
      {file && <>
        <button className="icon-action" title="Find in file (Ctrl+F)" aria-label="Find in file"
          onClick={() => openSearchPanel(buffer.view)}><Search /></button>
        <button className="icon-action" title="Reload from disk" aria-label="Reload" disabled={blocked}
          onClick={reread}><RotateCcw /></button>
        <button className={`tb-btn${dirty.code ? ' primary' : ''}`} title="Save (Ctrl+S)" aria-label="Save"
          disabled={!dirty.code || blocked} onClick={save}><Save size={14} /><span>{busy === 'save' ? 'Saving…' : 'Save'}</span></button>
      </>}
    </div>
    {failure && <div className="code-failure" role="alert">
      <TriangleAlert size={15} /><span>{failure}</span>
      <button className="tb-btn" disabled={blocked || !dirty.code} onClick={save}>Retry</button>
      <button className="tb-btn" disabled={blocked} onClick={reread}>Reload</button>
    </div>}
    <div className="code-wrap">
      <Explorer ref={explorer} visible={treeOpen} selected={file?.path} blocked={blocked} opening={busy === 'open'}
        call={studio.call} notify={studio.notify} onOpen={load} />
      <div className="code-view editable">
        <div className="cm-host" hidden={!file} ref={host} style={{ '--editor-font-size': `${fontSize}px` }}
          onClick={event => inspectError(buffer.view, event.target)} />
        {!file && <div className="editor-start">
          <FileCode2 size={30} strokeWidth={1.4} />
          <h2>Open a file</h2>
          <p>Select a file in the project tree to start editing.</p>
          <button className="tb-btn" disabled={busy === 'open'} onClick={() => showSearch(false)}><Search size={14} />Search code</button>
          <button className="tb-btn" disabled={busy === 'open'} onClick={() => showSearch(true)}><FileSearch size={14} />Quick Open</button>
        </div>}
      </div>
    </div>
    <RecentFiles dialog={recentDialog} paths={recent} current={file?.path} onOpen={load}
      clear={() => { setRecent([]); buffer.view.focus(); }} />
    {(file || locked) && <div className="code-status">
      <span role="status">{locked ? <><LockKeyhole size={12} />Read-only during review</>
        : dirty.code ? 'Unsaved changes' : file.justSaved ? 'Saved' : 'Opened'}</span>
      {file && <>
        <LineControl key={file.path} ref={cursor} view={buffer.view} opening={busy === 'open'} />
        <button className="code-line-wrap" aria-pressed={wrap} aria-label="Wrap lines" title="Wrap lines (Alt+Z)"
          aria-keyshortcuts="Alt+z" onClick={toggleWrap}><WrapText size={14} /><span>Wrap</span></button>
        <span className="code-encoding">{file.encoding === 'utf-8-sig' ? 'UTF-8 with BOM' : 'UTF-8'} · {{ '\n': 'LF', '\r': 'CR', '\r\n': 'CRLF' }[file.newline]}</span>
      </>}
    </div>}
  </div>;
}
