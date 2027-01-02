import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { compileFunction } from 'node:vm';
import { fileURLToPath } from 'node:url';
import { buildSync } from 'esbuild';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';

const require = createRequire(import.meta.url);
const react = require('react');
const bundle = buildSync({ stdin: { resolveDir: fileURLToPath(new URL('../', import.meta.url)), contents: `
  export { StudioContext } from './bridge.js';
  export { default as Git } from './Git.jsx';` },
  platform: 'node', bundle: true, write: false, packages: 'external', external: ['./GitRunView.jsx'], loader: { '.css': 'empty' } });
const staged = { group: 'staged', path: 'src/demo.ts', status: 'M' };
const unstaged = { ...staged, group: 'unstaged' };
const untracked = { group: 'untracked', path: 'new file', status: '?' };
const repo = { state: 'ready', snapshot: 'a', draftScope: '1'.repeat(32), branch: 'feature', head: 'a'.repeat(40), detached: false,
  branches: ['feature', 'main'], base: 'main', files: [staged, unstaged, untracked], stagedSafe: true,
  remote: 'https://github.com/example/project', github: 'example/project', upstream: 'origin/feature',
  ahead: 0, behind: 0, log: [{ oid: 'a'.repeat(40), subject: 'Initial work' }] };
const pull = { number: 31, title: 'Test changes', head: 'other', base: 'main', oid: 'f'.repeat(40),
  draft: false, mergeable: 'MERGEABLE', url: 'https://github.com/example/project/pull/31' };
const hub = { available: true, login: 'one', accounts: ['one', 'two'], pulls: [pull], message: '' };

// Mount real React components, effects and keyed controls as in chat-parity.test.
// Only the native bridge, run viewer and host elements are fixtures.
async function mount(t, status = repo) {
  globalThis.window = Object.assign(new EventTarget(), { HTMLIFrameElement: class {} });
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const root = createRoot(Object.assign(new EventTarget(), { nodeType: 1, tagName: 'DIV', ownerDocument: new EventTarget() }));
  t.after(() => {
    act(() => root.unmount());
    delete globalThis.window;
    delete globalThis.IS_REACT_ACT_ENVIRONMENT;
  });
  const nodes = new Set();
  function Control(props) {
    const [node] = react.useState(() => ({}));
    react.useLayoutEffect(() => { nodes.add(node); return () => nodes.delete(node); }, []);
    node.props = props;
    return react.Children.toArray(props.children).filter(react.isValidElement);
  }
  const client = { ...react, createElement: (type, ...args) =>
    createElement(typeof type === 'string' ? Control : type, ...args) };
  const mod = {};
  compileFunction(bundle.outputFiles[0].text, ['module', 'require'])(mod, id => {
    if (id === 'react') return client;
    if (id === 'lucide-react') return new Proxy({}, { get: () => () => null });
    if (id === './GitRunView.jsx') return { GitRunView: ({ review, close }) =>
      createElement(Control, { 'aria-label': review.title, onClick: close }) };
    return require(id);
  });
  const { StudioContext, Git } = mod.exports;
  const state = { project: 'demo', epoch: 1, chat: { id: 1, version: 1, busy: false, pending: [], provider: 'local', model: 'test' },
    review: { locked: false }, workers: { runs: [] } };
  const events = [], calls = [], links = [], dirty = {}, writing = {};
  const app = { status, state, events, calls, links, dirty, writing, reply: { github: hub } };
  const call = async (name, args) => {
    calls.push([name, args]);
    events.push(name === 'git.action' ? args.action : name);
    if (name === 'git.status') return app.status;
    if (name === 'git.diff') return app.diff || { diff: '--- a\n+++ b\n@@ files @@\n-old\n+new\n' };
    assert.equal(name, 'git.action');
    return app.reply[args.action] ?? { message: 'Done' };
  };
  app.show = () => act(async () => {
    const value = { state, call, dirty, writing, access: app.access, visible: app.visible || ['git'], gitReview: app.review,
      openGitReview: review => { app.review = review; }, act: (...args) => links.push(args),
      markDirty: (id, flag) => { dirty[id] = flag; },
      markWriting: (id, flag) => { writing[id] = flag; events.push([id, flag]); } };
    root.render(createElement(StudioContext.Provider, { value }, createElement(Git)));
  });
  app.find = (name, match = () => true) => [...nodes].find(({ props }) =>
    [props['aria-label'], props['data-action'], props['data-view'], props.className].includes(name) && match(props));
  app.get = (name, match) => {
    const node = app.find(name, match);
    assert.ok(node, `Missing ${name}`);
    return node.props;
  };
  app.text = () => [...nodes].flatMap(({ props }) => react.Children.toArray(props.children))
    .filter(x => typeof x === 'string' || typeof x === 'number').join(' ');
  app.press = (name, match) => {
    const props = app.get(name, match);
    assert.ok(!props.disabled, `${name} disabled`);
    props.onClick();
  };
  app.click = (name, match) => act(async () => { app.press(name, match); });
  app.change = (name, value) => act(async () => {
    const props = app.get(name);
    assert.ok(!props.readOnly && !props.disabled, `${name} locked`);
    props.onChange({ target: { value, checked: value } });
  });
  app.recovered = (field, value) => {
    const props = app.get(`Recovered ${field}`, props => props.value === value);
    assert.ok(props.readOnly && !props.disabled && !props.onChange, `${field} must be copyable, not editable`);
    assert.equal(dirty.git, true);
  };
  app.actions = () => calls.filter(([name]) => name === 'git.action').map(([, args]) => args);
  await app.show();
  return app;
}

