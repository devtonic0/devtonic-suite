import React, { useLayoutEffect } from 'react';
import { Code2, Monitor, SlidersHorizontal } from 'lucide-react';
import { useStudio } from './bridge.js';
import { appearanceDefaults, ranges, useWorkspaceSettings, workspace } from './workspace-settings.mjs';
import './workspace-settings.css';

// Bind at the window root, not in the lazily visited Settings pane.
export function useWorkspaceScale(call) {
  useLayoutEffect(() => workspace.bindScale(call), [call]);
}

function Range({ name, label, unit }) {
  const value = useWorkspaceSettings(name);
  const text = `${value}${value === 1 ? unit.replace(/s$/, '') : unit}`;
  return <label className="workspace-range">
    <span>{label}</span>
    <input type="range" aria-label={label} {...ranges[name]} value={value} aria-valuetext={text}
      onChange={event => workspace.update({ [name]: event.target.valueAsNumber })} />
    <span aria-hidden>{text}</span>
  </label>;
}

export default function WorkspaceSettings() {
  const { state, theme, toggleTheme, resetLayout } = useStudio();
  const { uiScale, scaleFailed, wrap, lineNumbers } = useWorkspaceSettings();
  function restore() {
    workspace.update(appearanceDefaults);
    if (theme === 'light') toggleTheme();
  }
  return <section className="route-card workspace-settings" aria-label="Workspace settings">
    <h2><Monitor size={15} aria-hidden />Workspace</h2>
    <Range name="uiScale" label="UI scale" unit="%" />
    {scaleFailed && <span role="alert">Could not apply this scale to the window.</span>}
    <div className="workspace-buttons">
      <button type="button" className="tb-btn" onClick={toggleTheme}>Switch to {theme === 'dark' ? 'light' : 'dark'} theme</button>
      <button type="button" className="tb-btn" disabled={uiScale === 100} onClick={() => workspace.update({ uiScale: 100 })}>Reset scale</button>
    </div>
    <h2><Code2 size={15} aria-hidden />Editor</h2>
    <Range name="fontSize" label="Font size" unit=" px" />
    <Range name="tabSize" label="Tab size" unit=" columns" />
    <Range name="indentSize" label="Indent size" unit=" spaces" />
    <div className="workspace-checks">
      <label><input type="checkbox" checked={wrap} onChange={event => workspace.update({ wrap: event.target.checked })} />Wrap lines</label>
      <label><input type="checkbox" checked={lineNumbers} onChange={event => workspace.update({ lineNumbers: event.target.checked })} />Line numbers</label>
    </div>
    <small>Tab accepts the selected suggestion, otherwise it indents with spaces. Escape dismisses suggestions. Tab size sets the width of existing tabs.</small>
    <h2><SlidersHorizontal size={15} aria-hidden />Git &amp; Map</h2>
    <Range name="diffPollSec" label="Git refresh interval" unit=" s" />
    <small>Use Refresh Git to enable updates while Chat works. Hiding Git or viewing a diff pauses updates.</small>
    <Range name="mapDepth" label="Map search depth" unit=" levels" />
    <small>Use Search subfolders in Map to look deeper. Typing only filters loaded names and paths.</small>
    <h2>Resets</h2>
    <div className="workspace-buttons">
      <button type="button" className="tb-btn" disabled={!state.project}
        onClick={() => window.dispatchEvent(new Event('studio:clear-recent-files'))}>Clear recent files</button>
      <button type="button" className="tb-btn" onClick={resetLayout}>Reset layout</button>
      <button type="button" className="tb-btn" onClick={restore}>Restore appearance defaults</button>
    </div>
    <small>Appearance defaults restore the dark theme, 100% scale and editor settings. Files and chats stay open.</small>
  </section>;
}
