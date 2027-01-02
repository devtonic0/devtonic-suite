import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { compileFunction } from 'node:vm';
import { fileURLToPath } from 'node:url';
import { buildSync } from 'esbuild';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { accessLabel, linkLabel, initialAccess, changeAccess, canUnlink } from '../access-state.mjs';

const directory = fileURLToPath(new URL('../', import.meta.url));
const bundle = buildSync({ stdin: { resolveDir: directory, contents: `
  export { StudioContext } from './bridge.js';
  export { AccessSettings } from './AccessSettings.jsx';` },
  bundle: true, platform: 'node', packages: 'external', loader: { '.css': 'empty' }, write: false });
const mod = {};
compileFunction(bundle.outputFiles[0].text, ['module', 'require'])(mod, createRequire(import.meta.url));
const { AccessSettings, StudioContext } = mod.exports;

function settings({ project = 'demo', chat = {}, review = {}, writing = {}, access = {}, config = {}, saving = false, slot = 1 } = {}) {
  const state = { project, chat: { pending: [], ...chat }, review, config, workspace: { slot } };
  const value = { state, writing, access: { ...initialAccess, ...access } };
  return renderToStaticMarkup(createElement(StudioContext.Provider, { value }, createElement(AccessSettings, { saving })));
}

function cards(options) {
  const html = settings(options);
  const card = label => html.split(`aria-label="${label}"`)[1].split('</section>')[0];
  return { phone: card('Link a phone'), full: card('Danger zone') };
}

test('Agent permissions shows the effective window override and the policy after revocation', () => {
  const config = { 'suite.review_tools': true };
  const agent = options => settings(options).split('aria-label="Agent permissions"')[1].split('</section>')[0];
  assert.match(agent({ config }), /Ask first is on/);
  const active = agent({ config, access: { full: true } });
  assert.match(active, /Full access is on.*Ask first resumes/);
  assert.doesNotMatch(active, /Ask first is on|Review ordinary file/);
  assert.match(agent({ access: { full: true } }), /Full access is on.*Project access resumes/);
  assert.match(agent({}), /Project access lets the model/);
});

test('Full access spells out shell authority and the separate OS prompt', () => {
  const { full } = cards();
  assert.match(full, /shell commands.*without asking/);
  assert.match(full, /[Pp]hone.*[Mm]ake/);
  assert.match(full, /outside the project/);
  assert.match(full, /sudo.*password/);
  assert.match(full, /worker chains/i);
  assert.match(full, /full gates/i);
  assert.match(full, /Git.*push.*merge/i);
  assert.doesNotMatch(full, /native Git setup still require approval/);
});

test('both settings explain their own lock and offer the right way back, even far down Settings', () => {
  for (const [changes, reason, action] of [
    [{ project: '' }, /Open a project/, /Open folder/],
    [{ chat: { busy: true } }, /current turn/, /Open chat/],
    [{ chat: { pending: ['private draft'], paused: true } }, /queued prompt/, /Open chat/],
    [{ review: { locked: true } }, /file review/, /Open review/],
    [{ writing: { code: true } }, /save/, null],
    [{ saving: true }, /save/, null],
  ]) {
    for (const card of Object.values(cards(changes))) {
      assert.match(card, reason);
      assert.match(card, /<button[^>]*disabled=""/);
      assert.match(card, /aria-describedby=/);
      if (action) assert.match(card, action);
      assert.doesNotMatch(card, /private draft/);
    }
  }
});

test('ready controls are clickable, and removing access or unlinking never waits for an idle chat', () => {
  const idle = cards();
  assert.match(idle.full, /role="switch"[^>]*aria-checked="false"/);
  assert.match(idle.phone, /Link a phone/);
  for (const card of Object.values(idle)) assert.doesNotMatch(card, /disabled=""/);
  const revoke = cards({ chat: { busy: true }, access: { full: true, phone: 'linked' } });
  assert.match(revoke.full, /aria-checked="true"/);
  assert.match(revoke.phone, /Unlink phone/);
  assert.match(revoke.phone, /Tasks.*pause, resume or stop.*chains/);
  assert.match(revoke.phone, /cannot approve tools/);
  for (const card of Object.values(revoke)) assert.doesNotMatch(card, /disabled=""|current turn/);
  const unavailable = cards({ access: { count: null } });
  assert.match(unavailable.full, /Check again/);
  assert.doesNotMatch(unavailable.phone, /disabled=""|Permissions unavailable/);
});

test('saved links remain revocable offline and temporary workspaces explain how to pair', () => {
  for (const phone of ['linked', 'reconnecting', 'unavailable']) {
    const html = cards({ access: { phone }, chat: { busy: true } }).phone;
    assert.match(html, /Unlink phone/);
    assert.doesNotMatch(html, /disabled=""/);
  }
  assert.match(cards({ access: { phone: 'linked' } }).phone, /reconnect/i);
  assert.match(cards({ slot: 0 }).phone, /remember/i);
  assert.match(cards({ slot: 0 }).phone, /disabled=""/);
});