test('Git shows when actions take effect immediately but never sends a grant to the host', async t => {
  const ui = await mount(t, { state: 'no-repo' });
  ui.access = { full: true };
  ui.state.chat.projectTools = false;
  await ui.show();
  assert.doesNotMatch(ui.text(), /Full access/);
  ui.state.chat.projectTools = true;
  await ui.show();
  assert.match(ui.text(), /Full access/);
  assert.match(ui.get('git-access').title, /push.*merge.*without asking/i);
  await ui.click('init');
  assert.deepEqual(ui.actions(), [{ action: 'init', snapshot: '' }]);
  ui.access = { full: false };
  await ui.show();
  assert.doesNotMatch(ui.text(), /Full access/);
});

test('a plain folder offers native init only on request, dispatching before the writing guard', async t => {
  const ui = await mount(t, { state: 'no-repo' });
  assert.match(ui.text(), /Not a Git repository/);
  assert.deepEqual(ui.events, ['git.status']);
  ui.status = repo;
  await ui.click('init');
  assert.deepEqual(ui.actions(), [{ action: 'init', snapshot: '' }]);
  assert.deepEqual(ui.events, ['git.status', 'init', ['git', true], ['git', false], 'git.status']);
  assert.equal(ui.get('git-branch').title, repo.branch);
  assert.match(ui.text(), /Done/);
});

