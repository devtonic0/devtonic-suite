const phones = new Map([
  ['connecting', 'Connecting…'], ['waiting', 'Waiting for a scan'], ['confirming', 'Check the code'],
  ['linked', 'Phone linked'], ['reconnecting', 'Reconnecting…'], ['expired', 'Invitation expired'],
  ['unavailable', 'Saved link unavailable'], ['offline', 'Relay offline'], ['closed', 'Not linked'],
]);

export const initialAccess = Object.freeze({ full: false, count: 0, phone: 'closed' });
export function changeAccess(value) {
  if (!phones.has(value?.phone)) return initialAccess;
  const scopes = typeof value.work === 'boolean' && typeof value.windows === 'boolean'
    ? { work: value.work, windows: value.windows } : {};
  if (['linked', 'reconnecting'].includes(value.phone) && typeof value.workerTitles === 'boolean') {
    scopes.workerTitles = value.workerTitles;
  }
  if (typeof value.full !== 'boolean' || !Number.isSafeInteger(value.count) || value.count < 0) {
    return { full: false, count: null, phone: value.phone, ...scopes };
  }
  return { full: value.full, count: value.count, phone: value.phone, ...scopes };
}
export const linkLabel = phase => phones.get(phase) || phones.get('closed');
export const canUnlink = phase => phones.has(phase) && !['closed', 'expired', 'offline'].includes(phase);
export function accessLabel(enabled, access = initialAccess, review = false) {
  if (!enabled) return 'Chat only';
  if (access.count === null) return 'Permissions unavailable';
  if (access.full) return 'Full access';
  return access.count ? 'Saved rules' : review ? 'Ask first' : 'Project access';
}
