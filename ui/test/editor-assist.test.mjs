import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { compileFunction } from 'node:vm';
import { buildSync } from 'esbuild';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

// Exercise the same state creation and status control as the dock, without a
// native window, filesystem bridge or browser profile.
const require = createRequire(import.meta.url);
const { language, syntaxTree, syntaxTreeAvailable } = require('@codemirror/language');
const { forceLinting, forEachDiagnostic, nextDiagnostic } = require('@codemirror/lint');
const { undo } = require('@codemirror/commands');
const { ViewPlugin, runScopeHandlers } = require('@codemirror/view');
const { autocompletion, completionStatus, currentCompletions, selectedCompletion } = require('@codemirror/autocomplete');
const react = require('react');
const mod = {};
const bundle = buildSync({ stdin: { resolveDir: fileURLToPath(new URL('../', import.meta.url)), loader: 'jsx',
  contents: readFileSync(new URL('../Code.jsx', import.meta.url), 'utf8') +
    '\nexport { display, lock, LineControl, inspectError, nextError, currentLanguage };' },
  platform: 'node', packages: 'external', loader: { '.css': 'empty' }, bundle: true, write: false });
compileFunction(bundle.outputFiles[0].text, ['module', 'require'])(mod, id =>
  id === 'react' ? { ...react, useLayoutEffect: react.useEffect } : require(id));
const { display, lock, LineControl, inspectError, nextError, currentLanguage } = mod.exports;
function open(path, text, locked = false) {
  const view = { scrollDOM: {}, plugin: () => null, setState(state) { this.state = state; },
    dispatch: spec => { view.state = spec.state || view.state.update(spec).state; } };
  display({ view, options: [], cursor: {}, studio: { theme: 'dark', state: { review: { locked } } } }, null, { path, text });
  return view;
}
function status(view) {
  return renderToStaticMarkup(createElement(LineControl, { view }));
}

test('extensionless scripts and data get the real grammar, including env and versioned interpreters', () => {
  for (const [text, grammar] of [
    ['#!/usr/bin/env -S python3.12 -u\nprint(42)', 'python'],
    ['#!/opt/bin/node\nconsole.log(1)', 'javascript'],
    ['\uFEFF#!/usr/bin/env ts-node\nconst value: number = 3;', 'typescript'],
    ['def run(value):\n    return value', 'python'],
    ['const run = () => true;', 'javascript'],
    ['export interface Row { key: string }', 'typescript'],
    ['  {"answer": 42}', 'json'], ['[ {"active": true} ]', 'json'],
    ['<!doctype html>\n<html></html>', 'html'], ['<?xml version="1.0"?><doc/>', 'xml'],
    ['fn main() {}', 'rust'], ['#include <iostream>\nint main() {}', 'cpp'],
  ]) assert.equal(open('bin/run', text).state.facet(language)?.name, grammar, text);
});

test('status names the detected language; a filename wins over conflicting content', () => {
  for (const [path, name] of [
    ['src/view.TSX', 'TSX'], ['a.jsx', 'JSX'], ['view.mts', 'TypeScript'], ['app.cjs', 'JavaScript'],
    ['lib/stub.pyi', 'Python'], ['src/main.rs', 'Rust'], ['style.css', 'CSS'], ['file.svg', 'SVG'],
    ['docs/README.md', 'Markdown'], ['queries.sql', 'SQL'], ['data.json', 'JSON'], ['dir/config.jsonc', 'JSONC'],
    ['web/Dockerfile', 'Dockerfile'], ['app/Makefile', 'Makefile'], ['.bashrc', 'Shell'], ['.zshrc', 'Shell'],
    ['Cargo.toml', 'TOML'], ['workflow.yml', 'YAML'], ['lib\\view.cpp', 'C++'], ['setup.sh', 'Shell'],
  ]) assert.ok(status(open(path, '#!/bin/python3\nprint(42)')).includes(`>${name}</span>`), path);
  assert.match(status(open('bin/task', '#!/usr/bin/env bash\necho ok')), />Shell<\/span>/);
});

test('unknown prose, unrelated interpreters and evidence beyond the sample stay plain text', () => {
  for (const text of ['Please import the data.', 'A list:\n- one\n- two', '#!/usr/bin/other python\nconst n = 1;',
    ' '.repeat(5000) + 'def hidden():\n    pass']) {
    const view = open('note.unknown', text);
    assert.equal(view.state.facet(language), null);
    assert.match(status(view), />Plain text<\/span>/);
  }
});