test('diff and stage distinguish two sides of one path; snapshot refresh retires held rows and late previews', async t => {
  const ui = await mount(t);
  assert.deepEqual(ui.events, ['git.status']);
  await ui.click('Staged: src/demo.ts');
  assert.deepEqual(ui.calls.at(-1), ['git.diff', { snapshot: 'a', group: 'staged', path: staged.path }]);
  assert.match(ui.text(), /\+new/);
  const preview = Promise.withResolvers();
  ui.diff = preview.promise;
  await ui.click('Unstaged: src/demo.ts');
  const old = ui.get('Stage src/demo.ts');
  ui.status = { ...repo, snapshot: 'b' };
  const pending = Promise.withResolvers();
  ui.reply.stage = pending.promise;
  try {
    await act(async () => { old.onClick(); old.onClick(); });
    assert.equal(ui.writing.git, true);
    assert.ok(ui.get('Refresh Git').disabled);
    assert.deepEqual(ui.actions(), [{ action: 'stage', snapshot: 'a', group: 'unstaged', path: staged.path }]);
  } finally {
    await act(async () => { pending.resolve({ message: 'Staged' }); preview.resolve({ diff: 'stale\n' }); });
  }
  assert.equal(ui.writing.git, false);
  assert.doesNotMatch(ui.text(), /stale/);
  await act(async () => { old.onClick(); });
  assert.equal(ui.actions().length, 1);
  await ui.click('Unstage src/demo.ts');
  await ui.click('Stage new file');
  assert.deepEqual(ui.actions().slice(1), [
    { action: 'unstage', snapshot: 'b', group: 'staged', path: staged.path },
    { action: 'stage', snapshot: 'b', group: 'untracked', path: untracked.path },
  ]);
});

test('bulk index actions use the current snapshot without accepting file lists from the page', async t => {
  const ui = await mount(t);
  ui.status = { ...repo, snapshot: 'b', files: [staged, { ...untracked, group: 'staged', status: 'A' }] };
  await ui.click('stageAll');
  assert.ok(!ui.find('stageAll'));
  await ui.click('unstageAll');
  assert.deepEqual(ui.actions(), [{ action: 'stageAll', snapshot: 'a' }, { action: 'unstageAll', snapshot: 'b' }]);
});

test('commit is staged-only, retains declined and rejected text and protects the exact reviewed snapshot', async t => {
  const ui = await mount(t);
  assert.ok(ui.get('commit').disabled);
  await ui.change('Commit message', 'Fix\n\nWhy');
  assert.equal(ui.dirty.git, true);
  const held = ui.get('commit');
  ui.reply.commit = false;
  await ui.click('commit');
  assert.deepEqual(ui.actions(), [{ action: 'commit', snapshot: 'a', message: 'Fix\n\nWhy' }]);
  assert.match(ui.text(), /cancel/i);
  assert.equal(ui.get('Commit message').value, 'Fix\n\nWhy');
  ui.reply.commit = { message: 'Committed' };
  ui.status = { ...repo, snapshot: 'b' };
  await ui.click('Refresh Git');
  await act(async () => { held.onClick(); });
  assert.ok(ui.get('commit').disabled);
  assert.equal(ui.actions().length, 1);
  await ui.click('Keep commit message');
  const failure = Promise.withResolvers();
  ui.reply.commit = failure.promise;
  await ui.click('commit');
  await act(async () => { failure.reject(Error('Index changed')); });
  assert.match(ui.text(), /Index changed/);
  assert.equal(ui.get('Commit message').value, 'Fix\n\nWhy');
  assert.equal(ui.writing.git, false);
  ui.reply.commit = { message: 'Committed' };
  await ui.click('commit');
  assert.equal(ui.dirty.git, false);
  assert.equal(ui.get('Commit message').value, '');
  for (const patch of [{ stagedSafe: false }, { files: [untracked] }]) {
    ui.status = { ...repo, ...patch };
    await ui.click('Refresh Git');
    await ui.change('Commit message', 'Do not submit');
    assert.ok(ui.get('commit').disabled);
  }
});

test('external locks and run review retire captured controls without dropping a hidden draft', async t => {
  const ui = await mount(t);
  await ui.change('Commit message', 'Keep me');
  for (const [object, key, value] of [[ui.state.chat, 'busy', true], [ui.state.chat, 'pending', ['queued']],
    [ui.state.review, 'locked', true], [ui.state.workers, 'runs', [{ ended: 0 }]], [ui.dirty, 'code', true],
    [ui.writing, 'config', true], [ui, 'visible', ['code']], [ui, 'review', { id: 'run-1', title: 'Run diff' }]]) {
    const held = ui.get('commit').onClick, before = object[key];
    object[key] = value;
    await ui.show();
    assert.ok(ui.get('commit').disabled, key);
    assert.ok(ui.get('Stage new file').disabled, key);
    await act(async () => { held(); });
    if (key === 'review') {
      assert.equal(ui.get('panel-body studio-git').hidden, true);
      await ui.click('Run diff');
      assert.equal(ui.review, null);
    }
    object[key] = before;
    await ui.show();
    assert.equal(ui.get('Commit message').value, 'Keep me');
  }
  assert.deepEqual(ui.events, ['git.status']);
});

