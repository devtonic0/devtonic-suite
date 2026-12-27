import React, { memo } from 'react';
import DOMPurify from 'dompurify';
import { marked } from 'marked';

// Both project notes and chat responses can contain untrusted markup.
export default memo(function Markdown({ text, className }) {
  const html = DOMPurify.sanitize(marked.parse(text ?? '', { breaks: true }), {
    ALLOWED_TAGS: ['a', 'p', 'br', 'hr', 'em', 'strong', 'del', 's', 'b', 'i', 'code', 'pre',
      'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'ul', 'ol', 'li', 'blockquote', 'table', 'thead',
      'tbody', 'tr', 'th', 'td', 'details', 'summary', 'kbd', 'sup', 'sub'],
    ALLOWED_ATTR: ['title', 'start'],
    ALLOW_DATA_ATTR: false, ALLOW_ARIA_ATTR: false,
  });
  return <div className={className} dangerouslySetInnerHTML={{ __html: html }} />;
});
