import test from 'node:test';
import assert from 'node:assert/strict';
import { EditorState } from '@codemirror/state';
import { breadcrumbs, cursorPosition, editorSnapshot, lineAnchor, rememberFile, restoreOffset } from '../editor-tools.mjs';

test('restore records paths and a cursor only, and tolerates a shortened or changed document', () => {
  const file = { path: 'a.js', text: 'do not save this buffer', revision: 'old' };
  const { doc } = EditorState.create({ doc: 'a💡b' });
  assert.deepEqual(editorSnapshot(file, 3, ['a.js']), { path: 'a.js', cursor: 3, recent: ['a.js'] });
  assert.equal(restoreOffset(doc, 3), 3);
  assert.equal(restoreOffset(doc, 2), 1);
  assert.equal(restoreOffset(doc, 500), doc.length);
  assert.equal(restoreOffset(doc, -1), 0);
});

test('recent paths are most-recent-first, exact, bounded and local to the supplied list', () => {
  const opened = Object.freeze(['lib/util.js', 'src/util.js', 'src/Util.js']);
  assert.deepEqual(rememberFile(opened, 'src/util.js'), ['src/util.js', 'lib/util.js', 'src/Util.js']);
  const project = Array.from({ length: 12 }, (_, i) => `src/${i}.js`).reduce(rememberFile, []);
  assert.equal(project.length, 10);
  assert.equal(project[0], 'src/11.js');
  assert.equal(project.at(-1), 'src/2.js');
  assert.deepEqual(rememberFile([], 'hello.py'), ['hello.py']);
});

test('breadcrumb targets are exact project-relative paths, including repeated names', () => {
  assert.deepEqual(breadcrumbs('hello.py'), [{ name: 'hello.py', path: 'hello.py' }]);
  assert.deepEqual(breadcrumbs('ui/ui/some file [1].js'), [
    { name: 'ui', path: 'ui' }, { name: 'ui', path: 'ui/ui' },
    { name: 'some file [1].js', path: 'ui/ui/some file [1].js' },
  ]);
});

test('go to line uses one-based logical lines and optional columns, stopping at line end', () => {
  const { doc } = EditorState.create({ doc: 'abc\r\ndef\r\n\r\n' });
  assert.equal(lineAnchor(doc, '1'), 0);
  assert.equal(lineAnchor(doc, ' 2 : 3 '), 6);
  assert.equal(lineAnchor(doc, '2:999'), doc.line(2).to);
  assert.equal(lineAnchor(doc, '3:2'), doc.line(3).from);
  assert.equal(lineAnchor(doc, '4'), doc.length);
  assert.equal(lineAnchor(EditorState.create().doc, '1:1'), 0);
});

test('invalid or out-of-range destinations do not move the selection', () => {
  const { doc } = EditorState.create({ doc: 'abc\ndef' });
  for (const value of ['', '0', '3', '-1', '1.1', '2:', '1:0', '1:2:3', '2x', '1:9007199254740992']) {
    assert.equal(lineAnchor(doc, value), null, value);
  }
});

test('status and navigation agree at the selection head across tabs, emoji and combining marks', () => {
  const state = EditorState.create({ doc: 'first\n\t💡e\u0301x' });
  const head = lineAnchor(state.doc, '2:4');
  assert.equal(head, state.doc.length - 1);
  const selected = state.update({ selection: { anchor: 0, head } }).state;
  assert.deepEqual(cursorPosition(selected), { line: 2, column: 4 });
  const edited = selected.update({ changes: { from: 0, insert: 'new\n' } }).state;
  assert.deepEqual(cursorPosition(edited), { line: 3, column: 4 });
  assert.deepEqual(cursorPosition(state), { line: 1, column: 1 });
});