test('branches, remote actions and publish use only the selected target and current snapshot', async t => {
  const ui = await mount(t);
  for (const action of ['fetch', 'pull', 'push', 'sync']) await ui.click(action);
  assert.deepEqual(ui.actions(), ['fetch', 'pull', 'push', 'sync'].map(action => ({ action, snapshot: 'a' })));
  await ui.click('branches');
  assert.match(ui.text(), /Initial work/);
  assert.match(ui.text(), /origin\/feature/);
  assert.match(ui.text(), /keeps staged, unstaged and untracked changes/i);
  assert.match(ui.text(), /switching to an existing branch requires a clean checkout/i);
  await ui.change('New branch name', 'recovery/two');
  assert.ok(ui.dirty.git);
  ui.status = { ...repo, snapshot: 'b', branch: 'recovery/two', upstream: '', ahead: null, behind: null };
  await ui.click('createBranch');
  assert.deepEqual(ui.actions().at(-1), { action: 'createBranch', snapshot: 'a', branch: 'recovery/two' });
  assert.ok(!ui.dirty.git);
  await ui.click('changes');
  assert.ok(ui.get('Unstage src/demo.ts') && ui.get('Stage src/demo.ts') && ui.get('Stage new file'));
  assert.ok(ui.get('pull').disabled && ui.get('sync').disabled);
  assert.match(ui.text(), /Publish/);
  await ui.click('push');
  assert.deepEqual(ui.actions().at(-1), { action: 'push', snapshot: 'b' });
  await ui.click('branches');
  await ui.change('Switch to branch', 'main');
  await ui.click('switchBranch');
  assert.deepEqual(ui.actions().at(-1), { action: 'switchBranch', snapshot: 'b', branch: 'main' });
});

test('GitHub is opt-in, account changes use only public logins and cannot reuse a stale list', async t => {
  const ui = await mount(t);
  await ui.click('Refresh Git');
  assert.deepEqual(ui.events, ['git.status', 'git.status']);
  ui.reply.github = { ...hub, login: '', accounts: [], pulls: [] };
  await ui.click('github');
  await ui.click('login');
  ui.reply.github = hub;
  await ui.click('Refresh GitHub');
  const held = ui.get('Sign out one').onClick;
  await ui.click('Switch to two');
  await act(async () => { held(); });
  assert.ok(!ui.find('mergePr'));
  await ui.click('Refresh GitHub');
  await ui.click('Sign out one');
  assert.deepEqual(ui.actions(), ['github', 'login', 'github', 'switchAccount', 'github', 'logout'].map(action => ({
    action, snapshot: 'a', ...(action === 'switchAccount' ? { login: 'two' } : action === 'logout' ? { login: 'one' } : {}),
  })));
});

test('Draft with AI discloses immediate sharing only while Full access applies', async t => {
  const ui = await mount(t);
  ui.state.chat.projectTools = true;
  await ui.click('github');
  await ui.click('New PR');
  assert.match(ui.text(), /Preview what goes to/);
  const previewButton = ui.find('draftPr');
  ui.access = { full: true };
  await ui.show();
  assert.notEqual(ui.find('draftPr'), previewButton);
  assert.doesNotMatch(ui.text(), /Preview what goes to/);
  assert.match(ui.text(), /immediately sends branch names, commit subjects and file statistics/i);
  assert.match(ui.text(), /charges may apply/i);
  assert.ok(!ui.get('draftPr').disabled);
  ui.state.chat.projectTools = false;
  await ui.show();
  assert.ok(ui.get('draftPr').disabled);
  assert.doesNotMatch(ui.text(), /immediately sends/i);
  ui.state.chat.projectTools = true;
  ui.access = { full: false };
  await ui.show();
  assert.match(ui.text(), /Preview what goes to/);
  assert.deepEqual(ui.actions().map(({ action }) => action), ['github']);
});

