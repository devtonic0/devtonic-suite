import React, { memo } from 'react';
import { ScrollView, StyleSheet, Text, View } from 'react-native';
import { parseMarkdown } from './markdown.mjs';
import { common as c, mono, useColors } from './ui';

export const Markdown = memo(function Markdown({ text, large }) {
  const p = useColors();
  const body = [c.body, { color: p.fg }, large && { fontSize: 19, lineHeight: 28 }];
  const spans = { strong: s.bold, em: s.italic, del: s.strike,
    codespan: { fontFamily: mono, backgroundColor: p.tint, color: p.ink } };
  const box = [s.box, { borderColor: p.edge, backgroundColor: p.bg }];

  function inline(nodes) {
    return nodes.map((node, i) => typeof node === 'string' ? node :
      <Text key={i} style={spans[node.type]}>{inline(node.children)}</Text>);
  }
  function block(node, key) {
    switch (node.type) {
      case 'heading': {
        const fontSize = (large ? 19 : 16) + (node.depth === 1 ? 7 : node.depth === 2 ? 4 : 2);
        return <Text key={key} selectable accessibilityRole="header"
          style={[body, s.bold, { fontSize, lineHeight: fontSize + 7 }]}>{inline(node.children)}</Text>;
      }
      case 'paragraph': return <Text key={key} selectable style={body}>{inline(node.children)}</Text>;
      case 'blockquote': return <View key={key} style={[s.stack, s.quote, { borderColor: p.accent }]}>
        {node.children.map(block)}
      </View>;
      case 'hr': return <View key={key} style={{ height: 1, backgroundColor: p.edge }}/>;
      case 'list': return <View key={key} role="list" style={s.list}>{node.items.map(({ checked, children }, i) => {
        const task = checked !== undefined;
        const marker = task ? (checked ? '☑' : '☐') : node.start === null ? '•' : `${node.start + i}.`;
        return <View key={i} role="listitem" style={s.item}>
          <Text style={[body, { color: checked ? p.green : p.accent }]}
            accessibilityLabel={task ? (checked ? 'Checked' : 'Unchecked') : undefined}>{marker}</Text>
          <View style={[s.list, s.content]}>{children.map(block)}</View>
        </View>;
      })}</View>;
      case 'code': return <ScrollView key={key} horizontal accessibilityLabel="Code block" style={box}>
        <Text selectable style={[body, s.code, { fontSize: large ? 17 : 14 }]}>{node.text}</Text>
      </ScrollView>;
      case 'table': return <ScrollView key={key} horizontal accessibilityLabel="Table" style={box}>
        <View role="table">{node.rows.map((row, i) => <View key={i} role="row" style={[s.row, !i && { backgroundColor: p.tint }]}>
          {row.map((cell, col) => <Text key={col} selectable accessibilityRole={i ? undefined : 'header'}
            style={[body, s.cell, !i && s.bold, { width: large ? 156 : 128, textAlign: cell.align || 'auto', borderColor: p.line }]}>
            {inline(cell.children)}
          </Text>)}
        </View>)}</View>
      </ScrollView>;
    }
  }
  return <View style={s.stack}>{parseMarkdown(text).map(block)}</View>;
});

const s = StyleSheet.create({
  stack: { gap: 10 },
  bold: { fontWeight: '700' },
  italic: { fontStyle: 'italic' },
  strike: { textDecorationLine: 'line-through' },
  quote: { borderStartWidth: 3, paddingStart: 10 },
  list: { gap: 5 },
  item: { flexDirection: 'row', gap: 7 },
  content: { flexShrink: 1, minWidth: 0 },
  box: { maxWidth: '100%', flexGrow: 0, borderRadius: 9, borderWidth: 1 },
  code: { fontFamily: mono, padding: 10, writingDirection: 'ltr' },
  row: { flexDirection: 'row' },
  cell: { padding: 8, borderEndWidth: 1, borderBottomWidth: 1 },
});