test('prefer fenced Markdown and common config dialects to a misleading code grammar', async () => {
  const sample = '# Example\n\n```js\nconst unfinished = ;\n```';
  const view = open('instructions', sample);
  assert.match(status(view), />Markdown<\/span>/);
  assert.deepEqual(await lint(view), []);
  for (const file of ['.eslintrc', 'tools/.eslintrc.json', '.vscode/tasks.json']) {
    const config = open(file, '{"rules": { /* project rule */ }}');
    assert.match(status(config), />JSONC<\/span>/);
    assert.deepEqual(await lint(config), []);
  }
});

test('editing an extensionless buffer re-detects in place, including undo', () => {
  const view = open('run', '');
  const text = '#!/usr/bin/python3\nprint(1)';
  view.dispatch({ changes: { from: 0, insert: text }, selection: { anchor: text.length } });
  assert.equal(view.state.facet(language)?.name, 'python');
  assert.equal(view.state.selection.main.head, text.length);
  assert.match(status(view), />Python<\/span>/);
  assert.equal(undo(view), true);
  assert.equal(view.state.doc.length, 0);
  assert.equal(view.state.facet(language), null);
  assert.match(status(view), />Plain text<\/span>/);
});

// Drive CodeMirror's actual lint plugin immediately instead of sleeping for
// its debounce. The view only has to handle the resulting transaction.
async function lint(view, host = { plugin: spec => spec.create(view) }) {
  forceLinting(host);
  await Promise.resolve();
  const errors = [];
  forEachDiagnostic(view.state, (error, from, to) => errors.push({ ...error, from, to }));
  return errors;
}

