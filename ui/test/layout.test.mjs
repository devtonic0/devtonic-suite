import test from 'node:test';
import assert from 'node:assert/strict';
import { defaultLayout, restoreLayout, visiblePanels } from '../dock-layout.mjs';

const ids = ['chat', 'code', 'progress', 'review', 'notes', 'usage'];
test('Chat and Code sit side by side, reset retains open panels', () => {
  const layout = defaultLayout(['chat', 'notes', 'review', 'notes']);
  assert.deepEqual(visiblePanels(layout), ['chat', 'code']);
  assert.deepEqual(layout.dockbox.children[1].tabs.map(t => t.id), ['code', 'review', 'progress', 'notes']);
  layout.dockbox.children.pop();
  assert.equal(defaultLayout().dockbox.children.length, 2);
});

test('restore accepts split panes but discards untrusted content, duplicates and obsolete tabs', () => {
  const layout = defaultLayout(['usage']);
  const right = layout.dockbox.children[1];
  right.activeId = 'usage';
  right.tabs[1].content = '<script>';
  const saved = restoreLayout(JSON.stringify(layout), ids);
  assert.deepEqual(visiblePanels(saved), ['chat', 'usage']);
  assert.equal(saved.dockbox.children[1].tabs[1].content, undefined);
  for (const id of ['obsolete', 'chat', 'usage']) {
    right.tabs[0].id = id;
    assert.deepEqual(restoreLayout(JSON.stringify(layout), ids), defaultLayout());
  }
  assert.deepEqual(restoreLayout('invalid', ids), defaultLayout());
});

test('a maximized pane is the only visible panel', () => {
  assert.deepEqual(visiblePanels({ ...defaultLayout(), maxbox: { children: [{activeId:'code'}] } }), ['code']);
});