test('AI drafts reject late chat replies and become copy-only on a different checkout', async t => {
  const ui = await mount(t);
  await ui.click('github');
  await ui.click('New PR');
  ui.state.chat.model = 'auto';
  await ui.show();
  assert.ok(ui.get('draftPr').disabled);
  ui.state.chat.model = 'test';
  await ui.show();
  const draft = Promise.withResolvers();
  ui.reply.draftPr = draft.promise;
  try {
    await ui.click('draftPr');
    assert.ok(ui.get('PR body').readOnly || ui.get('PR body').disabled);
    ui.state.chat.id++;
    await ui.show();
  } finally {
    await act(async () => { draft.resolve({ title: 'Wrong chat', body: 'Old draft', message: 'Done' }); });
  }
  assert.equal(ui.get('PR title').value, '');
  ui.reply.draftPr = { title: 'Generated', body: 'Editable', message: 'Ready for review' };
  await ui.click('draftPr');
  assert.deepEqual(ui.actions().at(-1), { action: 'draftPr', snapshot: 'a', base: 'main' });
  assert.equal(ui.get('PR title').value, 'Generated');
  assert.equal(ui.get('PR body').value, 'Editable');
  assert.equal(ui.dirty.git, true);
  await ui.change('PR title', 'Reviewed');
  await ui.change('PR body', 'Final\nnotes');
  await ui.change('Draft pull request', true);
  ui.reply.createPr = false;
  await ui.click('createPr');
  assert.deepEqual(ui.actions().at(-1), { action: 'createPr', snapshot: 'a', login: 'one', base: 'main',
    title: 'Reviewed', body: 'Final\nnotes', draft: true });
  assert.equal(ui.get('PR body').value, 'Final\nnotes');
  const held = ui.get('createPr').onClick;
  ui.state.chat.version++;
  await ui.show();
  const keep = ui.get('icon-action', p => p.children === 'Keep PR text').onClick;
  ui.status = { ...repo, snapshot: 'b', branch: 'other' };
  await ui.click('Refresh Git');
  await act(async () => { held(); });
  assert.equal(ui.actions().filter(x => x.action === 'createPr').length, 1);
  assert.ok(!ui.find('PR body'));
  ui.recovered('PR title', 'Reviewed');
  ui.recovered('PR body', 'Final\nnotes');
  ui.recovered('PR base', 'main');
  assert.match(ui.text(), /feature/);
  assert.match(ui.text(), /@one/);
  await ui.click('github');
  await ui.click('New PR');
  await act(async () => { keep(); held(); });
  assert.equal(ui.get('PR title').value, '');
  assert.equal(ui.get('PR body').value, '');
  assert.ok(ui.get('createPr').disabled);
  assert.ok(!ui.find('icon-action', p => p.children === 'Keep PR text'));
  assert.equal(ui.actions().filter(x => x.action === 'createPr').length, 1);
  await ui.change('PR title', 'For other');
  ui.reply.createPr = { message: 'Created' };
  await ui.click('createPr');
  assert.deepEqual(ui.actions().at(-1), { action: 'createPr', snapshot: 'b', login: 'one', base: 'main',
    title: 'For other', body: '', draft: false });
  ui.recovered('PR body', 'Final\nnotes');
  await ui.click('Discard recovered PR');
  assert.ok(!ui.find('Recovered PR body') && !ui.dirty.git);
});

