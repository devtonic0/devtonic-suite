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
  const panel = id => {
    const button = q(`.rail [data-panel="${id}"]`);
    if (!button?.offsetWidth) throw Error(`hidden panel: ${id}`);
    button.click();
  };
  const input = (node, value) => {
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(node), 'value').set.call(node, value);
    node.dispatchEvent(new Event('input', { bubbles: true }));
  };
  try {
    const tour = selector => q(`.setup-tour[open] ${selector}`);
    const action = name => tour(`[data-action="${name}"]`);
    await wait('first launch', () => action('key') && !action('key').disabled);
    if (!q('[data-panel="chat"][aria-label="Chat"]') || action('codex').disabled) throw Error('missing chat setup');
    action('key').click();
    await wait('provider list', () => tour('[aria-label="Show providers"]'));
    tour('[aria-label="Show providers"]').click();
    await wait('API providers', () => tour('[data-value="openai-api"]') && tour('[data-value="anthropic"]'));
    input(tour('[aria-label="Provider"]'), 'anthropic');
    await wait('filtered providers', () => !tour('[data-value="openai-api"]') && tour('[data-value="anthropic"]'));
    tour('[data-value="anthropic"]').click();
    await wait('native key entry only', () => action('add-key') && !action('add-key').disabled);
    if (tour('input[type="password"]')) throw Error('key input in webview');
    action('back').click();
    await wait('choose local', () => action('local'));
    action('local').click();
    await wait('local recommendations', () => tour('[data-model="qwen3-coder:30b"]') && tour('[data-model="qwen3.5:0.8b"]'));
    input(tour('[aria-label="Search local models"]'), 'coder');
    await wait('filter local models', () => tour('[data-model="qwen3-coder:30b"]') && !tour('[data-model="qwen3.5:0.8b"]'));
    action('manual').click();
    await wait('local endpoint', () => tour('[aria-label="Local endpoint"]'));
    input(tour('[aria-label="Local endpoint"]'), 'LOCAL_TEST_ENDPOINT');
    await wait('local route', () => !action('next').disabled && tour('[aria-label="Local endpoint"]').value === 'LOCAL_TEST_ENDPOINT');
    action('next').click();
    await wait('model input', () => tour('[aria-label="Model ID"]'));
    input(tour('[aria-label="Model ID"]'), 'suite-loopback');
    await wait('save default', () => !action('save').disabled);
    action('save').click();
    await wait('setup complete', () => !q('.setup-tour[open]') && q('.chat-model')?.textContent.includes('suite-loopback'));
    const scan = () => q('.project-offer .active:enabled');
    const projectDialog = selector => q(`.project-dialog[open] ${selector}`);
    const task = 'Confirm the welcome screen';
    const preview = () => projectDialog('.send-btn:enabled') && projectDialog('.scan-phases')
      && projectDialog('.project-body').textContent.includes(task);
    await wait('unconfigured folder', scan);
    scan().click();
    await wait('local project preview', preview);
    projectDialog('footer .tb-btn').click();
    await wait('cancel without writing', () => !q('.project-dialog[open]') && scan());
    await wait('scan cancellation on disk', () => window.scanCancelledCleanly);
    scan().click();
    await wait('review proposed config', preview);
    projectDialog('.send-btn').click();
    await wait('scanned Mission', () => !q('.project-dialog[open]') && !q('.project-offer')
      && q('.project-summary strong')?.textContent === 'devtonic.config.json'
      && q('.mission-next')?.textContent.includes(task) && q('.phase-row select:enabled'));
    q('.project-summary .continuity-actions button').click();
    await wait('scanned Progress', () => q(`.todo-check[aria-label="${task}"][aria-checked="false"]`)
      && q('.prog-file')?.textContent.includes('devtonic.config.json') && q('.rail .project-new:enabled'));
    q('.rail .project-new').click();
    await wait('new project name', () => projectDialog('#project-name'));
    input(projectDialog('#project-name'), 'Fresh project');
    await wait('choose parent directory', () => projectDialog('button[type=submit]:enabled'));
    await wait('ready to create project', () => window.readyToCreate);
    projectDialog('button[type=submit]').click();
    await wait('new folder opened', () => q('.project-switch:enabled span')?.textContent === 'Fresh project'
      && !q('.project-dialog[open]') && !q('.project-offer') && q('.chat-input'));
    // First paint is not acknowledgement of the new epoch's mount requests.
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    await wait('ready to switch back', () => window.readyToSwitch);
    q('.project-switch').click();
    await wait('existing config opened', () => q('.project-switch span')?.textContent === 'sample project'
      && !q('.project-offer') && q('.chat-model')?.textContent.includes('suite-loopback'));
    const access = () => q('.suite-chat .chat-status [aria-label="Project tools"]');
    await wait('project access by default', () => access()?.getAttribute('aria-pressed') === 'true'
      && access().textContent.includes('Project access'));
    const status = q('.suite-chat .chat-status').getBoundingClientRect();
    const divider = getComputedStyle(q('.suite-chat .chat-status'));
    const caption = getComputedStyle(q('.studio'), '::before');
    if (divider.borderTopStyle !== 'solid' || parseFloat(divider.borderTopWidth) < 0.5
      || !parseFloat(divider.paddingTop)) throw Error('missing chat status divider');
    if (divider.backgroundColor === getComputedStyle(q('.suite-chat .chat-scroll')).backgroundColor
      || divider.backgroundColor === 'rgba(0, 0, 0, 0)') throw Error('chat status blends into transcript');
    if (!parseFloat(caption.height) || !parseFloat(caption.left) || !parseFloat(caption.right)
      || caption.pointerEvents !== 'none') throw Error('missing inset title bar separator');
    const frame = q('.suite-chat .chat-status + .composer')?.getBoundingClientRect();
    if (!frame?.width || !status.height || status.bottom > frame.top || Math.abs(frame.left - status.left) > 1
      || Math.abs(frame.right - status.right) > 1 || !q('.composer textarea.chat-input') || !q('.chat-status .chat-workers')?.offsetWidth
      || q('.composer :is(.chat-access,.chat-hint,.prompt-queue,.route-prediction)')) throw Error('chat status must be above the message frame');
    const toggle = name => q(`.rail nav button[aria-label="${name}"][aria-expanded]`);
    const visible = selector => !!q(`.rail ${selector}`)?.offsetWidth;
    const initialCompact = !!q('.rail.compact');
    const switchSidebar = () => q('.rail .identity button').click();
    const expanded = (name, open) => toggle(name)?.offsetWidth && toggle(name).getAttribute('aria-expanded') === String(open);
    await wait('default sidebar groups', () => expanded('Workspace', true) && expanded('Google', false) && expanded('Project', false)
      && visible('[data-panel=workers]') && visible('[data-panel=git]') && !visible('[data-panel=gmail]') && !visible('[data-panel=calendar]')
      && !visible('[data-panel=mission]') && !visible('[aria-label="Open system terminal"]'));
    toggle('Workspace').click();
    await wait('hide workspace links, not panels', () => expanded('Workspace', false) && !visible('[data-panel=workers]')
      && !visible('[data-panel=chat]') && q('.chat-input')?.offsetWidth);
    q('.rail .find').click();
    const findWorkers = () => [...document.querySelectorAll('.finder[open] [role=option]')].find(button => button.textContent === 'Workers');
    await wait('find a collapsed panel', findWorkers);
    findWorkers().click();
    await wait('open hidden Workers', () => q('.suite-workers')?.offsetWidth && expanded('Workspace', false));
    switchSidebar();
    await wait('preserve collapsed groups after resizing', () => !!q('.rail.compact') !== initialCompact && expanded('Workspace', false)
      && expanded('Google', false) && expanded('Project', false) && !visible('[data-panel=code]') && !visible('[data-panel=git]'));
    toggle('Google').click();
    await wait('show Google only', () => visible('[data-panel=gmail]') && !visible('[data-panel=git]') && !visible('[data-panel=workers]'));
    toggle('Project').click();
    await wait('show project tools', () => visible('[data-panel=mission]') && !visible('[data-panel=git]') && !visible('[data-panel=workers]'));
    toggle('Workspace').click();
    switchSidebar();
    await wait('expand sidebar groups', () => !!q('.rail.compact') === initialCompact && visible('[data-panel=git]')
      && visible('[aria-label="Open system terminal"]') && visible('[data-panel=gmail]') && visible('[data-panel=workers]'));
    panel('workers');
    await wait('worker controls', () => q('.suite-workers [data-action="review-queue"]:enabled')?.offsetWidth);
    q('.suite-workers [data-action="review-queue"]').click();
    await wait('declined worker request', () => q('.workspace-notice')?.textContent.includes('Worker chain declined'));
    q('.rail .find').click();
    const reset = () => [...document.querySelectorAll('.finder[open] [role=option]')]
      .find(button => button.textContent === 'Reset workspace layout');
    await wait('layout actions', reset);
    reset().click();
    const undo = () => q('button[title="Undo layout change"]');
    await wait('layout undo', undo);
    if (undo().getBoundingClientRect().bottom > q('.workspace-notice').getBoundingClientRect().top)
      throw Error('workspace notice overlaps Undo');
    undo().click();
    await wait('restore layout under notice', () => !undo() && q('.suite-workers')?.offsetWidth);
    q('.workspace-notice button').click();
    if (q('.chain-report') || q('.worker-message')) throw Error('unapproved worker launched');
    access().click();
    await wait('chat only', () => access()?.getAttribute('aria-pressed') === 'false');
    await wait('workers disabled in chat only', () => q('.suite-workers [data-action="review-queue"]:disabled'));
    panel('workspaces');
    await wait('saved workspace', () => q('.ws-current')?.textContent.includes('Window 1') && q('.ws-open'));
    for (const [id, label] of [['gmail', 'Gmail'], ['calendar', 'Google Calendar']]) {
      panel(id);
      await wait(label, () => q(`.google-workspace[aria-label="${label}"] .google-setup .google-primary:enabled`)?.offsetWidth);
    }
    q('.chat-model').click();
    await wait('chat picker', () => q('.chat-route-pop [aria-label="Show providers"]'));
    q('.chat-route-pop [aria-label="Show providers"]').click();
    await wait('subscription option', () => q('.chat-route-pop [data-value="openai-codex"]'));
    q('.chat-route-pop [data-value="openai-codex"]').click();
    await wait('model picker', () => q('.chat-route-pop [aria-label="Provider"]')?.value.includes('Codex')
      && q('.chat-route-pop [aria-label="Show models"]:enabled'));
    q('.chat-route-pop [aria-label="Show models"]').click();
    await wait('Codex models', () => q('.chat-route-pop [role="option"][data-value^="gpt-"]'));
    if (q('.chat-route-pop [data-action="refresh-models"]')) throw Error('unsigned Codex cannot discover private models');
    q('.chat-route-pop [aria-label="Show providers"]').click();
    await wait('OpenAI API route', () => q('.chat-route-pop [data-value="openai-api"]'));
    q('.chat-route-pop [data-value="openai-api"]').click();
    await wait('public model refresh', () => q('.chat-route-pop [data-action="refresh-models"]:enabled'));
    q('.chat-route-pop [data-action="refresh-models"]').click();
    await wait('offline model fallback', () => q('.chat-route-pop .model-refresh')?.textContent.includes('previous list'));
    q('.chat-route-pop [aria-label="Show models"]').click();
    await wait('offline choices remain', () => q('.chat-route-pop [role="option"][data-value^="gpt-"]'));
    q('[aria-label="Close model selector"]').click();
    panel('settings');
    await wait('profile list', () => q('[aria-label="Devtonic profile"]')?.value === 'default');
    await wait('routine access without Full access', () => q('.danger-card [role="switch"][aria-checked="false"]')
      && q('[aria-label="Agent permissions"]')?.textContent.includes('Always allow')
      && q('[aria-label="Link a phone"] button')?.textContent === 'Link a phone');
    const permissions = q('[aria-label="Agent permissions"]');
    const history = permissions.previousElementSibling;
    if (!history?.textContent.includes('Electron history') || permissions.getBoundingClientRect().top
      - history.getBoundingClientRect().bottom < 10) throw Error('missing settings card spacing');
    await wait('verified update ready', () => q('.app-updates')?.textContent.includes('0.1.0a999999')
      && q('.update-ready') && q('.app-updates [role="switch"][aria-checked="true"]:enabled'));
    await wait('update notification', () => q('.update-notice .update-restart:enabled') && q('.update-later'));
    q('.update-later').click();
    await wait('defer update', () => !q('.update-notice') && q('.app-updates .update-restart:enabled'));
    q('.app-updates [role="switch"]').click();
    await wait('opt out of update', () => q('.app-updates [role="switch"][aria-checked="false"]:enabled'));
    const scale = q('[aria-label="UI scale"]');
    input(scale, '110');
    await wait('workspace scale', () => scale.getAttribute('aria-valuetext') === '110%');
    input(scale, '100');
    await wait('restore scale', () => scale.getAttribute('aria-valuetext') === '100%');
    panel('browser');
    await wait('browser address bar', () => q('.studio-browser [aria-label="Web address"]'));
    panel('history');
    await wait('automatic project history', () => q('[aria-label="Electron conversation"]')?.value === 'My chat'
      && document.querySelectorAll('.history-text').length === 2 && q('.history-entry:last-child')?.textContent.includes('Desktop reply'));
    if (document.body.textContent.includes('Other project') || q('.chat-input').value) throw Error('unexpected history');
    q('.history-entry:last-child button').click();
    await wait('explicit history draft', () => q('.chat-input').value.includes('Desktop reply'));
    input(q('.chat-input'), '');
    await wait('clear history draft', () => !q('.chat-input').value);
    panel('chat');
    panel('code');
    await wait('workspace', () => q('.chat-input')?.offsetWidth && q('.ft-item[data-path="hello.py"]')?.offsetWidth);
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
    // Larger than CodeMirror's viewport parse horizon. No scrolling or typing
    // should be necessary to find the incomplete assignment on the first line.
    q('.ft-item[data-path="large.js"]').click();
    await wait('large-file error without scrolling', () => q('.code-language')?.textContent === 'JavaScript'
      && q('.cm-lint-marker-error') && q('.code-problems:enabled') && q('.cm-scroller')?.scrollTop === 0);
    q('.ft-item[data-path="example"]').click();
    await wait('automatic Python and live error', () => q('.code-language')?.textContent === 'Python'
      && q('.cm-lint-marker-error') && q('.code-problems:enabled'));
    q('.code-problems').click();
    await wait('jump to error', () => q('.code-position')?.textContent.includes('Ln 3'));
    const field = q('.cm-content');
    field.focus();
    const selection = getSelection();
    const last = field.querySelector('.cm-line:last-child');
    selection.selectAllChildren(last);
    selection.collapseToEnd();
    await new Promise(resolve => requestAnimationFrame(resolve));
    if (!document.execCommand('insertText', false, 'greet')) throw Error('editor input failed');
    await wait('local identifier prediction', () => q('.cm-tooltip-autocomplete [aria-selected="true"] .cm-completionLabel')?.textContent === 'greeting_label'
      && q('.cm-completion-tab'));
    field.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', code: 'Tab', keyCode: 9, bubbles: true, cancelable: true }));
    await wait('Tab completes and diagnostics clear', () => q('.cm-content')?.textContent.endsWith('value = greeting_label')
      && !q('.code-problems') && !q('.cm-lint-marker-error') && q('.code-path [aria-label="Save"]:enabled'));
    q('.code-path [aria-label="Save"]').click();
    // Save disables immediately, but the tree stays locked until the native reply.
    const nextFile = () => q('.ft-item[data-path="hello.py"]:enabled');
    await wait('save prediction', () => q('.code-status [role="status"]')?.textContent === 'Saved'
      && q('.code-path [aria-label="Save"]:disabled') && nextFile());
    nextFile().click();
    // Both fixtures contain “greeting”. Wait for the new document and React toolbar.
    const greetingFile = () => q('.cm-content[aria-label="hello.py"]');
    await wait('CodeMirror', () => greetingFile()?.textContent.includes('greeting')
      && q('.code-crumbs [data-crumb="hello.py"][aria-current="page"]')
      && q('.code-line-wrap:enabled') && q('.code-position:enabled') && q('.code-recent-toggle:enabled'));
    q('.code-line-wrap').click();
    await wait('line wrapping', () => q('.cm-content.cm-lineWrapping'));
    q('.code-position').click();
    await wait('go to line', () => q('.code-goto input'));
    input(q('.code-goto input'), '1:4');
    q('.code-goto [type="submit"]').click();
    await wait('cursor position', () => q('.code-position')?.textContent.includes('Col 4'));
    q('.code-recent-toggle').click();
    await wait('recent files', () => q('.code-recents[open] [data-path="hello.py"][aria-current="true"]'));
    q('[aria-label="Close recent files"]').click();
    q('[title="Maximize pane"]').click();
    await wait('maximize', () => q('.dock-mbox-show [title="Restore pane"]'));
    q('.dock-mbox-show [title="Restore pane"]').click();
    // rc-dock keeps the outgoing pane in its hidden animation layer.
    await wait('restore', () => !q('.dock-mbox-show') && q('.conversation')?.offsetWidth);
    panel('git');
    await wait('Git in a plain folder', () => q('.studio-git .editor-start h2'));
    if (!q('[aria-label="Open system terminal"]')) throw Error('missing project action');
    panel('map');
    await wait('project nodes', () => q('.map-links') && q('.map-node[data-path="hello.py"]'));
    input(q('.map-search input'), 'hello');
    await wait('search map', () => q('.map-results .map-node[data-path="hello.py"]'));
    q('.map-results .map-node').click();
    await wait('focus map', () => q('.map-focus')?.textContent.includes('hello.py'));
    q('.map-focus [aria-label="Exit focus"]').click();
    await wait('return to map results', () => !q('.map-focus') && q('.map-results .map-node'));
    panel('usage');
    await wait('usage', () => q('.dt-usage .du-find'));
    panel('notes');
    await wait('notes', () => q('.studio-notes textarea')?.value === 'Desktop note');
    input(q('.studio-notes textarea'), '**Local note**<img src="x" onerror="window.unsafe=true"> [docs](https://example.org/guide) [bad](file:///private)');
    q('.studio-notes .tb-btn').click();
    await wait('sanitized preview', () => q('.note-preview strong')?.textContent === 'Local note');
    if (q('.note-preview img') || window.unsafe) throw Error('unsafe Markdown');
    if (document.querySelectorAll('.note-preview [data-external]').length !== 1 || q('.note-preview a[href]'))
      throw Error('external link interception');
    q('.studio-notes .tb-btn').click();
    await wait('edit note', () => q('.studio-notes textarea'));
    q('[aria-label="Split preview"]').click();
    await wait('split note', () => q('.note-preview strong') && q('.studio-notes textarea'));
    input(q('.studio-notes textarea'), 'Shared note');
    await wait('editable shared note', () => q('.studio-notes small .tb-btn:enabled')?.textContent === 'Save notes');
    q('.studio-notes small .tb-btn').click();
    await wait('saved notes', () => !q('.studio-notes small').textContent.includes('Unsaved'));
    panel('mission');
    await wait('project overview', () => q('.phase-row select:enabled')?.value === 'active'
      && q('.project-ref')?.textContent === 'hello.py:1' && q('.project-layer')?.textContent.includes('Entry point'));
    const phase = q('.phase-row select');
    phase.value = 'done';
    phase.dispatchEvent(new Event('change', { bubbles: true }));
    await wait('phase edit', () => q('.project-phases .tb-btn:nth-child(2):enabled'));
    q('.project-phases .tb-btn:nth-child(2)').click();
    await wait('phase saved', () => !q('.project-phases .tb-btn:nth-child(3)') && q('.phase-row select:enabled')?.value === 'done');
    q('.project-card summary').click();
    q('.project-ref').click();
    await wait('linked code reference', () => q('.code-position')?.textContent.includes('Col 1'));
    panel('code');
    await wait('preserved buffer', () => greetingFile()?.offsetWidth && greetingFile().textContent.includes('greeting'));
    panel('progress');
    await wait('progress', () => q('.todo-add input') && q('.prog-file').textContent.includes('devtonic.config.json'));
    input(q('.todo-add input'), 'Check the installed build');
    await wait('pending title', () => !q('.todo-add button').disabled);
    q('.todo-add button').click();
    await wait('add task', () => q('.todo-text') && !q('.prog-head .tb-btn').disabled);
    q('.prog-head .tb-btn').click();
    await wait('saved progress', () => q('.prog-head [role="status"]')?.textContent === 'Saved');
    panel('settings');
    const profileModel = () => q('.suite-model-settings [aria-label="Use profile model"]:enabled');
    await wait('profile model in Settings', () => profileModel()?.offsetWidth);
    if (q('.composer [aria-label="Use profile model"]')) throw Error('profile button in composer');
    profileModel().click();
    await wait('public route loaded', () => q('.workspace-notice')?.textContent.includes('Profile model loaded')
      && q('.chat-model')?.textContent.includes('suite-loopback'));
    input(q('.chat-input'), 'Inspect this file');
    const model = selector => q(`.suite-model-settings .suite-route ${selector}`);
    input(model('[aria-label="Model ID"]'), 'workspace-model');
    await wait('pin a workspace model', () => model('[data-action="apply"]:enabled')
      && model('[aria-label="Model ID"]').value === 'workspace-model');
    model('[data-action="apply"]').click();
    await wait('workspace and profile models stay separate', () => model('[data-action="reset-model"]:enabled')
      && model('.route-scope').textContent.includes('suite-loopback') && q('.chat-model[data-pinned="true"]')?.textContent.includes('workspace-model'));
    model('[data-action="reset-model"]').click();
    await wait('follow the profile model', () => q('.chat-model[data-pinned="false"]')?.textContent.includes('suite-loopback')
      && !model('[data-action="reset-model"]') && q('.chat-input').value === 'Inspect this file');
    panel('config');
    const effort = () => q('.composer select[aria-label="Reasoning effort"]');
    const cfg = s => q('.suite-config ' + s);
    const effortSaved = value => effort()?.offsetWidth && !effort().disabled && effort().value === value
      && effort().dataset.pinned === String(value !== 'inherit') && effort().title === 'Effort'
      && effort().selectedOptions[0]?.textContent === (value === 'inherit' ? 'Default' : value || 'Default')
      && !q('.composer .effort-picker span')
      && cfg('[aria-label="Reasoning effort"]')?.value === '' && cfg('[data-action="save-config"]')?.textContent === 'Saved';
    await wait('default reasoning effort', () => effortSaved('inherit') && effort().querySelector('option[value="high"]'));
    for (const value of ['high', '', 'inherit']) {
      effort().value = value;
      effort().dispatchEvent(new Event('change', { bubbles: true }));
      await wait(`workspace effort: ${value || 'default'}`, () => effortSaved(value) && q('.chat-input').value === 'Inspect this file');
    }
    panel('review');
    const reviewButton = label => Array.from(document.querySelectorAll('.suite-review button'))
      .find(button => button.textContent.trim() === label && !button.disabled);
    await wait('select file', () => reviewButton('Add open file'));
    reviewButton('Add open file').click();
    await wait('review selection', () => reviewButton('Preview prompt'));
    reviewButton('Preview prompt').click();
    await wait('review consent', () => q('.sr-message')?.textContent.includes('greeting') && q('.sr-primary')?.disabled);
    if (!q('.composer .send-btn').disabled || !effort().disabled) throw Error('chat unlocked during file preview');
    if (!q('.suite-chat .chat-status [data-action="open-review"]:enabled')) throw Error('missing review shortcut above composer');
    reviewButton('Cancel').click();
    await wait('cancel without sending', () => !q('.sr-message') && !q('.composer .send-btn').disabled);
    panel('code');
    input(q('.chat-input'), 'Remember a color.');
    await wait('composer', () => !q('.composer .send-btn').disabled);
    q('.composer .send-btn').click();
    const rows = () => document.querySelectorAll('.suite-chat .chat-status .queue-row');
    for (const [index, text] of ['First waiting', 'Second waiting'].entries()) {
      await wait('queue ready', () => q('.suite-chat .chat-status .queue-add') && !q('.chat-input').value);
      input(q('.chat-input'), text);
      await wait('queue enabled', () => q('.suite-chat .chat-status .queue-add:enabled'));
      q('.suite-chat .chat-status .queue-add').click();
      await wait(`queued ${index + 1}`, () => rows().length === index + 1);
    }
    const originalRow = rows()[0];
    if (!effort().disabled) throw Error('reasoning effort unlocked during queue');
    rows()[1].querySelector('.queue-up').click();
    await wait('move prompt', () => rows()[0].textContent.includes('Second waiting'));
    if (originalRow.isConnected) throw Error('stale queue control reused');
    rows()[0].querySelector('.queue-edit').click();
    await wait('edit prompt', () => q('.suite-chat .chat-status .queue-editor textarea'));
    input(q('.queue-editor textarea'), 'Revised waiting');
    await wait('save prompt', () => q('.queue-save:enabled') && q('.queue-editor textarea').value === 'Revised waiting');
    q('.queue-save').click();
    await wait('edited prompt', () => !q('.queue-editor') && rows()[0].textContent.includes('Revised waiting'));
    panel('tasks');
    await wait('active turn', () => q('.agent-turn[aria-label="Current turn"] .agent-phase'));
    if (q('.suite-agents').textContent.includes('Revised waiting')) throw Error('Queue text in activity');
    panel('code');
    rows()[1].querySelector('.queue-edit').click();
    await wait('another queue edit', () => q('.queue-editor textarea'));
    input(q('.queue-editor textarea'), 'Not submitted');
    for (const count of [1, 0]) {
      rows()[0].querySelector('[title="Remove from queue"]').click();
      await wait(`remove prompt ${count}`, () => rows().length === count);
    }
    await wait('Agent reply', () => q('.chat-scroll')?.textContent.includes('Cobalt.'));
    await wait('can rename', () => q('button[aria-label="Rename chat"]:enabled'));
    q('button[aria-label="Rename chat"]').click();
    await wait('rename chat', () => q('.chat-name'));
    input(q('.chat-name'), 'Colour notes');
    await wait('rename enabled', () => q('.chat-name').value === 'Colour notes');
    q('.chat-switcher button[type="submit"]').click();
    await wait('new chat name', () => q('.session-select').options[0].text === 'Colour notes' && !q('.chat-name'));
    input(q('.chat-input'), 'An unsent draft');
    q('[aria-label="New chat"]').click();
    await wait('new chat', () => q('.session-select')?.options.length === 2 && !q('.chat-input').value
      && !q('.chat-scroll').textContent.includes('Cobalt.'));
    if (q('.queue-editor')) throw Error('queue draft crossed chats');
    q('button[aria-label="Search chats"]').click();
    await wait('search chats', () => q('.chat-search'));
    input(q('.chat-search'), 'colour');
    await wait('find renamed chat', () => document.querySelectorAll('.chat-switcher [role="option"]').length === 1);
    q('.chat-switcher [role="option"]').click();
    await wait('restore chat', () => q('.chat-scroll').textContent.includes('Cobalt.') && q('.chat-input').value === 'An unsent draft');
    if (q('.queue-editor textarea')?.value !== 'Not submitted' || !q('.queue-save').disabled) throw Error('lost queue draft');
    q('.queue-editor button').click();
    await wait('return focus to composer', () => !q('.queue-editor') && document.activeElement === q('.composer .chat-input'));
    const log = q('.suite-chat .chat-scroll');
    const bubble = log.querySelector('.msg.hermes .bubble');
    const gap = () => log.scrollHeight - log.clientHeight - log.scrollTop;
    const painted = () => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    // Late text layout can grow an existing message without resizing the dock.
    bubble.style.minHeight = `${log.clientHeight + 450}px`;
    await painted();
    if (log.scrollTop < 400 || gap() > 1) throw Error('chat failed to follow growing message');
    log.scrollTop = 50;
    await painted();
    bubble.style.minHeight = `${log.clientHeight + 700}px`;
    await painted();
    if (Math.abs(log.scrollTop - 50) > 1) throw Error('chat lost reading position');
    await wait('resume following conversation', () => q('[data-action="chat-latest"]'));
    // A layout change, not a reader gesture, closes most of the remaining gap.
    log.scrollTop = log.scrollHeight - log.clientHeight - 120;
    await painted();
    const readingTop = log.scrollTop;
    bubble.style.minHeight = `${log.clientHeight + 590}px`;
    await painted();
    if (gap() < 1 || gap() > 20 || !q('[data-action="chat-latest"]')) throw Error('layout resumed chat');
    bubble.style.minHeight = `${log.clientHeight + 700}px`;
    await painted();
    if (Math.abs(log.scrollTop - readingTop) > 1) throw Error('chat jumped after layout change');
    q('[data-action="chat-latest"]').click();
    await painted();
    if (gap() > 1 || q('[data-action="chat-latest"]')) throw Error('Latest failed to resume following');
    bubble.style.minHeight = `${log.clientHeight + 900}px`;
    await painted();
    bubble.style.removeProperty('min-height');
    await painted();
    if (gap() > 1) throw Error('chat failed to reattach');
    input(q('.chat-input'), '');
    panel('usage');
    await wait('load counters', () => q('.dt-usage .du-find:enabled')?.offsetWidth);
    q('.dt-usage .du-find').click();
    await wait('measured turn', () => q('.du-model')?.textContent.includes('suite-loopback')
      && q('.du-metrics b')?.textContent === '21' && q('.du-find:enabled')?.textContent.includes('Find prices'));
    q('.du-model details').open = true;
    const rate = field => q(`.du-model input[name="${field}"]`);
    input(rate('input'), '2000000');
    q('.du-model form button').click();
    await wait('reject token count', () => q('.dt-usage [role=alert]')?.textContent.includes('per million'));
    input(rate('input'), '100');
    input(rate('output'), '25');
    q('.du-model form button').click();
    await wait('apply unit prices', () => q('.du-metrics')?.textContent.includes('≈$0.0018'));
    q('.du-model .du-reset').click();
    await wait('reset unit prices', () => !rate('input').value && !rate('output').value
      && !q('.du-metrics').textContent.includes('≈$0.0018'));
    panel('config');
    await wait('profile Config', () => cfg('[aria-label="Personality"]') && cfg('[aria-label="Prompt for missing variables"]'));
    const persona = cfg('[aria-label="Personality"]');
    persona.value = 'Concise';
    persona.dispatchEvent(new Event('change', { bubbles: true }));
    await wait('dirty Config blocks composer changes', () => cfg('[data-action="save-config"]:enabled') && effort().disabled);
    cfg('[aria-label="Prompt for missing variables"]').click();
    await wait('apply persona without popups', () => cfg('[aria-label="Personality"]').value === 'Concise'
      && cfg('[aria-label="Prompt for missing variables"][aria-checked="false"]'));
    cfg('[data-section="auto"]').click();
    await wait('routing editor', () => cfg('[aria-label="Deep reasoning model"]'));
    input(cfg('[aria-label="Deep reasoning model"]'), 'suite-loopback-other');
    await wait('tier edited', () => cfg('[aria-label="Deep reasoning model"]').value === 'suite-loopback-other');
    cfg('[aria-label="Enable Auto for this provider"]').click();
    await wait('save tiers', () => cfg('[data-action="save-config"]:enabled'));
    cfg('[data-action="save-config"]').click();
    await wait('persist Auto', () => q('.auto-mode.enabled') && cfg('[data-action="save-config"]')?.textContent === 'Saved');
    input(q('.chat-input'), 'Plan the work.');
    await wait('preview without sending', () => q('.suite-chat .chat-status .route-prediction')?.textContent.includes('suite-loopback-other') && q('.composer .send-btn:enabled'));
    q('.composer .send-btn').click();
    panel('plan');
    await wait('live checklist', () => q('.suite-plan [data-live="true"]')?.textContent.includes('Verify the checklist'));
    await wait('finish checklist', () => q('.suite-plan [data-state="completed"]') && q('.chat-scroll .env-hint')?.textContent.includes('EXAMPLE_SERVICE_URL'));
    if (q('.suite-plan [data-live="true"]') || q('.suite-plan [role="progressbar"]')?.getAttribute('aria-valuenow') !== '1')
      throw Error('task did not complete');
    panel('secrets');
    await wait('masked entry handoff', () => q('.dock-tab-active') && q('[data-panel="secrets"][aria-pressed="true"]'));
    panel('code');
    await wait('return to saved file', () => greetingFile()?.offsetWidth && q('.code-position')?.offsetWidth);
    const switchTo = index => {
      const menu = q('.session-select');
      menu.selectedIndex = index;
      menu.dispatchEvent(new Event('change', { bubbles: true }));
    };
    switchTo(1);
    await wait('separate project permissions', () => access()?.getAttribute('aria-pressed') === 'true');
    panel('progress');
    await wait('saved backlog before agent work', () => q('.todo-check[aria-label="Check the installed build"]')?.offsetWidth);
    for (const [text, result] of [['Update the greeting.', 'Greeting updated.'], ['Read again.', 'Read declined.']]) {
      if (text === 'Read again.') {
        panel('config');
        await wait('routine access setting', () => cfg('[data-section="chat"]'));
        cfg('[data-section="chat"]').click();
        const review = () => cfg('[aria-label="Review routine tools"]');
        await wait('routine access on', () => review()?.getAttribute('aria-checked') === 'false');
        review().click();
        await wait('save strict mode', () => cfg('[data-action="save-config"]:enabled'));
        cfg('[data-action="save-config"]').click();
        await wait('strict mode saved', () => access()?.textContent.includes('Ask first'));
        panel('code');
      }
      input(q('.chat-input'), text);
      await wait('project request', () => q('.composer .send-btn:enabled'));
      q('.composer .send-btn').click();
      if (text === 'Update the greeting.') {
        await wait('task added before reply', () => q('.todo-check[aria-label="Update the greeting"][aria-checked="false"]')?.offsetWidth);
      }
      await wait(text === 'Update the greeting.' ? 'live tracker visible' : result,
        () => q('.chat-scroll').textContent.includes(result) && q('.session-select:enabled'));
      if (text === 'Update the greeting.') {
        await wait('verified task completed', () => q('.todo-check[aria-label="Update the greeting"][aria-checked="true"]'));
        panel('mission');
        await wait('new active phase and shared totals', () => q('.project-summary')?.textContent.includes('1 of 2 tasks complete')
          && q('.phase-row[data-status="active"] input')?.value === 'Review greeting');
      }
    }
    await wait('reload automatic change', () => greetingFile()?.textContent.includes('Welcome'));
    switchTo(0);
    await wait('original chat only', () => access()?.getAttribute('aria-pressed') === 'false'
      && q('.chat-scroll').textContent.includes('Cobalt.') && !q('.chat-scroll').textContent.includes('Greeting updated.'));
    input(q('.chat-input'), 'Reopen this draft');
    await wait('prepare restart', () => q('.chat-input').value === 'Reopen this draft');
    if (q('input[type="password"]')) throw Error('secret field in privileged webview');
    document.title = 'probe: passed';
  } catch (error) {
    document.title = `probe: failed ${error.message}`;
  }
})(); void 0;
