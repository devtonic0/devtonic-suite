// Run only from the external installer probe, never in the packaged document.
(async () => {
  const q = selector => document.querySelector(selector);
  const wait = async (label, condition) => {
    document.title = `probe: ${label}`;
    const deadline = Date.now() + 30000;
    while (!condition()) {
      if (Date.now() >= deadline) throw Error(label);
      await new Promise(resolve => setTimeout(resolve, 40));
    }
  };
  const panel = id => q(`[data-panel="${id}"]`).click();
  const input = (node, value) => {
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(node), 'value').set.call(node, value);
    node.dispatchEvent(new Event('input', { bubbles: true }));
  };
  try {
    await wait('workspace', () => q('.chat-input') && q('.ft-item[data-path="hello.py"]'));
    if (q('.conversation').getBoundingClientRect().right > q('.studio-code').getBoundingClientRect().left + 1)
      throw Error('overlapping panels');
    const compact = !!q('.rail.compact');
    q('.identity button').click();
    await wait('toggle sidebar', () => !!q('.rail.compact') !== compact);
    q('.identity button').click();
    await wait('restore sidebar', () => !!q('.rail.compact') === compact);
    q('[title="Switch to light theme"]').click();
    await wait('light', () => document.documentElement.dataset.theme === 'light');
    q('[title="Switch to dark theme"]').click();
    await wait('dark', () => document.documentElement.dataset.theme === 'dark');
    q('.ft-item[data-path="hello.py"]').click();
    await wait('CodeMirror', () => q('.cm-editor')?.textContent.includes('greeting'));
    q('[title="Maximize pane"]').click();
    await wait('maximize', () => q('.dock-mbox-show [title="Restore pane"]'));
    q('.dock-mbox-show [title="Restore pane"]').click();
    // rc-dock keeps the outgoing pane in its hidden animation layer.
    await wait('restore', () => !q('.dock-mbox-show') && q('.conversation')?.offsetWidth);
    panel('usage');
    await wait('usage', () => q('.dt-usage .du-find'));
    panel('notes');
    await wait('notes', () => q('.studio-notes textarea'));
    input(q('.studio-notes textarea'), '**Local note**<img src="x" onerror="window.unsafe=true">');
    q('.studio-notes .tb-btn').click();
    await wait('sanitized preview', () => q('.note-preview strong')?.textContent === 'Local note');
    if (q('.note-preview img') || window.unsafe) throw Error('unsafe Markdown');
    q('.studio-notes .tb-btn').click();
    await wait('edit note', () => q('.studio-notes textarea'));
    input(q('.studio-notes textarea'), '');
    panel('code');
    await wait('preserved buffer', () => q('.cm-editor')?.offsetWidth && q('.cm-editor').textContent.includes('greeting'));
    panel('progress');
    await wait('progress', () => q('.todo-add input'));
    input(q('.todo-add input'), 'Check the installed build');
    await wait('pending title', () => !q('.todo-add button').disabled);
    q('.todo-add button').click();
    await wait('add task', () => q('.todo-text') && !q('.prog-head .tb-btn').disabled);
    q('.prog-head .tb-btn').click();
    await wait('saved progress', () => q('.prog-head [role="status"]')?.textContent === 'Saved');
    panel('code');
    q('.composer [aria-label="Use profile model"]').click();
    await wait('public route', () => q('.chat-model')?.textContent.includes('suite-loopback'));
    input(q('.chat-input'), 'Inspect this file');
    panel('review');
    const reviewButton = label => Array.from(document.querySelectorAll('.suite-review button'))
      .find(button => button.textContent.trim() === label && !button.disabled);
    await wait('select file', () => reviewButton('Add open file'));
    reviewButton('Add open file').click();
    await wait('review selection', () => reviewButton('Preview prompt'));
    reviewButton('Preview prompt').click();
    await wait('review consent', () => q('.sr-message')?.textContent.includes('greeting') && q('.sr-primary')?.disabled);
    if (!q('.composer .send-btn').disabled) throw Error('chat unlocked during file preview');
    reviewButton('Cancel').click();
    await wait('cancel without sending', () => !q('.sr-message') && !q('.composer .send-btn').disabled);
    panel('code');
    input(q('.chat-input'), 'Remember a color.');
    await wait('composer', () => !q('.composer .send-btn').disabled);
    q('.composer .send-btn').click();
    await wait('Agent reply', () => q('.chat-scroll')?.textContent.includes('Cobalt.'));
    input(q('.chat-input'), 'An unsent draft');
    q('[aria-label="New chat"]').click();
    await wait('new chat', () => q('.session-select')?.options.length === 2 && !q('.chat-input').value
      && !q('.chat-scroll').textContent.includes('Cobalt.'));
    const select = q('.session-select');
    select.selectedIndex = 0;
    select.dispatchEvent(new Event('change', { bubbles: true }));
    await wait('restore chat', () => q('.chat-scroll').textContent.includes('Cobalt.') && q('.chat-input').value === 'An unsent draft');
    input(q('.chat-input'), '');
    document.title = 'probe: passed';
  } catch (error) {
    document.title = `probe: failed ${error.message}`;
  }
})(); void 0;