test('branch and origin changes isolate each unsent draft across refreshes and fresh edits', async t => {
  const ui = await mount(t);
  await ui.click('branches');
  await ui.change('New branch name', 'topic/one');
  const create = ui.get('createBranch').onClick;
  await ui.click('changes');
  await ui.change('Commit message', '  First\n\nDetails\n');
  const commit = ui.get('commit').onClick;
  ui.status = { ...repo, snapshot: 'b', branch: 'other' };
  await ui.click('Refresh Git');
  await act(async () => { create(); commit(); });
  assert.deepEqual(ui.actions(), []);
  assert.equal(ui.get('Commit message').value, '');
  assert.ok(ui.get('commit').disabled && !ui.find('Keep commit message'));
  await ui.click('branches');
  assert.equal(ui.get('New branch name').value, '');
  assert.ok(ui.get('createBranch').disabled);
  await ui.click('changes');
  await ui.change('Commit message', 'Second');
  ui.status = { ...ui.status, snapshot: 'c', github: 'example/other', remote: 'github.com/example/other' };
  await ui.click('Refresh Git');
  await ui.click('Refresh Git');
  assert.equal(ui.get('Commit message').value, '');
  assert.ok(ui.get('commit').disabled && !ui.find('Keep commit message'));
  ui.recovered('commit message', '  First\n\nDetails\n');
  ui.recovered('commit message', 'Second');
  ui.recovered('branch name', 'topic/one');
  const reads = ui.calls.length;
  ui.state.chat.filesVersion = 1;
  await ui.show();
  assert.equal(ui.calls.length, reads, 'unresolved drafts still pause refresh');
  const discard = ui.get('Discard recovered commit message').onClick;
  await act(async () => { discard(); });
  await act(async () => { discard(); });
  ui.recovered('commit message', 'Second');
  await ui.click('Discard recovered commit message');
  ui.recovered('branch name', 'topic/one');
  await ui.click('Discard recovered branch name');
  assert.equal(ui.dirty.git, false);
  assert.equal(ui.calls.length, reads + 1, 'file refresh resumes after the last discard');
});

test('identical origin labels and branch names cannot transfer drafts after an unavailable refresh', async t => {
  const ui = await mount(t, { ...repo, github: '', remote: 'Local repository' });
  await ui.change('Commit message', 'Only for the original');
  await ui.click('branches');
  await ui.change('New branch name', 'topic/before');
  const held = ui.get('createBranch').onClick;
  const original = ui.status;
  ui.status = { state: 'unavailable' };
  await ui.click('Refresh Git');
  ui.recovered('branch name', 'topic/before');
  ui.status = { ...original, snapshot: 'b', draftScope: '2'.repeat(32) };
  await ui.click('Refresh Git');
  await act(async () => { held(); });
  await ui.click('branches');
  assert.equal(ui.get('New branch name').value, '');
  assert.ok(ui.get('createBranch').disabled);
  await ui.click('changes');
  assert.equal(ui.get('Commit message').value, '');
  assert.ok(!ui.find('Keep commit message'));
  ui.recovered('branch name', 'topic/before');
  ui.recovered('commit message', 'Only for the original');
  assert.deepEqual(ui.actions(), []);
});

test('a matching GitHub account and branch do not restore the PR of a replaced checkout', async t => {
  const ui = await mount(t);
  await ui.click('github');
  await ui.click('New PR');
  await ui.change('PR title', 'Old checkout');
  ui.status = { ...repo, snapshot: 'b', draftScope: 'b'.repeat(32) };
  await ui.click('Refresh Git');
  await ui.click('github');
  ui.recovered('PR title', 'Old checkout');
  assert.ok(!ui.find('createPr') && !ui.find('icon-action', p => p.children === 'Keep PR text'));
  await ui.click('New PR');
  assert.equal(ui.get('PR title').value, '');
  assert.ok(ui.get('createPr').disabled);
});

