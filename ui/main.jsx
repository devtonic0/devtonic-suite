import React from 'react';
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
window.startStudio = ({ token, state }) => {
  delete window.startStudio;
  const root = createRoot(document.getElementById('root'));
  const render = next => root.render(<App key={next.epoch} state={next} request={request} />);
  const request = connect(token, state, render);
  render(state);
};
