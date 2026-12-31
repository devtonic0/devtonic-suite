import React from 'react';
import { flushSync } from 'react-dom';
import { createRoot } from 'react-dom/client';
import 'rc-dock/dist/rc-dock.css';
import './base.css';
import './workspace.css';
import './studio.css';
import App from './App.jsx';
import { connect } from './bridge.js';

// Never navigate the privileged webview, including via dragged URLs and files.
window.addEventListener('drop', e => e.preventDefault());
window.addEventListener('dragover', e => e.preventDefault());
window.addEventListener('click', e => { if (e.target.closest('a')) e.preventDefault(); });
// Only a visual cue: decisions and private inputs live outside this page.
window.showReviewBackdrop = active => document.documentElement.toggleAttribute('data-review', active);
window.startStudio = ({ token, state, newTab }) => {
  delete window.startStudio;
  const mount = document.getElementById('root');
  const root = createRoot(mount);
  const render = (next, changed) => {
    const commit = () => root.render(<App key={next.epoch} state={next} request={request}
      newTab={newTab && next.epoch === state.epoch} />);
    // The previous editor must be gone before the bridge re-enables input.
    if (changed) flushSync(commit);
    else commit();
  };
  const request = connect(token, state, render, mount);
  render(state);
};