test('a changed non-GitHub origin or a removed repository cannot inherit a same-named branch draft', async t => {
  const local = { ...repo, github: '', remote: 'one.example' };
  const ui = await mount(t, local);
  await ui.change('Commit message', 'First origin');
  ui.status = { ...local, snapshot: 'b', remote: 'two.example' };
  await ui.click('Refresh Git');
  ui.recovered('commit message', 'First origin');
  assert.ok(!ui.find('Keep commit message'));
  await ui.click('branches');
  await ui.change('New branch name', 'for/old-repo');
  ui.status = { state: 'no-repo' };
  await ui.click('Refresh Git');
  ui.recovered('branch name', 'for/old-repo');
  ui.status = { ...local, snapshot: 'c', remote: 'two.example' };
  await ui.click('init');
  assert.deepEqual(ui.actions(), [{ action: 'init', snapshot: '' }]);
  await ui.click('branches');
  assert.ok(ui.get('createBranch').disabled);
  ui.recovered('branch name', 'for/old-repo');
});

test('failed status keeps drafts copyable and rechecks the original checkout and account on recovery', async t => {
  const ui = await mount(t);
  await ui.change('Commit message', 'Pending');
  await ui.click('branches');
  await ui.change('New branch name', 'topic/retry');
  await ui.click('github');
  await ui.click('New PR');
  await ui.change('PR title', 'Still here');
  const failure = Promise.withResolvers();
  ui.status = failure.promise;
  await ui.click('Refresh Git');
  await act(async () => { failure.reject(Error('Read failed')); });
  assert.match(ui.text(), /Could not read changes/);
  ui.recovered('commit message', 'Pending');
  ui.recovered('PR title', 'Still here');
  ui.status = { state: 'unavailable' };
  await ui.click('Refresh Git');
  ui.recovered('branch name', 'topic/retry');
  await ui.click('Discard recovered branch name');
  ui.status = { ...repo, snapshot: 'b' };
  await ui.click('Refresh Git');
  await ui.click('changes');
  assert.equal(ui.get('Commit message').value, 'Pending');
  assert.ok(ui.get('commit').disabled);
  await ui.click('Keep commit message');
  assert.ok(!ui.get('commit').disabled);
  await ui.click('branches');
  assert.equal(ui.get('New branch name').value, '');
  ui.recovered('PR title', 'Still here');
  assert.deepEqual(ui.actions().map(a => a.action), ['github']);
  await ui.click('github');
  assert.equal(ui.get('PR title').value, 'Still here');
  assert.ok(ui.get('createPr').disabled && !ui.find('Recovered PR title'));
  await ui.click('icon-action', p => p.children === 'Keep PR text');
  assert.ok(!ui.get('createPr').disabled);
  ui.status = { state: 'failed' };
  await ui.click('Refresh Git');
  ui.status = { ...repo, snapshot: 'c', github: 'example/replacement' };
  await ui.click('Refresh Git');
  ui.recovered('commit message', 'Pending');
  ui.recovered('PR title', 'Still here');
  assert.ok(!ui.find('Keep commit message'));
  await ui.click('github');
  assert.ok(!ui.find('createPr'));
});

