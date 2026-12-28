// Public IDs only. The host validates these again before using or saving them.
export function idText(value) {
  return typeof value === 'string' && /^[a-zA-Z0-9._+:/-]{0,192}$/.test(value) && !value.includes('//') &&
    !/\b(?:sk[-_]|gh[pousr]_|github_pat_|hf_|xox[baprs]-|AIza|AKIA|ASIA|glpat-|eyJ)/i.test(value);
}

export const validModel = value => idText(value) && value.split('/').every(part => /^[a-zA-Z0-9]/.test(part));
export const validProfile = value => typeof value === 'string' && /^[a-z][a-z0-9_-]{0,31}$/.test(value) &&
  !/^(?:con|prn|aux|nul|com\d|lpt\d)$/.test(value);
export function validEndpoint(value) {
  const match = /^http:\/\/(?:localhost|127\.0\.0\.1|\[::1\]):([1-9]\d{0,4})\/v1$/.exec(value);
  return !!match && Number(match[1]) <= 65535;
}

export function routeLocked({ chat, review }, writing = {}) {
  return chat.busy || !!chat.pending.length || review.locked || Object.values(writing).some(Boolean);
}

function supported(entry) {
  if (!entry || !validModel(entry.id) || entry.id.includes('/') || !Array.isArray(entry.models)) return false;
  if (entry.id === 'custom') return entry.kind === 'local';
  if (entry.id === 'openai-codex') return entry.kind === 'codex';
  return entry.kind === 'key';
}

// Only the embedded public catalog is shared for the life of this webview. Account
// state stays in the native snapshot; reopening a panel never reuses old credentials.
export function createCatalog() {
  const listeners = new Set();
  let snapshot = { entries: [], loading: false, error: '' };
  function publish(entries, loading, error = '') {
    snapshot = { entries, loading, error };
    listeners.forEach(listener => listener());
  }
  return {
    getSnapshot: () => snapshot,
    subscribe(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    async load(call) {
      if (snapshot.loading || snapshot.entries.length) return;
      publish([], true);
      try {
        const entries = (await call('setup.catalog')).filter(supported);
        if (!entries.length) throw Error('No supported providers in the embedded catalog.');
        publish(entries, false);
      } catch (error) {
        publish([], false, error.message);
      }
    },
  };
}

export function modelOptions(entry, setup, chat) {
  if (!entry) return [];
  const saved = [setup, chat].filter(item => item.provider === entry.id).map(item => item.model);
  return [...new Set([...saved, ...entry.models].filter(validModel))];
}

export function connected(entry, setup) {
  if (!supported(entry)) return false;
  if (entry.kind === 'local') return validEndpoint(setup.endpoint);
  return entry.kind === 'codex' ? setup.codex : setup.keys.includes(entry.id);
}

export function routeArgs({ id, version }, setup, entry, draft, save = false) {
  const { provider, model } = draft;
  if (!supported(entry) || provider !== entry.id || !validModel(model)) return null;
  const endpoint = entry.kind === 'local' ? draft.endpoint : '';
  if (entry.kind === 'local') {
    if (!validEndpoint(endpoint) || (!save && endpoint !== setup.endpoint)) return null;
  } else if (!connected(entry, setup)) return null;
  const route = { id, version, provider, model };
  return save ? { ...route, endpoint } : route;
}
