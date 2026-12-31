import assert from 'node:assert/strict';
import test from 'node:test';
import { parseMarkdown } from '../markdown.mjs';

const paragraph = text => [{ type: 'paragraph', children: [text] }];

test('Markdown keeps nested formatting, hard breaks, Unicode and the contents of unfinished fences', () => {
  const code = '  x  = "&lt;";\n\t**still code**';
  const [heading, list, fence] = parseMarkdown('# 東京\n\n- [x] **ready *now***\n  - line  \n    two\n\n```ts\n' + code);
  assert.deepEqual(heading, { type: 'heading', depth: 1, children: ['東京'] });
  assert.equal(list.items[0].checked, true);
  const [item, nested] = list.items[0].children;
  assert.deepEqual(item.children, [{ type: 'strong', children: ['ready ', { type: 'em', children: ['now'] }] }]);
  assert.equal(nested.items[0].children[0].children.join(''), 'line\ntwo');
  assert.equal(fence.type, 'code');
  assert.equal(fence.text, code);
});

test('references become inert text, without hidden image URLs, unsafe schemes or duplicate autolinks', () => {
  const url = 'https://example.org/x?a=1&b=2';
  const [block] = parseMarkdown(`[Map][1] ${url} [no](file:///tmp/a) [still no](javascript:alert(1)) ![ridge](https://image.invalid/a)\n\n[1]: ${url}`);
  assert.equal(block.children.join(''), `Map (${url}) ${url} no still no Image: ridge`);
  assert.deepEqual(parseMarkdown('<iframe src="https://example.org">text</iframe>'), paragraph('<iframe src="https://example.org">text</iframe>'));
});

test('oversized, deeply nested, dense or empty parses fall back to the entire original reply', () => {
  for (const text of ['## ' + 'a'.repeat(20000) + ' end', '> '.repeat(60) + 'last', '- hello\n'.repeat(700),
    '`word` '.repeat(500), '[see][1] '.repeat(40) + '\n\n[1]: https://example.org/' + 'x'.repeat(500),
    '|A|B|C|D|\n|-|-|-|-|\n' + '|one|\n'.repeat(200), '[only]: https://example.org']) {
    assert.deepEqual(parseMarkdown(text), paragraph(text));
  }
  assert.equal(parseMarkdown('**normal again**')[0].children[0].type, 'strong');
});
