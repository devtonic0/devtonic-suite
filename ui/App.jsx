import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import DockLayout, { isDragging } from 'rc-dock';
import { GripVertical, Maximize2, Minimize2, Undo2, X } from 'lucide-react';
import { defaultLayout, restoreLayout, visiblePanels } from './dock-layout.mjs';
import { StudioContext, useStudio, preference } from './bridge.js';
import Navigation, { PanelLabel } from './Navigation.jsx';
import { UpdateProvider } from './AppUpdates.jsx';
import { useAccess } from './AccessSettings.jsx';
import Setup from './Setup.jsx';
import Browser from './Browser.jsx';
import Workspaces from './Workspaces.jsx';
import ProjectTabs from './ProjectTabs.jsx';
import { Calendar, Gmail } from './GoogleWorkspace.jsx';
import Secrets from './Secrets.jsx';
import Config from './Config.jsx';
import Tasks from './Tasks.jsx';
import Workers, { activeWorker } from './Workers.jsx';
import Learning from './Learning.jsx';
import { useWorkspaceScale } from './WorkspaceSettings.jsx';
import Chat, { Agents, ModelSettings } from './Chat.jsx';
import Code from './Code.jsx';
import Git from './Git.jsx';
import Review from './Review.jsx';
import { Usage, Progress } from './Insights.jsx';
import Mission, { legacyConfig, useMission } from './Mission.jsx';
import ProjectDialog, { ProjectOffer, scanBlock } from './ProjectSetup.jsx';
import History, { useElectronHistory } from './History.jsx';
import { Notes, MapPanel, Help } from './Panels.jsx';

const VisibleTabs = React.createContext([]);

// Keep a mounted module alive when it changes panes, without initializing
// hidden modules just because they're in a saved layout.
function VisitedPanel({ id, children }) {
  const active = React.useContext(VisibleTabs).includes(id);
  const [visited, setVisited] = useState(false);
  useEffect(() => { if (active) setVisited(true); }, [active]);
  return active || visited ? children : null;
}

function GuardedLabel({ id, label }) {
  const { closeGuarded, dirty } = useStudio();
  return <PanelLabel id={id} label={<>{label}{dirty[id] ? ' •' : ''}
    <button className="guard-close" title={`Close ${label}`} onMouseDown={e => e.stopPropagation()}
      onClick={e => { e.stopPropagation(); closeGuarded(id); }}><X size={12} /></button></>} />;
}

const TABS = {};
const protectedTabs = ['progress', 'config', 'mission', 'gmail', 'calendar', 'workers', 'learning', 'git'];
for (const [id, label, Component] of [
  ['chat', 'Chat', Chat], ['tasks', 'Agents', Agents], ['code', 'Code', Code], ['review', 'Review', Review],
  ['plan', 'Tasks', Tasks], ['browser', 'Browser', Browser], ['config', 'Config', Config], ['secrets', 'Secrets', Secrets],
  ['mission', 'Mission', Mission], ['history', 'History', History], ['workers', 'Workers', Workers],
  ['learning', 'Skills & Tools', Learning],
  ['workspaces', 'Workspaces', Workspaces], ['gmail', 'Gmail', Gmail], ['calendar', 'Google Calendar', Calendar],
  ['git', 'Git', Git], ['progress', 'Progress', Progress], ['notes', 'Notes', Notes], ['map', 'Map', MapPanel], ['usage', 'Usage', Usage],
  ['settings', 'Settings', ModelSettings], ['help', 'Help', Help],
]) {
  const permanent = id === 'chat' || id === 'code';
  const guarded = protectedTabs.includes(id);
  TABS[id] = {
    id, label, cached: true, group: 'workspace', minWidth: 200, minHeight: 150,
    title: guarded ? <GuardedLabel id={id} label={label} /> : <PanelLabel id={id} label={label} />,
    closable: !permanent && !guarded,
    content: permanent ? <Component /> : <VisitedPanel id={id}><Component /></VisitedPanel>,
  };
}
const loadTab = ({ id }) => ({ ...TABS[id] });
const groups = {
  workspace: {
    floatable: false, animated: false, maximizable: true,
    panelExtra(panel, dock) {
      const full = panel.parent.mode === 'maximize';
      return <div className="pane-tools">
        {!full && <span className="pane-grip" title="Drag to move this entire pane"><GripVertical size={16} /></span>}
        <button title={full ? 'Restore pane' : 'Maximize pane'} onMouseDown={e => e.stopPropagation()}
          onClick={() => dock.dockMove(panel, null, 'maximize')}>
          {full ? <Minimize2 size={14} /> : <Maximize2 size={14} />}
        </button>
      </div>;
    },
  },
};

