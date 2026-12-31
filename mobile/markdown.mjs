import { Lexer } from 'marked';

// The desktop sends up to 8,000 code points and a truncation marker. Bound
// both lexer recursion and the number of elements a phone has to lay out.
const maxLength = 16384;
class PhoneLexer extends Lexer {
  depth = 0;
  remaining = 800;

  bounded(read) {
    if (++this.depth > 10) throw RangeError('Markdown nesting');
    const tokens = read();
    this.depth--;
    this.remaining -= Math.max(1, tokens.length);
    if (this.remaining < 0) throw RangeError('Markdown size');
    return tokens;
  }
  blockTokens(...args) { return this.bounded(() => super.blockTokens(...args)); }
  inlineTokens(...args) { return this.bounded(() => super.inlineTokens(...args)); }
  inline(...args) {
    // GFM pads sparse table rows to the header width before inline lexing.
    if (this.inlineQueue.length >= 400) throw RangeError('Markdown blocks');
    return super.inline(...args);
  }
}

// Project onto a small set of display nodes. Never pass markup, URLs as
// attributes, or any other lexer options through to either React renderer.
export function parseMarkdown(text) {
  const literal = [{ type: 'paragraph', children: [text] }];
  if (text.length > maxLength) return literal;
  let linkBudget = maxLength;

  function inline(tokens) {
    return tokens.flatMap(token => {
      const { type, text, href } = token;
      switch (type) {
        case 'text': case 'escape': return text;
        case 'br': return '\n';
        case 'strong': case 'em': case 'del': return { type, children: inline(token.tokens) };
        case 'codespan': return { type, children: [text] };
        case 'checkbox': return []; // Already represented by the list marker.
        case 'image': return text ? ['Image: ', ...inline(token.tokens)] : 'Image';
        case 'link': {
          const label = inline(token.tokens);
          // Copyable text only. Show the destination once, even for autolinks.
          if (token.autolink || href === text || !/^https?:\/\/[^\s/\\?#]+[^\s\\]*$/i.test(href)) {
            return label.length ? label : 'Link';
          }
          linkBudget -= href.length; // A reference definition can be reused many times.
          if (linkBudget < 0) throw RangeError('Markdown references');
          return label.length ? [...label, ` (${href})`] : href;
        }
        default: return token.raw; // HTML and unsupported syntax are literal text.
      }
    });
  }

  function blocks(tokens) {
    return tokens.flatMap(token => {
      const { type } = token;
      switch (type) {
        case 'space': case 'def': case 'checkbox': return [];
        case 'heading': return { type, depth: token.depth, children: inline(token.tokens) };
        case 'paragraph': case 'text': return { type: 'paragraph', children: token.tokens ? inline(token.tokens) : [token.text] };
        case 'blockquote': return { type, children: blocks(token.tokens) };
        case 'hr': return { type };
        case 'code': return { type, text: token.text };
        case 'list': return { type, start: token.ordered ? token.start : null,
          items: token.items.map(item => ({ checked: item.checked, children: blocks(item.tokens) })) };
        case 'table': return { type, rows: [token.header, ...token.rows].map(row =>
          row.map(cell => ({ align: cell.align, children: inline(cell.tokens) }))) };
        default: return { type: 'paragraph', children: [token.raw] };
      }
    });
  }

  try {
    const result = blocks(new PhoneLexer({ gfm: true, breaks: true }).lex(text));
    return result.length ? result : literal;
  } catch {
    return literal;
  }
}
