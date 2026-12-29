import { useSyncExternalStore } from 'react';
import { preference } from './bridge.js';

export const appearanceDefaults = Object.freeze({
  uiScale: 100, fontSize: 12.5, tabSize: 4, indentSize: 2, wrap: false, lineNumbers: true,
});
const defaults = { ...appearanceDefaults, diffPollSec: 8, mapDepth: 6 };
export const ranges = {
  uiScale: { min: 70, max: 160, step: 5 },
  fontSize: { min: 10, max: 24, step: .5 },
  tabSize: { min: 1, max: 8, step: 1 },
  indentSize: { min: 1, max: 8, step: 1 },
  diffPollSec: { min: 3, max: 30, step: 1 },
  mapDepth: { min: 3, max: 9, step: 1 },
};

// Only these numbers and flags may cross the storage boundary, never paths,
// chat data, or transient status from the native window.
function settings(input) {
  const values = { ...defaults };
  for (const key of Object.keys(defaults)) {
    const value = input?.[key];
    const range = ranges[key];
    if (range ? Number.isFinite(value) && value >= range.min && value <= range.max &&
      Number.isInteger((value - range.min) / range.step) : typeof value === 'boolean') values[key] = value;
  }
  return values;
}

export function createWorkspaceSettings(storage = preference) {
  let saved;
  try { saved = JSON.parse(storage('workspace')); } catch { /* Missing or obsolete preferences. */ }
  let snapshot = { ...settings(saved), scaleFailed: false };
  const listeners = new Set();
  function subscribe(listener) {
    listeners.add(listener);
    return () => listeners.delete(listener);
  }
  function publish(next) {
    snapshot = next;
    listeners.forEach(listener => listener());
  }
  function update(changes) {
    const next = settings({ ...snapshot, ...changes });
    if (Object.keys(next).every(key => next[key] === snapshot[key])) return;
    storage('workspace', JSON.stringify(next));
    publish({ ...next, scaleFailed: snapshot.scaleFailed && next.uiScale === snapshot.uiScale });
  }
  function bindScale(call) {
    let previous, version = 0;
    async function apply() {
      const percent = snapshot.uiScale;
      if (percent === previous) return;
      previous = percent;
      const id = ++version;
      let failed;
      try { failed = await call('ui.scale', { percent }) === false; }
      catch { failed = true; }
      if (id === version && failed !== snapshot.scaleFailed) publish({ ...snapshot, scaleFailed: failed });
    }
    const unsubscribe = subscribe(apply);
    apply();
    return () => { version++; unsubscribe(); };
  }
  return { getSnapshot: () => snapshot, subscribe, update, bindScale };
}

// One store per renderer. It survives dock moves and project changes, including
// in system webviews where file storage is disabled.
export const workspace = createWorkspaceSettings();
export function useWorkspaceSettings(key) {
  const read = () => key ? workspace.getSnapshot()[key] : workspace.getSnapshot();
  return useSyncExternalStore(workspace.subscribe, read, read);
}
