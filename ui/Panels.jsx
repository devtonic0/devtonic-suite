import React, { useLayoutEffect, useRef, useState } from 'react';
import { Bold, Code, Columns2, Heading2, Italic, List, MessageSquare, Quote, Trash2 } from 'lucide-react';
import { useStudio } from './bridge.js';
import Markdown from './Markdown.jsx';
import { formatNote } from './map-notes.mjs';
import { legacyConfig, sharedFile } from './Mission.jsx';
export { default as MapPanel } from './ProjectMap.jsx';

const formats = [
  ['heading', 'Heading', Heading2, 'h'], ['bold', 'Bold', Bold, 'b'], ['italic', 'Italic', Italic, 'i'],
  ['code', 'Inline code', Code, 'e'], ['list', 'Bullet list', List, '8'], ['quote', 'Quote', Quote, '9'],
];

export function Notes() {
  const { note, setNote, setDraft, draft, open, confirm, mission, dirty, state } = useStudio();
  const shared = mission.doc?.source === sharedFile;
  const readOnly = legacyConfig(mission.doc) || mission.busy;
  const canSave = shared && dirty.notes && !mission.busy && !state.review.locked && !mission.conflict;
  const [mode, setMode] = useState('edit');
  const editor = useRef(null), selection = useRef(null);
  function apply(format) {
    const { selectionStart, selectionEnd } = editor.current;
    const { text, start, end } = formatNote(note, selectionStart, selectionEnd, format);
    selection.current = [start, end];
    setNote(text);
  }
  useLayoutEffect(() => {
    if (!selection.current || !editor.current) return;
    editor.current.focus();
    editor.current.setSelectionRange(...selection.current);
    selection.current = null;
  }, [note]);
  function shortcut(event) {
    if (!(event.ctrlKey || event.metaKey) || event.altKey || event.shiftKey || event.nativeEvent.isComposing) return;
    if (event.key.toLowerCase() === 's') {
      event.preventDefault();
      if (canSave && !event.repeat) mission.saveNotes();
      return;
    }
    if (readOnly) return;
    const choice = formats.find(([, , , key]) => key === event.key.toLowerCase());
    if (!choice) return;
    event.preventDefault();
    if (!event.repeat) apply(choice[0]);
  }
  return <section className="panel-body studio-notes">
    <header className="studio-bar">
      <button className="tb-btn" onClick={() => setMode(mode === 'preview' ? 'edit' : 'preview')}>
        {mode === 'preview' ? 'Edit' : 'Preview'}</button>
      <button className="tb-btn" aria-pressed={mode === 'split'} aria-label="Split preview" title="Split preview"
        onClick={() => setMode(mode === 'split' ? 'edit' : 'split')}><Columns2 size={14} /><span>Split</span></button>
      <button className="tb-btn" aria-label="Add to draft" title="Add to draft" disabled={!note.trim()} onClick={() => {
        setDraft([draft, note].filter(Boolean).join('\n\n')); open('chat');
      }}><MessageSquare size={14} /><span>Add to draft</span></button>
      <button title="Clear notes" className="icon-action" disabled={!note || readOnly} onClick={async () => {
        if (await confirm('Clear these notes?')) setNote('');
      }}><Trash2 /></button>
      {mode !== 'preview' && <div className="note-formats" role="group" aria-label="Markdown formatting">
        {formats.map(([format, label, Icon, key]) => <button key={format} className="icon-action" aria-label={label} disabled={readOnly}
          title={`${label} (Ctrl/⌘+${key.toUpperCase()})`} onMouseDown={e => e.preventDefault()}
          onClick={() => apply(format)}><Icon /></button>)}
      </div>}
    </header>
    <div className={`note-content ${mode}`}>
      {mode !== 'preview' && <textarea ref={editor} aria-label="Project scratchpad" value={note} readOnly={readOnly}
        placeholder="Write a note in Markdown…" onKeyDown={shortcut} onChange={e => setNote(e.target.value)} />}
      {mode !== 'edit' && <Markdown text={note} className="bubble note-preview" />}
    </div>
    {(mission.error || mission.conflict) && <div className="note-alerts">
      {mission.error && <div role="alert">{mission.error}</div>}
      {mission.conflict && <div role="alert">Notes changed on disk. Copy your draft before reloading.</div>}
    </div>}
    <small className="note-toolbar" role="group" aria-label="Note actions">
      {shared && <button className="tb-btn" disabled={!canSave} onClick={mission.saveNotes}>Save notes</button>}
      {(shared || mission.error || mission.conflict) && <button className="tb-btn" disabled={mission.busy} onClick={mission.reloadNotes}>Reload</button>}
      {state.project && <button className="tb-btn" onClick={() => open('mission')}>Mission</button>}
      {shared && dirty.notes && <span className="note-unsaved" title="Unsaved">Unsaved</span>}
      {shared ? <span className="note-file">{sharedFile}</span> : <span>{mission.doc?.source
        ? 'Legacy notes · Copy in Mission to edit' : 'Local scratchpad · kept until you switch projects or close Suite'}</span>}
    </small>
  </section>;
}

