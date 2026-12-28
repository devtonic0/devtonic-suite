import React, { memo, useLayoutEffect, useRef } from 'react';
import DOMPurify from 'dompurify';
import { marked } from 'marked';
import { useStudio } from './bridge.js';

// Both project notes and chat responses can contain untrusted markup.
function content(text) {
  const fragment = DOMPurify.sanitize(marked.parse(text ?? '', { breaks: true }), {
    ALLOWED_TAGS: ['a', 'p', 'br', 'hr', 'em', 'strong', 'del', 's', 'b', 'i', 'code', 'pre',
      'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'ul', 'ol', 'li', 'blockquote', 'table', 'thead',
      'tbody', 'tr', 'th', 'td', 'details', 'summary', 'kbd', 'sup', 'sub'],
    ALLOWED_ATTR: ['title', 'start', 'href'],
    RETURN_DOM_FRAGMENT: true, ALLOW_DATA_ATTR: false, ALLOW_ARIA_ATTR: false,
  });
  // No native anchors enter the page. Only user activation can request a
  // second, native confirmation showing the actual external destination.
  for (const link of fragment.querySelectorAll('a')) {
    const raw = link.getAttribute('href') || '';
    link.removeAttribute('href');
    if (!/^(?:https?:\/\/|mailto:)/i.test(raw) || /[\s\\]|%(?:0[0ad]|5c)/i.test(raw)) continue;
    try {
      const url = new URL(raw);
      if (url.username || url.password || url.port === '0' || url.href.length > 2048) continue;
      if (url.protocol === 'mailto:' && !/^mailto:[a-zA-Z0-9._+-]+@[a-zA-Z0-9.-]+$/.test(url.href)) continue;
      link.dataset.external = link.title = url.href;
      link.setAttribute('role', 'link');
      link.tabIndex = 0;
    } catch { /* Invalid destinations remain plain text. */ }
  }
  return fragment;
}

export default memo(function Markdown({ text, className }) {
  const { act } = useStudio();
  const container = useRef(null);
  useLayoutEffect(() => { container.current.replaceChildren(content(text)); }, [text]);
  function activate(event) {
    const url = event.target.closest('a[data-external]')?.dataset.external;
    if (!url || (event.type === 'keydown' && (event.key !== 'Enter' || event.repeat))) return;
    event.preventDefault();
    act('ui.link', { url });
  }
  return <div ref={container} className={className} onClick={activate} onKeyDown={activate} />;
});