test('failed or mismatched GitHub reads never drop a PR or transfer it to a replacement login', async t => {
  const ui = await mount(t);
  await ui.change('Commit message', 'Local');
  await ui.click('github');
  await ui.click('New PR');
  await ui.change('Base branch', 'release');
  await ui.change('PR title', 'Only for one');
  await ui.change('PR body', 'Draft body');
  const held = ui.get('createPr').onClick;
  assert.ok(ui.get('Switch to two').disabled);
  const failure = Promise.withResolvers();
  ui.reply.github = failure.promise;
  await ui.click('Refresh GitHub');
  await act(async () => { failure.reject(Error('Lookup failed')); });
  ui.recovered('PR title', 'Only for one');
  assert.ok(!ui.find('createPr'));
  ui.reply.github = { ...hub, login: 'two' };
  await ui.click('Refresh GitHub');
  ui.recovered('PR base', 'release');
  ui.recovered('PR body', 'Draft body');
  await ui.click('New PR');
  await act(async () => { held(); });
  assert.ok(ui.get('createPr').disabled);
  assert.equal(ui.get('PR body').value, '');
  assert.equal(ui.get('Base branch').value, 'main');
  assert.ok(!ui.actions().some(a => a.action === 'createPr'));
  await ui.change('Base branch', 'next');
  ui.status = { ...repo, snapshot: 'b', base: 'next' };
  await ui.click('Refresh Git');
  ui.reply.github = { ...hub, available: false, login: '', accounts: [], pulls: [] };
  await ui.click('Refresh GitHub');
  ui.recovered('PR base', 'next');
  ui.recovered('PR title', 'Only for one');
  await ui.click('changes');
  assert.equal(ui.get('Commit message').value, 'Local');
  ui.state.epoch++;
  await ui.show();
  assert.ok(!ui.find('Recovered PR base') && !ui.dirty.git);
  assert.equal(ui.get('Commit message').value, '');
});

test('a held refresh cannot let a late account reply reattach an old PR to a new branch', async t => {
  const ui = await mount(t);
  await ui.click('github');
  await ui.click('New PR');
  await ui.change('PR title', 'Only for feature');
  const refresh = ui.get('Refresh Git').onClick;
  const read = Promise.withResolvers();
  ui.reply.github = read.promise;
  try {
    await ui.click('Refresh GitHub');
    ui.status = { ...repo, branch: 'replacement', snapshot: 'b' };
    await act(async () => { refresh(); });
  } finally {
    await act(async () => { read.resolve(hub); });
  }
  await ui.click('Refresh Git');
  await ui.click('github');
  ui.recovered('PR title', 'Only for feature');
  assert.ok(!ui.find('createPr') && !ui.find('icon-action', p => p.children === 'Keep PR text'));
  assert.ok(ui.find('New PR'));
});

test('merge is pinned to a mergeable, non-draft head; only an exact GitHub PR URL goes to ui.link', async t => {
  const ui = await mount(t);
  await ui.click('github');
  await ui.click('Open PR #31');
  assert.deepEqual(ui.links, [['ui.link', { url: pull.url }]]);
  const held = ui.get('mergePr').onClick;
  for (const delta of [{ draft: true }, { mergeable: 'CONFLICTING' }, { mergeable: 'UNKNOWN' }, { oid: '' }]) {
    ui.reply.github = { ...hub, pulls: [{ ...pull, url: 'https://github.com/other/project/pull/31', ...delta }] };
    await ui.click('Refresh GitHub');
    assert.ok(ui.get('mergePr').disabled);
    assert.ok(!ui.find('Open PR #31'));
  }
  ui.reply.github = { ...hub, pulls: [{ ...pull, oid: 'e'.repeat(40), base: 'next' }] };
  await ui.click('Refresh GitHub');
  await act(async () => { held(); });
  await ui.click('mergePr');
  assert.deepEqual(ui.actions().filter(x => x.action === 'mergePr'), [
    { action: 'mergePr', snapshot: 'a', number: 31, oid: 'e'.repeat(40), base: 'next', login: 'one' },
  ]);
});

test('an epoch switch during a held GitHub read cannot populate or write into the next repository', async t => {
  const ui = await mount(t);
  await ui.change('Commit message', 'Old text');
  const held = ui.get('commit').onClick;
  const read = Promise.withResolvers();
  ui.reply.github = read.promise;
  try {
    await ui.click('github');
    ui.state.epoch++;
    ui.state.project = 'another';
    await ui.show();
  } finally {
    await act(async () => { read.resolve(hub); });
  }
  await act(async () => { held(); });
  assert.equal(ui.get('Commit message').value, '');
  assert.equal(ui.actions().length, 1);
  assert.ok(!ui.find('mergePr') && !ui.dirty.git && !ui.writing.git);
});