const shortcuts = [
  ['Ctrl K', 'Find a panel or action'], ['Ctrl B', 'Collapse or expand sidebar'], ['Ctrl T', 'New chat'],
  ['Ctrl Shift T', 'New project tab'], ['Ctrl Tab / Ctrl Shift Tab', 'Next / previous project tab'],
  ['Ctrl W', 'Close project tab'], ['Ctrl Shift N', 'Open a separate Suite window'],
  ['Ctrl P', 'Quick open'], ['Ctrl Shift F', 'Search project'], ['Ctrl S', 'Save file'], ['Ctrl F', 'Find in file'],
  ['Ctrl G', 'Go to line in the editor'], ['Ctrl Shift O', 'Recent files'], ['Alt Z', 'Toggle word wrap'],
  ['F1', 'Help'], ['F2', 'Code'], ['F4', 'Usage'], ['F5', 'Progress'], ['F6', 'Review'], ['F7', 'Agents'],
  ['F8', 'Git changes'], ['F9', 'Current tasks'], ['F10', 'Browser'], ['Ctrl ,', 'Config'], ['Ctrl `', 'Open system terminal'],
];
export function Help() {
  const { state, open } = useStudio();
  return <div className="panel-body"><div className="studio-help">
    <h2>Workspace</h2>
    <p>Drag a sidebar item or tab to split a pane. Drag the dotted handle to move an entire pane. Use the arrows in the corner to maximize or restore it.</p>
    <p>Choose <strong>+ New tab</strong> above the panes to work on another project without closing this one. A Review badge means that tab needs your decision. Switch back to answer it.</p>
    <p>When you open a folder, choose whether to remember it. <button onClick={() => open('workspaces')}>Workspaces</button> restores saved chats, drafts, layout and editor position. Review saved context before sharing it again.</p>
    <p>Connect <button onClick={() => open('gmail')}>Gmail</button> and <button onClick={() => open('calendar')}>Google Calendar</button> from either panel. Mail and events are separate from Chat. Check the details in Suite before sending a message or creating an event.</p>
    <h3>Project tools</h3>
    <p><strong>Project access</strong> allows reads, edits and checked output without a prompt. Desktop Chat can run build tools like Make and Blood. Review the exact shell command before it runs, or enable Full access in <button onClick={() => open('settings')}>Settings</button> → Danger zone for a trusted project. Use Config → Agent → Review routine tools to ask first. Commands run as you, not in a sandbox. Stop cannot undo completed work.</p>
    <p>Choose <strong>Chat only</strong> to turn project tools off. Use Review for a separate, one-time file selection and prompt preview.</p>
    <p><button onClick={() => open('workers')}>Workers</button> runs ordered stages separately from Chat. Choose a saved queue or write stages. Full access skips confirmations for launches, changes, worker gates and Git actions, including pushes and merges. A saved queue still needs a verified receipt. Use Stop chain here, not Chat’s Stop.</p>
    <p>Choose <strong>New project</strong> to create a folder with devtonic.config.json. For an existing folder, choose <strong>Scan project</strong> to preview local suggestions. Scan again in <button onClick={() => open('mission')}>Mission</button> to add new items without replacing your work.</p>
    <p>Edit phases in Mission, save tasks in Progress and write Markdown in Notes. With Project access, desktop Chat can read and update saved tasks and phases. Its tracker tools don’t include Notes. Use Add summary to draft to include the active phase and up to six open tasks yourself.</p>
    <p><button onClick={() => open('history')}>History</button> links Electron chats once per profile. Open the same local folder to see its conversations. History is read-only. Add a message to a draft to continue, then check it before sending.</p>
    <p><button onClick={() => open('git')}>Git</button> (F8) shows saved changes and history. Stage files, commit, switch branches or sync with origin. Pulls are fast-forward only. Install GitHub CLI for accounts and pull requests. Review changes on a reply shows that run, not the live checkout.</p>
    <p>Search or rename open conversations in Chat. Edit or reorder waiting messages before resuming a paused queue. Use / to search the current Map and Escape to go back.</p>
    <p><button onClick={() => open('plan')}>Tasks</button> separates the chat checklist from each worker’s reported tasks. Open a run in Workers for earlier lists. Progress is the separate saved backlog.</p>
    <p><button onClick={() => open('code')}>Code</button> detects the language and checks supported syntax locally. Click an error marker for details. Tab accepts a suggestion, Escape dismisses it, and Ctrl+Space requests suggestions.</p>
    <p><button onClick={() => open('browser')}>Browser</button> previews sites in its own tab. Switch tabs to keep the page open, or choose End preview to clear its site data. Ordinary links still use the system browser.</p>
    <p>Enter project variables only in Suite’s masked field. <button onClick={() => open('secrets')}>Secrets</button> can reopen a request. The value is not sent back to chat. Resume any paused queue yourself.</p>
    <h3>Profiles and models</h3>
    <p><button onClick={() => window.dispatchEvent(new Event('studio:setup'))}>Set up a connection</button> with ChatGPT / Codex, an API key or a local model. You can edit files without an account.</p>
    <p>Use <button onClick={() => open('settings')}>Settings</button> to change models or open another profile. Each profile has its own sign-ins, defaults and usage under ~/.devtonic. Profiles open in separate windows.</p>
    <p><button onClick={() => open('config')}>Config</button> controls task planning, personalities and opt-in Auto routing. When Auto changes models, the transcript stays here but the previous exchange is not sent to the new model.</p>
    <h3>Keyboard shortcuts</h3>
    <p>On Mac, use ⌘ instead of Ctrl.</p>
    <dl>{shortcuts.map(([keys, label]) => <div key={keys}><dt>{label}</dt><dd><kbd>{keys}</kbd></dd></div>)}</dl>
    {state.agent && <small title={state.agent}>Embedded Devtonic Agent · {state.agent.slice(0, 12)}</small>}
  </div></div>;
}
