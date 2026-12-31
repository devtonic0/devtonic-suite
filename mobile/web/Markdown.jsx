import { memo } from 'react';
import { parseMarkdown } from '../markdown.mjs';

const spans = { strong: 'strong', em: 'em', del: 'del', codespan: 'code' };
function inline(nodes) {
  return nodes.map((node, i) => {
    if (typeof node === 'string') return node;
    const Tag = spans[node.type];
    return <Tag key={i}>{inline(node.children)}</Tag>;
  });
}

function block(node, key) {
  switch (node.type) {
    case 'heading': {
      const Heading = 'h' + node.depth;
      return <Heading key={key}>{inline(node.children)}</Heading>;
    }
    case 'paragraph': return <p key={key}>{inline(node.children)}</p>;
    case 'blockquote': return <blockquote key={key}>{node.children.map(block)}</blockquote>;
    case 'hr': return <hr key={key}/>;
    case 'code': return <pre key={key} dir="ltr" tabIndex={0} aria-label="Code block"><code>{node.text}</code></pre>;
    case 'list': {
      const List = node.start === null ? 'ul' : 'ol';
      return <List key={key} start={node.start}>{node.items.map(({ checked, children }, i) =>
        <li key={i} className={checked === undefined ? undefined : 'task'}>
          {checked !== undefined && <span role="img" aria-label={checked ? 'Checked' : 'Unchecked'}
            className={checked ? 'success' : 'accent'}>{checked ? '☑' : '☐'}</span>}
          {children.map(block)}
        </li>)}</List>;
    }
    case 'table': {
      const [header, ...rows] = node.rows;
      return <div key={key} className="table-scroll" role="region" aria-label="Table" tabIndex={0}>
        <table><thead><tr>{header.map((cell, i) =>
          <th key={i} scope="col" className={cell.align}>{inline(cell.children)}</th>)}</tr></thead>
          <tbody>{rows.map((row, i) => <tr key={i}>{row.map((cell, j) =>
            <td key={j} className={cell.align}>{inline(cell.children)}</td>)}</tr>)}</tbody>
        </table>
      </div>;
    }
  }
}

export const Markdown = memo(function Markdown({ text }) {
  return <div className="markdown" dir="auto">{parseMarkdown(text).map(block)}</div>;
});
