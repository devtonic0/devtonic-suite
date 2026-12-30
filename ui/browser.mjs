// Keep this in step with browser.valid_request: the bridge drops malformed messages.
export function address(raw) {
  let url = raw.trim();
  if (!url || /[\s\\"<>`\x00-\x1f\x7f]|%(?:0[0ad]|5c)/i.test(url)) return '';
  if (!/^https?:\/\//i.test(url)) {
    const local = /^(?:localhost|127\.0\.0\.1|\[::1\])(?=[:/?#]|$)/i.test(url);
    if (!local && /^[a-z][\w+.-]*:/i.test(url) && !/^[\w-]+(?:\.[\w-]+)+:\d+(?:[/?#]|$)/.test(url)) return '';
    url = (local ? 'http://' : 'https://') + url;
  }
  const host = url.split('://')[1].split(/[/?#]/)[0];
  if (!host || /[@%]|:$/.test(host)) return '';
  try {
    const parsed = new URL(url);
    if (parsed.port === '0' || parsed.href.length > 2048 || !/^[a-z0-9._:\[\]-]+$/i.test(parsed.hostname)) return '';
    return parsed.href;
  } catch { return ''; }
}

export function remember(previous, url) {
  const [page] = url.split(/[?#]/);
  return [page, ...previous.filter(item => item !== page)].slice(0, 6);
}

export function previewBox(rect, width, height, covered = false, { clips = [], toasts = [], updates = [] } = {}) {
  if (covered || ![width, height].every(n => Number.isInteger(n) && n > 0 && n <= 65536)) return null;
  let left = 0, top = 0, right = width, bottom = height;
  for (const area of [rect, ...clips]) {
    if (!area || ![area.left, area.top, area.right, area.bottom].every(Number.isFinite)) return null;
    left = Math.max(left, area.left);
    top = Math.max(top, area.top);
    right = Math.min(right, area.right);
    bottom = Math.min(bottom, area.bottom);
  }

  // Reserve only the strips where Suite controls actually overlap the visible slot.
  const overlaps = area => Math.max(left, area.left) < Math.min(right, area.right)
    && Math.max(top, area.top) < Math.min(bottom, area.bottom);
  for (const area of toasts) if (overlaps(area)) top = area.bottom;
  for (const area of updates) if (overlaps(area)) bottom = area.top;

  // Round inward, retaining the full CSS viewport for native DPI/zoom mapping.
  const box = [Math.ceil(left), Math.ceil(top), Math.floor(right), Math.floor(bottom), width, height];
  return box[0] < box[2] && box[1] < box[3] ? box : null;
}
