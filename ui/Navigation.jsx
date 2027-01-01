import React, { useEffect, useRef, useState } from 'react';
import { AppWindow, BookOpenText, Bot, Boxes, CalendarDays, ChartNoAxesCombined, ChevronDown, CircleHelp, FileCode2, FileDiff, FolderOpen, Folders, Mail,
  FolderPlus, GitBranch, Globe, History, KeyRound, ListChecks, MessageSquare, Moon, NotebookPen, PanelLeft, PanelsTopLeft, ScanSearch, Search, Target,
  Settings2, SlidersHorizontal, SquareTerminal, Sun, Waypoints, Workflow, X } from 'lucide-react';
import { DragDropDiv } from 'rc-dock';
import logo from './logo-small.png';
import { preference } from './bridge.js';
import { UpdateIndicator } from './AppUpdates.jsx';

const icons = { chat: MessageSquare, code: FileCode2, review: FileDiff, tasks: Bot,
  plan: ListChecks, workers: Workflow, learning: BookOpenText, browser: Globe, config: SlidersHorizontal, secrets: KeyRound,
  mission: Target, history: History, workspaces: Folders, gmail: Mail, calendar: CalendarDays,
  progress: ChartNoAxesCombined, notes: NotebookPen, map: Boxes, usage: Waypoints,
  git: GitBranch, settings: Settings2, help: CircleHelp };
const groups = {
  Workspace: ['chat', 'workspaces', 'history', 'plan', 'tasks', 'workers', 'learning', 'code', 'git', 'review', 'browser'],
  Google: ['gmail', 'calendar'],
  Project: ['mission', 'progress', 'notes', 'map', 'secrets'],
  Account: ['config', 'usage'],
};

export function PanelLabel({ id, label }) {
  const Icon = icons[id];
  return <span className="panel-label"><Icon size={16} aria-hidden />{label}</span>;
}

function SidebarGroup({ name, children }) {
  const key = `collapsed.${name}`;
  const [collapsed, setCollapsed] = useState(() => {
    const saved = preference(key);
    if (saved === '0' || saved === '1') return saved === '1';
    return name === 'Google' || name === 'Project';
  });
  if (name === 'Account') return <section><h2>{name}</h2>{children}</section>;
  const id = `sidebar-${name}`;
  function toggle() {
    preference(key, collapsed ? '0' : '1');
    setCollapsed(!collapsed);
  }
  return <section>
    <h2 className="group-heading">
      <button type="button" title={`${collapsed ? 'Expand' : 'Collapse'} ${name}`} aria-label={name}
        aria-expanded={!collapsed} aria-controls={id} onClick={toggle}>
        <span>{name}</span><ChevronDown aria-hidden />
      </button>
    </h2>
    <div id={id} hidden={collapsed}>{children}</div>
  </section>;
}