test('pairing describes separate desktop-only grants and displays only the active scopes', () => {
  assert.match(cards().phone, /Allow project work.*Share open workspaces/);
  for (const work of [false, true]) for (const windows of [false, true]) {
    const access = changeAccess({ full: false, count: 0, phone: 'linked', work, windows });
    const view = cards({ access }).phone;
    assert.ok(view.includes(work ? 'Project work enabled' : 'Chat only'));
    assert.ok(view.includes(windows ? 'All open workspaces' : 'This window only'));
    assert.doesNotMatch(view, /<input|role="switch"/);
  }
});

test('only eligible links offer a native worker title review and immediate revocation', () => {
  const scope = { phone: 'linked', work: false, windows: true, full: false, count: 0 };
  for (const workerTitles of [undefined, null, 'yes', 1]) {
    const access = changeAccess({ ...scope, workerTitles });
    assert.equal(access.workerTitles, undefined);
    assert.doesNotMatch(cards({ access }).phone, /Share worker titles|Hide worker titles/);
  }
  const access = changeAccess({ ...scope, workerTitles: false });
  assert.equal(access.workerTitles, false);
  assert.match(cards({ access }).phone, /Share worker titles/);
  assert.match(cards({ access }).phone, /first line.*current checklist item/i);
  assert.match(cards({ access }).phone, /shared windows/i);
  const active = changeAccess({ ...scope, phone: 'reconnecting', count: null, workerTitles: true });
  const html = cards({ access: active, chat: { busy: true } }).phone;
  assert.match(html, /Hide worker titles/);
  assert.doesNotMatch(html, /disabled=""|<input|role="switch"/);
  assert.doesNotMatch(cards({ access: { ...active, phone: 'closed' } }).phone, /Hide worker titles/);
});

test('relay setup is available before pairing, never asks for credentials and disappears when linked', () => {
  for (const phone of [cards().phone, cards({ project: '' }).phone]) {
    assert.match(phone, /Create your own relay/);
    assert.match(phone, /Copy relay address/);
    assert.match(phone, /Chrome.*Android/);
    for (const provider of ['Railway', 'Render', 'Koyeb']) assert.match(phone, new RegExp(provider));
    assert.match(phone, /Generate Domain/);
    assert.match(phone, /public HTTPS/);
    assert.doesNotMatch(phone, /<a\b|href=|<input|<form|<iframe/);
  }
  assert.doesNotMatch(cards({ access: { phone: 'linked' } }).phone, /Create your own relay|Railway|Render|Koyeb/);
});

test('native refusal stays next to its control, not on the unrelated card', () => {
  const { full, phone } = cards({ access: { failure: { name: 'phone.pair', message: 'Check the relay address.' } } });
  assert.match(phone, /role="alert"[^>]*>Check the relay address/);
  assert.doesNotMatch(full, /Check the relay address/);
});

test('full access never masks chat only, and permission scopes are visible', () => {
  assert.equal(accessLabel(false, { full: true }), 'Chat only');
  assert.equal(accessLabel(true, initialAccess), 'Project access');
  assert.equal(accessLabel(true, initialAccess, true), 'Ask first');
  assert.equal(accessLabel(true, { full: true }), 'Full access');
  assert.equal(accessLabel(true, { count: 1 }), 'Saved rules');
  assert.match(linkLabel('linked'), /linked/i);
  assert.match(linkLabel('reconnecting'), /reconnecting/i);
  assert.match(linkLabel('expired'), /expired/i);
  assert.equal(linkLabel('secret'), linkLabel('closed'));
});

test('fail closed on invalid desktop status; never merge untrusted fields', () => {
  assert.deepEqual(changeAccess({ full: 'false', count: -4, phone: 'unknown', qr: 'no' }), initialAccess);
  assert.deepEqual(changeAccess({ full: false, count: 3, phone: 'linked', other: true }),
    { full: false, count: 3, phone: 'linked' });
});

test('unavailable permissions never mask a live phone or imply a usable grant', () => {
  for (const phone of ['linked', 'reconnecting', 'closed']) {
    for (const permissions of [{ full: false, count: null }, { full: true, count: -1 }, { count: 2 }]) {
      const state = changeAccess({ ...permissions, phone, qr: 'private' });
      assert.deepEqual(state, { full: false, count: null, phone });
      assert.equal(canUnlink(state.phone), phone !== 'closed');
      assert.equal(accessLabel(true, state), 'Permissions unavailable');
      assert.equal(accessLabel(false, state), 'Chat only');
    }
  }
});
