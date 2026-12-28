import { createContext, useContext } from 'react';

export const StudioContext = createContext(null);
export const useStudio = () => useContext(StudioContext);

// The native side supplies the capability only after the installed page finishes loading.
// Requests are bound to a workspace generation, including callbacks from unmounted panels.
export function connect(token, initial, publish) {
  let epoch = initial.epoch;
  let sequence = 0;
  const pending = new Map();
  window.receiveStudio = ({ id, state, data, error }) => {
    if (state && state.epoch >= epoch) {
      epoch = state.epoch;
      publish(state);
    }
    const reply = pending.get(id);
    if (!reply) return;
    pending.delete(id);
    if (error) reply.reject(new Error(error));
    else if (reply.epoch !== epoch && reply.name !== 'project.pick') reply.reject(new Error('The project changed.'));
    else reply.resolve(data);
  };
  return (generation, name, args = {}) => new Promise((resolve, reject) => {
    if (generation !== epoch) return reject(new Error('The project changed.'));
    const id = ++sequence;
    const raw = JSON.stringify({ token, id, epoch, name, args });
    if (raw.length > 4_000_000) return reject(new Error('This request is too large.'));
    pending.set(id, { epoch, name, resolve, reject });
    try {
      window.suite.postMessage(raw);
    } catch {
      pending.delete(id);
      reject(new Error('The native workspace is not available.'));
    }
  });
}

// Only appearance and tab IDs/sizes are stored. Never persist project or chat data here.
export function preference(key, value) {
  try {
    if (value === undefined) return localStorage.getItem(`suite.${key}`);
    localStorage.setItem(`suite.${key}`, value);
  } catch { /* Some system webviews disable file storage. */ }
}