function useGuards(call, notify) {
  const ref = useRef({ dirty: {}, writing: {} });
  const [flags, setFlags] = useState(ref.current);
  const mark = useCallback((kind, id, value) => {
    const current = ref.current;
    if (Boolean(current[kind][id]) === Boolean(value)) return;
    const next = { ...current, [kind]: { ...current[kind], [id]: Boolean(value) } };
    ref.current = next;
    setFlags(next);
    call('ui.guard', {
      dirty: Object.values(next.dirty).some(Boolean), writing: Object.values(next.writing).some(Boolean), codeDirty: !!next.dirty.code,
    }).catch(error => notify(error.message));
  }, [call, notify]);
  const markDirty = useCallback((id, value) => mark('dirty', id, value), [mark]);
  const markWriting = useCallback((id, value) => mark('writing', id, value), [mark]);
  return { ...flags, markDirty, markWriting, guards: ref };
}

const shortcuts = { F1: 'help', F2: 'code', F4: 'usage', F5: 'progress', F6: 'review', F7: 'tasks', F8: 'git', F9: 'plan', F10: 'browser' };
export default function App({ state, request, newTab }) {
  const dockRef = useRef(null);
  const [initialLayout] = useState(() => restoreLayout(state.workspace.view.layout || preference('layout'), Object.keys(TABS)));
  const previousLayout = useRef(initialLayout);
  const [active, setActive] = useState(() => visiblePanels(initialLayout));
  const [undo, setUndo] = useState(null);
  const [notice, setNotice] = useState(state.workspace.warning);
  const [draft, setDraft] = useState(() => state.workspace.view.drafts?.[state.chat.id] || '');
  const [file, setFile] = useState(null);
  const [projectDialog, setProjectDialog] = useState(null);
  const [workerId, setWorkerId] = useState(null);
  const head = state.workers?.runs?.[0];
  const liveId = activeWorker(head) ? head.id : null;
  // A new dispatch (including one in another window) supersedes a history selection.
  useEffect(() => { if (liveId) setWorkerId(null); }, [liveId]);
  const [gitReview, setGitReview] = useState(null);
  const [configPage, setConfigPage] = useState('chat');
  useLayoutEffect(() => { document.documentElement.dataset.skin = state.config?.['display.skin'] || 'default'; },
    [state.config?.['display.skin']]);
  const [theme, setTheme] = useState(() => preference('theme') === 'light' ? 'light' : 'dark');
  useLayoutEffect(() => {
    document.documentElement.dataset.theme = theme;
    preference('theme', theme);
  }, [theme]);
  const toggleTheme = useCallback(() => setTheme(t => t === 'dark' ? 'light' : 'dark'), []);
  useEffect(() => {
    if (!notice) return;
    const timeout = setTimeout(() => setNotice(''), 5500);
    return () => clearTimeout(timeout);
  }, [notice]);
  useEffect(() => {
    if (!undo) return;
    const timeout = setTimeout(() => setUndo(null), 6000);
    return () => clearTimeout(timeout);
  }, [undo]);
  const call = useCallback((name, args) => request(state.epoch, name, args), [request, state.epoch]);
  useEffect(() => { call('ui.theme', { theme }).catch(() => {}); }, [call, theme]);
  useWorkspaceScale(call);
  const act = useCallback(async (name, args) => {
    try { return await call(name, args) !== false; }
    catch (error) { setNotice(error.message); return false; }
  }, [call]);
  const confirm = useCallback(message => act('ui.confirm', { message }), [act]);
  const pick = useCallback(() => act('project.pick'), [act]);
  const newWindow = useCallback(() => act('workspace.new'), [act]);
  const saveView = useCallback(fields => state.workspace.slot ? act('workspace.view', fields) : Promise.resolve(false),
    [act, state.workspace.slot]);
  useEffect(() => { if (state.workspace.warning) setNotice(state.workspace.warning); }, [state.workspace.warning]);
  const { dirty, writing, markDirty, markWriting, guards } = useGuards(call, setNotice);
  const access = useAccess(call, state.project, state.chat.version, active.includes('settings'), setNotice);
  const mission = useMission(state.project, call, confirm, setNotice, markDirty, markWriting,
    `${state.trackerVersion}:${state.chat.filesVersion}`);
  const history = useElectronHistory(call);
  const closeGuarded = useCallback(async id => {
    if (guards.current.writing[id]) return;
    if (guards.current.dirty[id] && !await confirm(`Discard unsaved ${id} changes?`)) return;
    const dock = dockRef.current;
    if (!dock?.find(id) || guards.current.writing[id]) return;
    markDirty(id, false);
    dock.dockMove(dock.find(id), null, 'remove');
  }, [guards, confirm, markDirty]);

  const openTab = useCallback(function openTab(key, reportId = null) {
    const dock = dockRef.current;
    if (!dock || !TABS[key]) return;
    const existing = dock.find(key);
    const full = dock.getLayout().maxbox?.children[0];
    const target = existing || dock.find('code');
    if (full && target.parent !== full) {
      dock.dockMove(full, null, 'maximize');
      requestAnimationFrame(() => openTab(key, reportId));
      return;
    }
    if (key === 'workers') setWorkerId(reportId);
    if (existing) {
      dock.updateTab(key, null, true);
    } else {
      dock.dockMove({ ...TABS[key] }, target.parent, 'middle');
    }
    if (key === 'chat') requestAnimationFrame(() => window.dispatchEvent(new Event('studio:focus-chat')));
  }, []);

  useEffect(() => { if (newTab) openTab('workspaces'); }, [newTab, openTab]);

  const openWorker = useCallback(id => openTab('workers', id), [openTab]);

  const openGitReview = useCallback(review => {
    setGitReview(review);
    openTab('git');
  }, [openTab]);

  const codeAction = useCallback(suffix => {
    openTab('code');
    requestAnimationFrame(() => window.dispatchEvent(new Event('studio:' + suffix)));
  }, [openTab]);
  useEffect(() => {
    function keydown(event) {
      if (event.defaultPrevented || event.altKey || event.isComposing || document.querySelector('dialog[open]')) return;
      const key = event.key.toLowerCase();
      if (event.ctrlKey || event.metaKey) {
        if (key === 'n' && event.shiftKey) {
          if (!event.repeat) newWindow();
        } else if (key === 'p' && !event.shiftKey) codeAction('quick-open');
        else if (key === ',' && !event.shiftKey) openTab('config');
        else if (key === 'f' && event.shiftKey) codeAction('search');
        else if (key === '`' && !event.shiftKey) {
          if (!event.repeat) act('ui.terminal');
        }
        else if (key === 't' && !event.shiftKey) {
          if (!event.repeat) act('chat.new', { id: state.chat.id, version: state.chat.version }).then(ok => { if (ok) openTab('chat'); });
        } else return;
      } else if (shortcuts[event.key] === 'git') openGitReview(null);
      else if (shortcuts[event.key]) openTab(shortcuts[event.key]);
      else return;
      event.preventDefault();
    }
    window.addEventListener('keydown', keydown);
    return () => window.removeEventListener('keydown', keydown);
  }, [act, openTab, openGitReview, codeAction, newWindow, state.chat.id, state.chat.version]);


  function dragModule(id, event) {
    const dock = dockRef.current;
    const full = dock.getLayout().maxbox?.children[0];
    if (full) dock.dockMove(full, null, 'maximize');
    const tab = dock.find(id) || loadTab({ id });
    event.setData({ tab, tabGroup: tab.group }, dock.getDockId());
    const source = event.component.element;
    event.startDrag(source, source.querySelector('.panel-label'));
  }

  function applyLayout(layout, reset = false) {
    setUndo(reset ? previousLayout.current : null);
    dockRef.current.loadLayout(layout);
    trackPanels(layout);
  }

  function resetLayout() {
    const open = Object.keys(TABS).filter(id => dockRef.current.find(id));
    applyLayout(defaultLayout(open), true);
  }

  function trackPanels(layout, id, direction) {
    if (direction === 'remove' && id === 'git') setGitReview(null);
    if (direction === 'remove' && id === 'workers') setWorkerId(null);
    if (direction === 'remove') window.dispatchEvent(new CustomEvent('studio:tab-closed', { detail: id }));
    if (!layout.maxbox?.children.length) {
      if (isDragging() && ['before-tab', 'after-tab', 'middle', 'left', 'right', 'top', 'bottom'].includes(direction)) {
        setUndo(previousLayout.current);
      } else if (['middle', 'remove', 'move'].includes(direction)) setUndo(null);
      previousLayout.current = layout;
      const raw = JSON.stringify({ dockbox: layout.dockbox });
      if (state.workspace.slot) saveView({ layout: raw });
      else if (!newTab) preference('layout', raw); // The new-tab chooser isn't a layout preference.
    }
    setActive(visiblePanels(layout));
  }

  const busy = state.chat.busy || state.chat.pending.length > 0 || state.review.locked || Object.values(writing).some(Boolean);
  const scanBlocked = scanBlock(mission, dirty, busy);
  function newProject() {
    if (busy) return setNotice('Finish the current turn, review or save first.');
    setProjectDialog({ mode: 'new' });
  }
  function scanProject() {
    if (scanBlocked) return setNotice(scanBlocked);
    if (legacyConfig(mission.doc)) {
      openTab('mission');
      return setNotice('Copy the legacy config in Mission before scanning.');
    }
    setProjectDialog({ mode: 'scan', revision: mission.doc.revision });
  }
  useEffect(() => {
    function showTracker() {
      openTab('mission');
      setNotice('Project config saved. Open Progress to review tasks.');
    }
    window.addEventListener('studio:shared-config', showTracker);
    return () => window.removeEventListener('studio:shared-config', showTracker);
  }, [openTab]);
  return <StudioContext.Provider value={{ state, call, act, confirm, pick, access, notify: setNotice, open: openTab,
    newProject, scanProject, scanBlocked,
    draft, setDraft, saveView, mission, history, note: mission.note, setNote: mission.setNote,
    file, setFile, workerId, openWorker, gitReview, openGitReview, theme, toggleTheme, dirty, markDirty, writing, markWriting,
    closeGuarded, configPage, setConfigPage, resetLayout, visible: active }}>
    <UpdateProvider settingsOpen={active.includes('settings')}><div className="studio">
      <Navigation tabs={TABS} open={openTab} drag={dragModule} project={state.project} active={active} busy={busy}
        working={activeWorker(state.workers?.runs[0])}
        theme={theme} toggleTheme={toggleTheme} actions={{ reset: resetLayout, pick, newWindow, newProject, scan: scanProject,
          newTab: () => act('tabs.new'),
          routing: () => { setConfigPage('auto'); openTab('config'); },
          terminal: () => act('ui.terminal'), reveal: () => act('ui.reveal'),
          quick: () => codeAction('quick-open'), search: () => codeAction('search') }} />
      <main className="workbench">
        <ProjectTabs />
        <ProjectOffer project={state.project} doc={mission.doc} blocked={scanBlocked} onScan={scanProject}
          onCreate={() => mission.run('create', { revision: mission.doc.revision })} />
        <div className="workspace-host">
          <VisibleTabs.Provider value={active}>
            <DockLayout ref={dockRef} defaultLayout={initialLayout} groups={groups} loadTab={loadTab}
              onLayoutChange={trackPanels} style={{ position: 'absolute', inset: 0 }} />
          </VisibleTabs.Provider>
          <div className="workspace-notices">
            {undo && !protectedTabs.some(id => dirty[id] || writing[id]) && <div className="layout-toast" role="status">Layout changed
              <button title="Undo layout change" onClick={() => applyLayout(undo)}><Undo2 size={14} /> Undo</button>
            </div>}
            {notice && <div className="layout-toast workspace-notice" role="status">{notice}
              <button title="Dismiss" onClick={() => setNotice('')}><X size={14} /></button>
            </div>}
          </div>
        </div>
      </main>
      {projectDialog && <ProjectDialog request={projectDialog} busy={busy} close={() => setProjectDialog(null)} />}
    </div></UpdateProvider>
    <Setup />
  </StudioContext.Provider>;
}
