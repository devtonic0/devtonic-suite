// The bridge already filters private paths and bounds each listing. Keep the
// drawing smaller still, without making later entries unreachable by name.
export const PAGE_SIZE = 12;
export const PREVIEW_SIZE = 5;
export const FOLDER_LIMIT = 32, MATCH_LIMIT = 120;
const termFor = query => query.trim().toLowerCase().replaceAll('\\', '/');

// Only the explicit Search subfolders action walks below the loaded nodes.
// Use paths returned by the selected project's filtered listings, never the
// search text. One request at a time keeps cancellation and host work bounded.
export async function searchSubfolders(call, { entries, branch, depth, query }, signal) {
  const term = termFor(query);
  if (!term || signal.aborted) return null;
  const queue = [], matches = [];
  let limited = false, scanned = 0;
  function enqueue(items, level) {
    if (level > depth) return;
    for (const item of items) {
      if (!item.folder || !item.path) continue;
      if (queue.length === FOLDER_LIMIT) { limited = true; break; }
      queue.push({ path: item.path, level });
    }
  }
  enqueue(entries, 2); // The current listing is the first level.
  for (const { path, level } of queue) {
    let listing;
    try { listing = branch?.path === path ? branch : await call('files.list', { path }); }
    catch { limited = true; }
    if (signal.aborted) return null;
    if (!listing?.entries) { limited = true; continue; }
    scanned++;
    if (listing.limited) limited = true;
    enqueue(listing.entries, level + 1);
    if (listing === branch) continue; // Already included in the live filter.
    for (const item of listing.entries) {
      if (!item.path.toLowerCase().includes(term)) continue;
      if (matches.length === MATCH_LIMIT) return { matches, scanned, limited: true };
      matches.push(item);
    }
  }
  return { matches, scanned, limited };
}

export function mapView(entries, { expanded, query = '', page = 0 }, children = [], extra = []) {
  const term = termFor(query);
  let matches = entries;
  if (term) {
    const rank = ({ name }) => {
      const base = name.toLowerCase();
      return base === term ? 0 : base.startsWith(term) ? 1 : base.includes(term) ? 2 : 3;
    };
    matches = entries.concat(expanded ? children : [], extra)
      .filter(item => item.path.toLowerCase().includes(term)).sort((a, b) => rank(a) - rank(b));
  }
  // Search pages are independent of the page that owns the expanded folder.
  const branch = !term && expanded ? entries.findIndex(item => item.path === expanded) : -1;
  if (branch >= 0) page = Math.floor(branch / PAGE_SIZE);
  const total = matches.length;
  page = Math.max(0, Math.min(page, Math.ceil(total / PAGE_SIZE) - 1));
  const nodes = matches.slice(page * PAGE_SIZE, (page + 1) * PAGE_SIZE);
  if (branch >= 0) {
    nodes.splice(branch % PAGE_SIZE + 1, 0, ...children.slice(0, PREVIEW_SIZE).map(item => ({ ...item, parent: expanded })));
  }
  return { nodes, total, page };
}

// Lay out a two-sided tree around the current folder. In a narrow dock the
// hub moves above a single trunk. HTML buttons and SVG share the same boxes.
export function mapLayout(items, width, zoom) {
  const scale = zoom / 100;
  const compact = width < 560 * scale;
  const gap = 12 * scale, h = 42 * scale, step = h + gap;
  const hubWidth = Math.min(154 * scale, width - 20);
  const hub = { x: (width - hubWidth) / 2, y: gap, w: hubWidth, h: 54 * scale };
  const inset = compact ? 26 : (width - hubWidth) / 2 - 48 * scale;
  const first = compact ? hub.y + hub.h + 2 * gap : gap;
  const rows = [[], []];
  let side = 0;
  const nodes = items.map(item => {
    if (!compact && !item.parent) side = 1 - side;
    const row = rows[side];
    const indent = item.parent ? 20 * scale : 0;
    const x = compact ? inset : side ? 10 : width - inset;
    const w = compact ? width - inset - 10 : inset - 10;
    const box = { ...item, x: x + indent, y: first + step * row.length, w: w - indent, h };
    row.push(box);
    return box;
  });
  const count = Math.max(...rows.map(row => row.length));
  const height = Math.max(hub.h + 2 * gap, first + count * step);
  if (!compact) hub.y = (height - hub.h) / 2;
  for (const [side, row] of rows.entries()) {
    let parent;
    for (const node of row) {
      if (!compact) node.y += (count - row.length) * step / 2;
      const y = node.y + h / 2;
      if (node.parent) {
        const x = parent.x + 9 * scale;
        node.link = `M${x},${parent.y + h} V${y - 7} Q${x},${y} ${node.x},${y}`;
      } else if (compact) {
        node.link = `M${hub.x},${hub.y + hub.h / 2} H10 V${y - 8} Q10,${y} ${node.x},${y}`;
      } else {
        const from = side ? hub.x : hub.x + hub.w;
        const to = side ? node.x + node.w : node.x;
        const mid = (from + to) / 2, center = height / 2;
        node.link = `M${from},${center} C${mid},${center} ${mid},${y} ${to},${y}`;
      }
      if (!node.parent) parent = node;
    }
  }
  return { hub, nodes, height, compact };
}
