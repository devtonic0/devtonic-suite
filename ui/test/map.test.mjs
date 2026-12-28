import test from 'node:test';
import assert from 'node:assert/strict';
import { mapLayout, mapView, PAGE_SIZE, PREVIEW_SIZE } from '../map-model.mjs';

const folder = { name: 'src', path: 'src', folder: true };
const files = Array.from({ length: 500 }, (_, i) => ({ name: `item${i}.js`, path: `src/item${i}.js`, folder: false }));
const root = [folder, { name: 'README.md', path: 'README.md', folder: false }];

test('projects one page and at most one bounded preview; only loaded names are searchable', () => {
  const view = mapView(root, { expanded: 'src' }, files);
  assert.equal(view.nodes.length, root.length + PREVIEW_SIZE);
  assert.deepEqual(view.nodes.filter(n => n.parent).map(n => n.path), files.slice(0, PREVIEW_SIZE).map(f => f.path));
  assert.deepEqual(mapView(root, {}, files).nodes.map(n => n.path), ['src', 'README.md']);
  assert.deepEqual(mapView(root, { expanded: 'src', query: ' SRC\\ITEM499 ' }, files).nodes.map(n => n.path), ['src/item499.js']);
  assert.equal(mapView(root, { query: 'item' }, files).total, 0);
  assert.equal(root[0].parent, undefined);
});

test('search ranks exact and prefix matches before paths; pages clamp after a refresh', () => {
  const entries = ['a/foo.txt', 'a/foo', 'foo/index', 'a/myfoo'].map(path => ({ path, name: path.split('/').pop() }));
  assert.deepEqual(mapView(entries, { query: 'Foo' }).nodes.map(n => n.path), ['a/foo', 'a/foo.txt', 'a/myfoo', 'foo/index']);
  assert.equal(mapView(files, { page: 1 }).nodes[0].path, files[PAGE_SIZE].path);
  assert.equal(mapView(files, {}).nodes.length, PAGE_SIZE);
  assert.equal(mapView(root, { page: 15 }).page, 0);
  assert.equal(mapView([], {}).page, 0);
});

test('clearing a search restores the expanded branch even when it is on a later page', () => {
  const entries = [...files.slice(0, PAGE_SIZE), folder];
  const view = mapView(entries, { expanded: folder.path, query: '', page: 0 }, files.slice(20));
  assert.equal(view.page, 1);
  assert.equal(view.nodes[1].parent, folder.path);
});

test('graph keeps each target distinct and connected at narrow and wide dock sizes at all zooms', () => {
  const { nodes } = mapView([...root, ...files.slice(20)], { expanded: 'src' }, files);
  for (const width of [188, 365, 560, 750, 1280]) for (const zoom of [80, 100, 150]) {
    const graph = mapLayout(nodes, width, zoom);
    assert.equal(graph.nodes.length, PAGE_SIZE + PREVIEW_SIZE);
    assert.ok(graph.nodes.every(n => n.link && !n.link.includes('NaN')));
    if (width === 188) assert.equal(graph.compact, true);
    if (width === 1280) assert.equal(graph.compact, false);
    const boxes = [graph.hub, ...graph.nodes];
    for (const [i, box] of boxes.entries()) {
      assert.ok(box.x >= 0 && box.x + box.w <= width && box.y >= 0 && box.y + box.h <= graph.height);
      for (const next of boxes.slice(i + 1)) {
        assert.ok(next.x >= box.x + box.w || box.x >= next.x + next.w || next.y >= box.y + box.h || box.y >= next.y + next.h);
      }
    }
  }
});