export default function Navigation({ tabs, open, drag, project, actions, theme, toggleTheme, active, busy, working }) {
  const [compact, setCompact] = useState(() => {
    const saved = preference('compact');
    return saved == null ? window.innerWidth <= 1100 : saved === '1';
  });
  const [mode, setMode] = useState('');
  const [query, setQuery] = useState('');
  const [index, setIndex] = useState(0);
  const dialog = useRef(null);
  function show(next) {
    setQuery(''); setIndex(0); setMode(next);
    dialog.current.showModal();
  }
  useEffect(() => {
    function shortcut(e) {
      if (!(e.ctrlKey || e.metaKey) || e.shiftKey || e.altKey || e.defaultPrevented || e.isComposing
          || (!dialog.current.open && document.querySelector('dialog[open]'))) return;
      if (e.key.toLowerCase() === 'b') {
        e.preventDefault();
        setCompact(c => !c);
      }
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        if (dialog.current.open) dialog.current.close(); else show('panels');
      }
    }
    window.addEventListener('keydown', shortcut);
    return () => window.removeEventListener('keydown', shortcut);
  }, []);
  useEffect(() => {
    dialog.current.querySelector('[aria-selected=true]')?.scrollIntoView({ block: 'nearest' });
  }, [index, query, mode]);
  useEffect(() => { preference('compact', compact ? '1' : '0'); }, [compact]);
  const items = [
    ...Object.entries(tabs).map(([id, tab]) => [icons[id], tab.label, () => open(id),
      id === 'git' ? 'F8 · branches, commit, sync, GitHub, pull requests' : id === 'learning' ? 'Learning · memory · library' : '']),
    [Settings2, 'Set up a provider or model…', () => window.dispatchEvent(new Event('studio:setup')), 'Codex · API key · Local'],
    [SlidersHorizontal, 'Automatic model switching', actions.routing, 'Auto routing · tiers'],
    [Target, 'Project config, phases, architecture and features', () => open('mission'), 'devtonic.config.json'],
    [History, 'View Electron conversations', () => open('history'), 'Desktop chat history'],
    [FolderPlus, 'New project…', actions.newProject, 'Create folder and project config'],
    [FolderOpen, 'Open folder…', actions.pick],
    ...(project ? [[ScanSearch, 'Scan project…', actions.scan, 'Mission · Progress']] : []),
    [Folders, 'New project tab', actions.newTab, 'Ctrl Shift T · Open another folder'],
    [AppWindow, 'New window', actions.newWindow, 'Ctrl Shift N · Parallel session'],
    [FolderOpen, 'Reveal project in file manager', actions.reveal],
    [SquareTerminal, 'Open system terminal', actions.terminal, 'Ctrl `'],
    [FileCode2, 'Quick open file', actions.quick],
    [Search, 'Search project', actions.search],
    [PanelsTopLeft, 'Reset workspace layout', actions.reset],
    [theme === 'dark' ? Sun : Moon, `Switch to ${theme === 'dark' ? 'light' : 'dark'} theme`, toggleTheme],
  ].filter(([, label, , alias]) => `${label} ${alias || ''}`.toLowerCase().includes(query.trim().toLowerCase()));
  function choose(i) {
    if (!items[i]) return;
    dialog.current.close();
    items[i][2]();
  }
  function link(id) {
    const label = tabs[id].label;
    return <DragDropDiv key={id} className="module-drag" onDragStartT={event => drag(id, event)}>
      <button title={`${label} — click to open or drag into a pane`} aria-label={label} data-panel={id}
        aria-pressed={active.includes(id)} onClick={() => open(id)}>
        <PanelLabel id={id} label={label} />
        {((id === 'tasks' && busy) || (id === 'workers' && working)) && <span className="dot busy" />}
      </button>
    </DragDropDiv>;
  }
  return <aside className={'rail' + (compact ? ' compact' : '')}>
    <div className="identity"><img src={logo} alt="" /><strong>Devtonic</strong>
      <button title={compact ? 'Expand sidebar' : 'Collapse sidebar'} onClick={() => {
        setCompact(!compact);
      }}><PanelLeft /></button>
    </div>
    <div className="project-actions">
      <button className="project-switch" disabled={busy} aria-label="Open project folder"
        title={busy ? 'Finish the current turn or review to switch projects' : (project || 'Open folder…')} onClick={actions.pick}>
        <FolderOpen /><span>{project || 'Open folder…'}</span><ChevronDown />
      </button>
      <button className="project-new" title="New project" aria-label="New project" disabled={busy}
        onClick={actions.newProject}><FolderPlus aria-hidden /></button>
    </div>
    <button className="find" title="Find a panel (Ctrl+K)" onClick={() => show('panels')}><Search />All panels<kbd>Ctrl K</kbd></button>
    <nav aria-label="Workspace">{Object.entries(groups).map(([group, ids]) => <SidebarGroup key={group} name={group}>
      {ids.map(link)}
      {group === 'Project' && <button disabled={!project} title="Open system terminal in this folder (Ctrl+`)"
        aria-label="Open system terminal" onClick={actions.terminal}>
        <span className="panel-label"><SquareTerminal aria-hidden />Terminal ↗</span>
      </button>}
    </SidebarGroup>)}</nav>
    <footer>
      <UpdateIndicator onOpen={() => open('settings')} />
      {link('settings')}
      <div className="footer-row">{link('help')}<button title={`Switch to ${theme === 'dark' ? 'light' : 'dark'} theme`} onClick={toggleTheme}>{theme === 'dark' ? <Sun /> : <Moon />}</button></div>
    </footer>
    <dialog className="finder" ref={dialog} onClose={() => setMode('')} onClick={e => { if (e.target === e.currentTarget) dialog.current.close(); }} aria-label="All panels">
      {mode && <div>
        <header><Search /><input autoFocus value={query} placeholder="Find a panel or action…" onChange={e => { setQuery(e.target.value); setIndex(0); }} onKeyDown={e => {
          if (e.key === 'Enter') choose(index);
          if (items.length && ['ArrowDown', 'ArrowUp'].includes(e.key)) {
            e.preventDefault(); setIndex((index + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length);
          }
        }} /><button title="Close" onClick={() => dialog.current.close()}><X /></button></header>
        <div className="matches" role="listbox">{items.map(([Icon, label, , detail], i) => <button key={detail || label} role="option" aria-selected={index === i} onClick={() => choose(i)}>
          <Icon />{label}<small title={detail}>{detail}</small>
        </button>)}{!items.length && <p>No matches. Try another name.</p>}</div>
        <div className="finder-hint">↑ ↓ Navigate　 Enter Open　 Esc Close</div>
      </div>}
    </dialog>
  </aside>;
}