test('strict JSON reports a single navigable error at the UTF-16 offset and clears after repair', async () => {
  const source = '{"💡": true,\n "broken": }';
  const view = open('config.json', source);
  const errors = await lint(view);
  assert.equal(errors.length, 1);
  assert.equal(errors[0].severity, 'error');
  assert.equal(errors[0].from, source.indexOf('}'));
  assert.ok(errors[0].message.length > 5);
  assert.match(status(view), /<button[^>]*class="code-problems"[^>]*aria-label="1 error[^"\n]*next error/i);
  assert.equal(nextDiagnostic(view), true);
  assert.equal(view.state.selection.main.from, errors[0].from);
  view.dispatch({ changes: { from: errors[0].from, insert: 'false' } });
  assert.deepEqual(await lint(view), []);
  assert.doesNotMatch(status(view), /\d+ errors?[^"\n]*next error/i);
});

test('syntax errors follow edits to native grammars, not the interpreter or an external checker', async () => {
  for (const [path, good, bad] of [
    ['lib.js', 'const ok = 1;', 'const broken = ;'],
    ['main.ts', 'interface Row { id: number }', 'const item: number = ;'],
    ['main.tsx', 'const v = <div />;', 'const v = <div;'],
    ['run', '#!/usr/bin/env python3\nprint(42)', '#!/usr/bin/env python3\ndef missing(:\n    pass'],
    ['main.rs', 'fn main() {}', 'fn main( { let n = ; }'],
    ['app.cpp', 'int main() { return 0; }', 'int main( { return 0; }'],
    ['app.css', 'body { color: black; }', 'body { color: black; '],
    ['site.html', '<div><b>OK</b></div>', '<div></span>'],
    ['data.xml', '<doc>ok</doc>', '<doc></oops>'],
  ]) {
    const view = open(path, good);
    assert.deepEqual(await lint(view), [], path);
    view.dispatch({ changes: { from: 0, to: view.state.doc.length, insert: bad } });
    const errors = await lint(view);
    assert.ok(errors.length, `${path}: ${syntaxTree(view.state)}`);
    for (const problem of errors) {
      assert.equal(problem.severity, 'error');
      assert.ok(problem.message.length > 5);
      assert.ok(problem.from >= 0 && problem.to >= problem.from && problem.to <= bad.length);
    }
    assert.ok(undo(view));
    assert.deepEqual(await lint(view), [], path);
  }
});

test('a missing assignment value highlights the offending token rather than invisible whitespace', async () => {
  const view = open('main.js', 'const amount =   ;');
  const [problem] = await lint(view);
  assert.equal(view.state.sliceDoc(problem.from, problem.to), ';');
  assert.match(problem.message, /value after/i);
});

test('skip unrelated grammars and lenient configs, not ordinary strict JSON files', async () => {
  const comments = '{\n  // comment\n  "item": 1,\n}';
  assert.equal((await lint(open('package.json', comments))).length, 1);
  for (const path of ['settings.jsonc', 'tsconfig.base.json', 'jsconfig.json', '.vscode/settings.json',
    'config.json5', 'site.vue', 'page.svelte', 'style.scss', 'style.sass', 'style.less', 'README.md', 'run.sh', 'notes.txt']) {
    assert.deepEqual(await lint(open(path, comments)), [], path);
  }
});

test('HTML and XML distinguish explicit tag mismatches from optional HTML closures', async () => {
  assert.deepEqual(await lint(open('list.html', '<ul><li>a<li>b</ul>')), []);
  for (const path of ['doc.html', 'doc.xml', 'icon.svg']) {
    const view = open(path, '<item></other>');
    const [error] = await lint(view);
    assert.equal(error?.from, 6, `${path}: ${syntaxTree(view.state)}`);
    assert.match(error.message, /closing tag/i);
  }
});

// Keep the actual lint plugin mounted: forceLinting only flushes an already
// scheduled check. A fresh plugin would hide a missing refresh after parsing.
function backgroundChecks(t, view) {
  const plugins = new Map();
  const idle = new Set();
  view.dom = { ownerDocument: { defaultView: {
    requestIdleCallback(run) { idle.add(run); return run; },
    cancelIdleCallback(run) { idle.delete(run); },
  } } };
  const installed = spec => currentLanguage(view.state).extension.flat(Infinity).includes(spec);
  view.plugin = spec => {
    if (!installed(spec)) return null;
    if (!plugins.has(spec)) plugins.set(spec, spec.create(view));
    return plugins.get(spec);
  };
  const dispatch = view.dispatch;
  view.dispatch = spec => {
    const startState = view.state;
    dispatch(spec);
    const { state } = view;
    for (const [key, plugin] of plugins) {
      if (installed(key)) plugin.update?.({ startState, state, docChanged: startState.doc !== state.doc });
      else { plugin.destroy?.(); plugins.delete(key); }
    }
  };
  function destroy() {
    for (const plugin of plugins.values()) plugin.destroy?.();
    plugins.clear();
  }
  function drain(deadline = { timeRemaining: () => 5 }) {
    let calls = 0;
    for (const run of idle) {
      assert.ok(++calls <= 300, 'idle parsing must eventually stop');
      idle.delete(run);
      run(deadline);
    }
  }
  t.after(destroy);
  return { idle, destroy, drain, flush: () => lint(view, view) };
}

const longScript = 'const broken = ;\nfunction run() {\n' + '  work();\n'.repeat(15_360) + '}\nconst last = ;';

test('idle parsing finds both ends of a 150 KiB script without scrolling or reporting a false EOF', async t => {
  const view = open('long.js', longScript);
  const checks = backgroundChecks(t, view);
  assert.deepEqual(await checks.flush(), []);
  assert.ok(!syntaxTreeAvailable(view.state));
  view.dispatch({ selection: { anchor: 4 } });
  checks.drain();
  const errors = await checks.flush();
  assert.deepEqual(errors.map(error => error.from), [longScript.indexOf(';'), longScript.lastIndexOf(';')]);
  assert.ok(syntaxTreeAvailable(view.state));
  assert.equal(view.state.selection.main.head, 4);
  assert.equal(checks.idle.size, 0);
});

test('edits invalidate pending checks and restart for the current document', async t => {
  const view = open('run', longScript);
  const checks = backgroundChecks(t, view);
  await checks.flush();
  assert.equal(checks.idle.size, 1);
  const [stale] = checks.idle;
  view.dispatch({ changes: { from: longScript.indexOf(';'), insert: '1' } });
  assert.equal(checks.idle.size, 0);
  await checks.flush();
  stale({ timeRemaining: () => 5 });
  assert.equal(checks.idle.size, 1);
  checks.drain();
  assert.deepEqual((await checks.flush()).map(error => error.from), [longScript.lastIndexOf(';') + 1]);
});

test('removing the grammar or destroying the view cancels work', async t => {
  const view = open('run', longScript);
  const checks = backgroundChecks(t, view);
  await checks.flush();
  assert.equal(checks.idle.size, 1);
  view.dispatch({ changes: { from: 0, insert: '#!/bin/sh\n' } });
  assert.equal(checks.idle.size, 0);
  assert.deepEqual(await checks.flush(), []);
  view.dispatch({ changes: { from: 0, to: view.state.doc.line(2).from } });
  await checks.flush();
  assert.equal(checks.idle.size, 1);
  checks.destroy();
  assert.equal(checks.idle.size, 0);
});

test('the timer fallback yields between slices and stops retrying a stalled parser', async t => {
  const view = open('long.js', longScript);
  const checks = backgroundChecks(t, view);
  const win = view.dom.ownerDocument.defaultView;
  win.setTimeout = win.requestIdleCallback;
  win.clearTimeout = win.cancelIdleCallback;
  delete win.requestIdleCallback;
  const parse = t.mock.method(require('@codemirror/language'), 'ensureSyntaxTree', (state, upto, ms) => {
    assert.equal(state, view.state);
    assert.equal(upto, longScript.length);
    assert.ok(ms > 0 && ms <= 10);
    return null;
  });
  await checks.flush();
  assert.equal(parse.mock.callCount(), 0);
  checks.drain(null);
  assert.ok(parse.mock.callCount() > 1);
  assert.deepEqual(await checks.flush(), []);
  assert.equal(checks.idle.size, 0);
});

test('oversized pastes and languages without tree checks do not request extra parsing', async t => {
  for (const [path, text] of [['huge.js', longScript.repeat(2)], ['note.md', longScript], ['app.jsonc', longScript]]) {
    const view = open(path, text);
    const checks = backgroundChecks(t, view);
    assert.deepEqual(await checks.flush(), [], path);
    assert.equal(checks.idle.size, 0, path);
  }
});

test('error recovery is bounded to one problem per line and twenty per file', async t => {
  const broken = open('broken.js', 'const bad = ; const alsoBad = ;\n'.repeat(45));
  const checks = backgroundChecks(t, broken);
  await checks.flush();
  checks.drain();
  const problems = await checks.flush();
  const lines = problems.map(error => broken.state.doc.lineAt(error.from).number);
  assert.equal(new Set(lines).size, problems.length);
  assert.ok(problems.length > 1 && problems.length <= 20);
});

test('click the correct gutter marker, then wrap to the next error without editing', async () => {
  const view = open('work.js', 'const bad = ;\nconst alsoBad = ;');
  const doc = view.state.doc;
  const [first, second] = await lint(view);
  const hover = [];
  view.plugin = () => ({ activateHover: (_, offset) => hover.push(offset) });
  view.focus = () => {};
  view.documentTop = 30;
  view.lineBlockAtHeight = y => doc.line(y >= 20 ? 2 : 1);
  const marker = { closest: () => marker, matches: () => true, getBoundingClientRect: () => ({ top: 51, height: 12 }) };
  inspectError(view, marker);
  assert.equal(view.state.selection.main.from, second.from);
  assert.equal(hover.at(-1), second.from);
  nextError(view);
  assert.equal(view.state.selection.main.from, first.from);
  assert.equal(hover.at(-1), first.from);
  assert.equal(view.state.doc, doc);
});

const press = (view, key, shiftKey = false) => runScopeHandlers(view, { key, shiftKey }, 'editor');
async function type(view, insert) {
  const from = view.state.doc.length;
  view.dispatch({ changes: { from, insert }, selection: { anchor: from + insert.length }, userEvent: 'input.type' });
  if (completionStatus(view.state) === 'pending') {
    // Mounting CodeMirror's source runner on a pending state flushes its query
    // without a real clock, a fake completion result or a WebView.
    autocompletion().find(extension => extension instanceof ViewPlugin).create(view);
    await Promise.resolve();
  }
  return currentCompletions(view.state).map(option => option.label);
}

test('Tab immediately inserts the selected completion instead of indenting, with one undo step', async () => {
  const view = open('main.py', '');
  await type(view, 'prin');
  assert.equal(selectedCompletion(view.state)?.label, 'print');
  assert.equal(press(view, 'Tab'), true);
  assert.equal(view.state.doc.toString(), 'print');
  assert.equal(completionStatus(view.state), null);
  assert.ok(undo(view));
  assert.equal(view.state.doc.toString(), 'prin');
});

test('same-file identifiers even without a grammar, selectable by arrow key, never from another file', async () => {
  const source = 'launchPreview launchProject launchProject\n';
  const view = open('tasks.txt', source);
  assert.deepEqual(await type(view, 'laun'), ['launchPreview', 'launchProject']);
  assert.ok(press(view, 'ArrowDown'));
  assert.equal(selectedCompletion(view.state)?.label, 'launchProject');
  assert.ok(press(view, 'Tab'));
  assert.equal(view.state.doc.toString(), source + 'launchProject');
  assert.deepEqual(await type(open('other.txt', ''), 'laun'), []);
});

test('native completions, file identifiers and supplemental language words work together', async () => {
  for (const [path, source, prefix, expected] of [
    ['app.js', 'const customEntry = 3;\n', 'customE', 'customEntry'],
    ['app.js', '', 'cons', 'const'], ['app.ts', '', 'conso', 'console'],
    ['app.jsx', 'console.', 'lo', 'log'], ['script.py', '', 'retu', 'return'],
    ['data.json', '{"ready": ', 'tru', 'true'], ['lib.rs', '', 'stru', 'struct'],
    ['lib.cpp', '', 'namesp', 'namespace'], ['run', '#!/bin/bash\n', 'expo', 'export'],
  ]) {
    const view = open(path, source);
    const options = await type(view, prefix);
    assert.equal(options.filter(label => label === expected).length, 1, `${path}: ${options}`);
  }
  assert.deepEqual(await type(open('main.js', 'const localVariable = 3;\n// '), 'localV'), []);
  assert.deepEqual(await type(open('main.py', ''), 'conso'), []);
});

test('code predictions use actual identifiers, not words from comments and strings', async () => {
  const view = open('main.js', '// previewComment\nconst item = { previewName: "previewValue" };\nitem.');
  assert.deepEqual(await type(view, 'previ'), ['previewName']);
  assert.ok(press(view, 'Tab'));
  assert.equal(view.state.doc.line(3).text, 'item.previewName');
  assert.deepEqual(await type(open('main.go', ''), 'gorou'), []);
});

test('Escape cancels suggestions, Tab and Shift-Tab still indent normally and Enter keeps a newline', async () => {
  const view = open('name.txt', 'projectName\n');
  await type(view, 'proje');
  assert.equal(completionStatus(view.state), 'active');
  assert.ok(press(view, 'Escape'));
  assert.equal(completionStatus(view.state), null);
  assert.ok(press(view, 'Tab'));
  assert.equal(view.state.doc.toString(), 'projectName\n  proje');
  assert.ok(press(view, 'Tab', true));
  assert.equal(view.state.doc.toString(), 'projectName\nproje');
  await type(view, 'c');
  assert.equal(completionStatus(view.state), 'active');
  assert.ok(press(view, 'Enter'));
  assert.equal(view.state.doc.toString(), 'projectName\nprojec\n');
});

test('finishing a word by hand retires its no-op suggestion and restores indentation', async () => {
  const view = open('list.txt', 'projectName\n');
  assert.deepEqual(await type(view, 'proje'), ['projectName']);
  assert.deepEqual(await type(view, 'ctName'), []);
  assert.ok(press(view, 'Tab'));
  assert.equal(view.state.doc.toString(), 'projectName\n  projectName');
});

test('Tab indents after a manually finished native Python completion, without an extra undo step', async () => {
  const view = open('main.py', '');
  await type(view, 'prin');
  assert.equal(selectedCompletion(view.state)?.label, 'print');
  await type(view, 't');
  assert.ok(press(view, 'Tab'));
  assert.equal(view.state.doc.toString(), '  print');
  assert.equal(completionStatus(view.state), null);
  assert.ok(undo(view));
  assert.equal(view.state.doc.toString(), 'print');
  assert.ok(undo(view));
  assert.equal(view.state.doc.toString(), '');
});

test('same-label snippets still expand and Tab advances their fields; case changes still apply', async () => {
  const view = open('main.py', '');
  await type(view, 'def');
  assert.ok(press(view, 'Tab'));
  assert.equal(view.state.doc.line(1).text, 'def name(params):');
  assert.equal(view.state.sliceDoc(view.state.selection.main.from, view.state.selection.main.to), 'name');
  assert.ok(press(view, 'Tab'));
  assert.equal(view.state.sliceDoc(view.state.selection.main.from, view.state.selection.main.to), 'params');
  const mixed = open('main.py', '');
  await type(mixed, 'Print');
  assert.ok(press(mixed, 'Tab'));
  assert.equal(mixed.state.doc.toString(), 'print');
});

test('review locks dismiss an open menu, reject manual completion and preserve history on unlock', async () => {
  const view = open('work.py', '');
  await type(view, 'prin');
  const before = view.state.doc;
  assert.equal(completionStatus(view.state), 'active');
  lock(view, true);
  assert.equal(completionStatus(view.state), null);
  assert.equal(runScopeHandlers(view, { key: ' ', ctrlKey: true }, 'editor'), false);
  assert.equal(press(view, 'Tab'), false);
  assert.equal(press(view, 'Tab', true), false);
  view.dispatch({ changes: { from: 0, insert: 'bad' } });
  assert.equal(view.state.doc, before);
  lock(view, false);
  assert.equal(completionStatus(view.state), null);
  assert.ok(undo(view));
  assert.equal(view.state.doc.length, 0);
});
