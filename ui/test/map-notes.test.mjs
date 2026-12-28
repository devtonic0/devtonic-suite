import test from 'node:test';
import assert from 'node:assert/strict';
import { formatNote } from '../map-notes.mjs';

test('inline Markdown keeps the selection and toggles off without changing surrounding text', () => {
  for (const [format, marker] of [['bold', '**'], ['italic', '_'], ['code', '`']]) {
    const note = '✎ hello!';
    const edit = formatNote(note, 2, 7, format);
    assert.equal(edit.text, `✎ ${marker}hello${marker}!`);
    assert.equal(edit.text.slice(edit.start, edit.end), 'hello');
    assert.deepEqual(formatNote(edit.text, edit.start, edit.end, format), { text: note, start: 2, end: 7 });
  }
  const empty = formatNote('ab', 1, 1, 'bold');
  assert.equal(empty.text, 'a**text**b');
  assert.equal(empty.text.slice(empty.start, empty.end), 'text');
});

test('line formatting includes partial lines, excludes a trailing boundary, and toggles cleanly', () => {
  const note = 'one\ntwo\nthree';
  for (const [format, prefix] of [['heading', '## '], ['list', '- '], ['quote', '> ']]) {
    const edit = formatNote(note, 1, 8, format);
    assert.equal(edit.text, `${prefix}one\n${prefix}two\nthree`);
    assert.equal(formatNote(edit.text, edit.start, edit.end, format).text, note);
  }
  assert.deepEqual(formatNote('a\n', 2, 2, 'list'), { text: 'a\n- ', start: 4, end: 4 });
});
