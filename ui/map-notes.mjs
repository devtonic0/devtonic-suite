const marks = { bold: '**', italic: '_', code: '`' };
const prefixes = { heading: '## ', list: '- ', quote: '> ' };

// Offsets use the same UTF-16 units as textarea.selectionStart/End.
export function formatNote(text, start, end, format) {
  const mark = marks[format];
  if (mark) {
    const before = text.slice(0, start), after = text.slice(end);
    const body = text.slice(start, end) || 'text';
    if (start !== end && before.endsWith(mark) && after.startsWith(mark)) {
      return { text: before.slice(0, -mark.length) + body + after.slice(mark.length),
        start: start - mark.length, end: end - mark.length };
    }
    start += mark.length;
    return { text: before + mark + body + mark + after, start, end: start + body.length };
  }
  const prefix = prefixes[format];
  const from = text.slice(0, start).lastIndexOf('\n') + 1;
  const newline = text.indexOf('\n', end > start ? end - 1 : end);
  const to = newline < 0 ? text.length : newline;
  const lines = text.slice(from, to).split('\n');
  const remove = lines.every(line => line.startsWith(prefix));
  const block = lines.map(line => remove ? line.slice(prefix.length) : prefix + line).join('\n');
  const caret = remove ? Math.max(from, start - prefix.length) : start + prefix.length;
  return { text: text.slice(0, from) + block + text.slice(to),
    start: start === end ? caret : from, end: start === end ? caret : from + block.length };
}
