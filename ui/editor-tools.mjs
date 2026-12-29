import { countColumn, findColumn } from '@codemirror/state';

export function rememberFile(recent, path) {
  return [path, ...recent.filter(item => item !== path)].slice(0, 10);
}

export function editorSnapshot(file, cursor, recent) {
  return { path: file.path, cursor, recent: recent.slice(0, 10) };
}

export function restoreOffset(doc, offset) {
  const pos = Math.max(0, Math.min(offset, doc.length));
  // A file may have changed since we saved the UTF-16 offset.
  return pos && /[\uDC00-\uDFFF]/.test(doc.sliceString(pos, pos + 1)) ? pos - 1 : pos;
}

export function breadcrumbs(path) {
  const parts = path.split('/');
  return parts.map((name, i) => ({ name, path: parts.slice(0, i + 1).join('/') }));
}

// Count grapheme clusters, with a tab as one character. Both controls use
// one-based positions; only CodeMirror's internal offsets are UTF-16.
export function cursorPosition({ doc, selection }) {
  const { head } = selection.main;
  const row = doc.lineAt(head);
  return { line: row.number, column: countColumn(row.text, 1, head - row.from) + 1 };
}

export function lineAnchor(doc, value) {
  const match = /^(\d+)(?:\s*:\s*(\d+))?$/.exec(value.trim());
  if (!match) return null;
  const line = Number(match[1]);
  const column = Number(match[2] ?? 1);
  if (line < 1 || line > doc.lines || !Number.isSafeInteger(column) || column < 1) return null;
  const row = doc.line(line);
  return row.from + findColumn(row.text, column - 1, 1);
}
