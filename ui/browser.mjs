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
