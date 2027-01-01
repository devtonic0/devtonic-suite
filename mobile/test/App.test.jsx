import React from 'react';
import { AccessibilityInfo, BackHandler, FlatList, Keyboard, Linking, Platform } from 'react-native';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react-native';
import { Camera } from 'expo-camera';
import { Companion } from '../App';
import { createSession } from '../session.mjs';

jest.mock('expo-camera', () => ({
  Camera: { requestCameraPermissionsAsync: jest.fn() },
  CameraView: require('react-native').View,
}));
jest.mock('react-native-safe-area-context', () => require('react-native-safe-area-context/jest/mock').default);

const snapshot = {
  project: 'Test workspace', slot: 2,
  chat: { id: 4, version: 8, chats: [{ id: 4, name: 'First' }, { id: 9, name: 'Second' }],
    model: 'Test model', provider: 'Test provider', busy: false, canSend: true, canStop: false,
    status: 'Ready', queue: 0, messages: [{ who: 'hermes', text: 'From desktop' }],
    plan: [{ text: 'Verified item', status: 'completed' }] },
  mission: { count: 4, done: 1, upNext: ['Next item'], phases: [{ title: 'Current phase', status: 'active' }] },
};
async function mount(data, options) {
  const link = { host: 'relay.example', close: jest.fn(), resume: async () => data,
    request: jest.fn(async () => data), unlink: jest.fn(async () => true), ...options };
  const phone = createSession(link);
  await phone.resume();
  await render(<Companion phone={phone}/>);
  return { phone, link };
}
const press = label => fireEvent.press(screen.getByLabelText(label));
async function chooseSection(section) {
  await press(section);
  await screen.findByLabelText('Open navigation');
}
async function visit(section) {
  await press('Open navigation');
  await chooseSection(section);
}
afterEach(() => jest.restoreAllMocks());

test('navigation exposes the workspace sections only in the drawer and blocks the underlying composer', async () => {
  const { link } = await mount(snapshot);
  const dismiss = jest.spyOn(Keyboard, 'dismiss');
  const sections = ['Chat', 'History', 'Agents', 'Workers', 'Tasks', 'Mission', 'Settings'];
  await fireEvent.changeText(screen.getByLabelText('Message'), 'Keep this draft');
  const send = screen.getByLabelText('Send message');
  expect(screen.getByText('Test workspace · Window 2')).toBeOnTheScreen();
  expect(screen.getByRole('button', { name: 'Open navigation', expanded: false })).toBeEnabled();
  expect(screen.queryAllByRole('tab', { includeHiddenElements: true })).toHaveLength(0);
  for (const name of sections) expect(screen.queryByLabelText(name, { includeHiddenElements: true })).toBeNull();

  await press('Open navigation');
  expect(dismiss).toHaveBeenCalled();
  expect(screen.getByRole('header', { name: 'Test workspace' })).toBeOnTheScreen();
  expect(screen.getByText('Workspace · Window 2')).toBeOnTheScreen();
  expect(screen.queryByLabelText('New chat')).toBeNull();
  expect(screen.queryByLabelText('Message')).toBeNull();
  await fireEvent.press(send);
  for (const name of sections) {
    expect(screen.getByRole('button', { name, selected: name === 'Chat' })).toBeEnabled();
  }
  await chooseSection('History');
  expect(screen.queryByLabelText('Close navigation', { includeHiddenElements: true })).toBeNull();
  expect(screen.getByLabelText('Search chats')).toBeOnTheScreen();
  await press('Open navigation');
  expect(screen.getByRole('button', { name: 'History', selected: true })).toBeEnabled();
  await chooseSection('Chat');
  expect(screen.getByLabelText('Message').props.value).toBe('Keep this draft');
  expect(link.request).not.toHaveBeenCalled();
  expect(link.unlink).not.toHaveBeenCalled();
});

test('close, backdrop and escape dismiss navigation without resetting the screen or stranding focus', async () => {
  const { link } = await mount(snapshot);
  const expectFocus = label => waitFor(() => {
    const [button, event] = AccessibilityInfo.sendAccessibilityEvent.mock.lastCall || [];
    expect(event).toBe('focus');
    expect(button.props.accessibilityLabel).toBe(label);
  });
  await visit('History');
  await fireEvent.changeText(screen.getByLabelText('Search chats'), 'Second');
  for (const dismiss of [
    () => press('Close navigation'),
    () => fireEvent.press(screen.getByTestId('navigation-backdrop')),
    () => fireEvent(screen.getByLabelText('Close navigation'), 'accessibilityEscape'),
    () => fireEvent(screen.getByLabelText('Close navigation'), 'keyDown', { nativeEvent: { key: 'Escape' } }),
  ]) {
    await press('Open navigation');
    await expectFocus('Close navigation');
    await dismiss();
    await expectFocus('Open navigation');
    expect(screen.getByLabelText('Search chats').props.value).toBe('Second');
    expect(screen.queryByLabelText('Close navigation')).toBeNull();
  }
  expect(link.request).not.toHaveBeenCalled();
});

test('hardware back dismisses navigation before returning to Chat or leaving the workspace', async () => {
  const listener = jest.spyOn(BackHandler, 'addEventListener');
  const back = handled => act(async () => {
    const [event, handle] = listener.mock.lastCall;
    expect(event).toBe('hardwareBackPress');
    expect(handle()).toBe(handled);
  });
  await mount(snapshot);
  await visit('Mission');
  await press('Open navigation');
  await back(true);
  expect(await screen.findByText('Next item')).toBeOnTheScreen();
  await back(true);
  expect(screen.getByLabelText('Message')).toBeOnTheScreen();
  await back(false);
});

test('pairing guide separates the desktop invite and the approval without requesting the camera', async () => {
  Camera.requestCameraPermissionsAsync.mockClear();
  await mount(null);
  expect(screen.getByText('Link your computer')).toBeOnTheScreen();
  expect(screen.getByText(/Settings → Mobile companion/)).toBeOnTheScreen();
  expect(screen.getByText(/six digits/)).toBeOnTheScreen();
  expect(screen.getByLabelText('Scan QR code')).toBeEnabled();
  expect(Camera.requestCameraPermissionsAsync).not.toHaveBeenCalled();
});

test('camera refusal offers a settings path and keeps the scanner closed', async () => {
  Camera.requestCameraPermissionsAsync.mockResolvedValue({ granted: false });
  const { link } = await mount(null);
  await press('Scan QR code');
  expect(screen.getByLabelText('Open phone settings')).toBeEnabled();
  expect(screen.queryByTestId('scanner')).toBeNull();
  expect(link.request).not.toHaveBeenCalled();
  Camera.requestCameraPermissionsAsync.mockClear();
});

test('an idle blocked chat shows the desktop send reason in Chat and turn details', async () => {
  const sendReason = 'Choose a model on your computer.';
  const { link } = await mount({ ...snapshot, chat: { ...snapshot.chat, canSend: false, sendReason } });
  await fireEvent.changeText(screen.getByLabelText('Message'), 'Keep this draft');
  expect(screen.getByLabelText('Send message')).toBeDisabled();
  expect(screen.getByText(sendReason)).toBeOnTheScreen();
  await press('View turn details');
  expect(screen.getByText(sendReason)).toBeOnTheScreen();
  expect(link.request).not.toHaveBeenCalled();
});

test('a queued prompt explains why a new chat and composer cannot send', async () => {
  const { link } = await mount({ ...snapshot, chat: { ...snapshot.chat, queue: 1 } });
  await fireEvent.changeText(screen.getByLabelText('Message'), 'Keep this draft');
  expect(screen.getByLabelText('New chat')).toBeDisabled();
  expect(screen.getByLabelText('Send message')).toBeDisabled();
  expect(screen.getByText(/queued prompt/)).toBeOnTheScreen();
  await visit('History');
  expect(screen.getByLabelText('Open Second')).toBeDisabled();
  expect(link.request).not.toHaveBeenCalled();
});

test('message limit and counter count Unicode code points, not UTF-16 units', async () => {
  const { link } = await mount(snapshot);
  const message = '🍏'.repeat(8000);
  const input = screen.getByLabelText('Message');
  expect(input.props.maxLength).toBeUndefined();
  await fireEvent.changeText(input, message);
  expect(screen.getByText('8000/8000')).toBeOnTheScreen();
  await press('Send message');
  expect(link.request).toHaveBeenCalledWith('send', { id: 4, version: 8, text: message });
});

test('an oversized edit leaves the composer intact and shows a notice until a valid retry', async () => {
  const { link } = await mount(snapshot);
  const input = screen.getByLabelText('Message');
  await fireEvent.changeText(input, 'Keep both ends');
  await fireEvent.changeText(input, 'Keep ' + 'x'.repeat(8000) + 'both ends');
  const notice = /edit not applied.*8000 characters/i;
  expect(screen.queryByText(notice)).not.toBeNull();
  expect(screen.getByLabelText('Message').props.value).toBe('Keep both ends');
  expect(link.request).not.toHaveBeenCalled();
  await fireEvent.changeText(input, 'Keep these two ends');
  expect(screen.queryByText(notice)).toBeNull();
  await press('Send message');
  expect(link.request).toHaveBeenCalledWith('send', { id: 4, version: 8, text: 'Keep these two ends' });
});

test('camera opens only on request, then closes before host confirmation or pairing', async () => {
  Camera.requestCameraPermissionsAsync.mockResolvedValue({ granted: true });
  const { link } = await mount(null, { inspect: () => ({ host: 'relay.example', expires: Math.floor(Date.now() / 1000) + 110 }),
    pair: jest.fn((_, notify) => { notify('012345'); return new Promise(() => {}); }) });
  expect(Camera.requestCameraPermissionsAsync).not.toHaveBeenCalled();
  expect(screen.queryByTestId('scanner')).toBeNull();
  await press('Scan QR code');
  await fireEvent(screen.getByTestId('scanner'), 'onBarcodeScanned', { data: 'synthetic' });
  expect(screen.queryByTestId('scanner')).toBeNull();
  expect(screen.getByText('relay.example')).toBeOnTheScreen();
  expect(link.pair).not.toHaveBeenCalled();
  await press('Connect to relay');
  expect(screen.getByLabelText('Confirmation code 0 1 2 3 4 5')).toBeOnTheScreen();
  await press('Cancel');
  expect(screen.getByLabelText('Scan QR code')).toBeOnTheScreen();
});

test('desktop approval removes Cancel and the code before the secure save finishes', async () => {
  let approved;
  const { phone } = await mount(null, {
    inspect: () => ({ host: 'relay.example', expires: Math.floor(Date.now() / 1000) + 110 }),
    pair(_, notify, onApproved) {
      approved = onApproved;
      notify('012345');
      return new Promise(() => {});
    },
  });
  await act(async () => { phone.review('synthetic'); });
  await press('Connect to relay');
  expect(screen.getByLabelText('Cancel')).toBeOnTheScreen();
  await act(async () => { approved?.(); });
  expect(screen.queryByLabelText('Cancel') === null).toBe(true);
  expect(screen.queryByLabelText('Confirmation code 0 1 2 3 4 5')).toBeNull();
  expect(screen.getByText('Connecting to Suite…')).toBeOnTheScreen();
});

test('send, switch, new chat, real task and mission details, display options and unlink', async () => {
  const { link } = await mount(snapshot);
  expect(screen.getByText('From desktop')).toBeOnTheScreen();
  expect(screen.getByText('Chat only')).toBeOnTheScreen();
  await fireEvent.changeText(screen.getByLabelText('Message'), 'Hello');
  await press('Send message');
  expect(link.request).toHaveBeenCalledWith('send', { id: 4, version: 8, text: 'Hello' });
  await visit('History');
  await press('Open Second');
  expect(link.request).toHaveBeenCalledWith('select', { id: 4, version: 8, target: 9 });
  await visit('History');
  await press('New chat');
  expect(link.request).toHaveBeenCalledWith('new', { id: 4, version: 8 });
  await visit('Agents');
  expect(screen.getByText('Verified item')).toBeOnTheScreen();
  await visit('Mission');
  expect(screen.getByText('Next item')).toBeOnTheScreen();
  expect(screen.getByText('Current phase')).toBeOnTheScreen();
  await visit('Settings');
  expect(screen.getByText(/reconnects automatically/)).toBeOnTheScreen();
  expect(screen.getByText('Test provider')).toBeOnTheScreen();
  expect(screen.getByText('Test model')).toBeOnTheScreen();
  expect(screen.getByText('Test provider')).toHaveStyle({ color: '#eceef4' });
  await fireEvent(screen.getByLabelText('Dark mode'), 'valueChange', false);
  expect(screen.getByText('Test provider')).toHaveStyle({ color: '#212332' });
  await press('Open navigation');
  expect(screen.getByText('Settings')).toHaveStyle({ color: '#4642b3' });
  await chooseSection('Settings');
  await press('Unlink phone');
  expect(link.unlink).not.toHaveBeenCalled();
  await press('Confirm unlink');
  expect(link.unlink).toHaveBeenCalledTimes(1);
  expect(screen.getByLabelText('Scan QR code')).toBeOnTheScreen();
});

const windows = [1, 2].map(slot => ({ project: snapshot.project, slot, id: String(slot).repeat(32) }));
const workspace = { ...snapshot, windows, window: windows[1].id, workers: [],
  work: { canPrompt: true, canStart: true, promptReason: '', startReason: '' } };

test('reopening a single window retires the composer even for the same chat number', async () => {
  const single = { ...snapshot, work: workspace.work, draftScope: 'a'.repeat(32) };
  const { phone, link } = await mount(single);
  const input = screen.getByLabelText('Message');
  await fireEvent.changeText(input, 'Only for the original chat');
  const held = screen.getByLabelText('Send project prompt');
  await act(async () => phone.poll());
  expect(input).toBeOnTheScreen();
  expect(input.props.value).toBe('Only for the original chat');
  link.request.mockResolvedValueOnce({ ...single, draftScope: 'b'.repeat(32) });
  await act(async () => phone.poll());
  expect(input).not.toBeOnTheScreen();
  expect(screen.getByLabelText('Message').props.value).toBe('');
  expect(held).not.toBeOnTheScreen();
  expect(screen.getByLabelText('Send project prompt')).toBeDisabled();
  expect(link.request.mock.calls).toEqual([['state'], ['state']]);
});

test('open windows retire controls but keep project prompts for matching authorized chats', async () => {
  const { phone, link } = await mount(workspace);
  const control = jest.spyOn(phone, 'act').mockResolvedValue(true);
  phone.switchWindow = jest.fn(async () => { await phone.poll(); return true; });
  const first = { ...workspace, window: windows[0].id, slot: 1 };
  link.request.mockResolvedValueOnce(first);
  await fireEvent.changeText(screen.getByLabelText('Message'), 'A draft');
  const held = screen.getByLabelText('Send project prompt');
  await press('Open navigation');
  expect(screen.getByRole('button', { name: 'Test workspace · Window 2', selected: true })).toBeDisabled();
  expect(phone.switchWindow).not.toHaveBeenCalled();
  await press('Test workspace · Window 1');
  expect(phone.switchWindow).toHaveBeenCalledWith(windows[0]);
  expect(held).not.toBeOnTheScreen();
  expect(screen.getByText('Test workspace · Window 1')).toBeOnTheScreen();
  expect(screen.getByLabelText('Send project prompt')).toBeDisabled();
  expect(control).not.toHaveBeenCalled();
  await fireEvent.changeText(screen.getByLabelText('Message'), 'Run tests');
  expect(screen.getByLabelText('Message').props.value).toBe('Run tests');
  await press('Send project prompt');
  expect(control.mock.calls).toEqual([['work', first.chat]]);
});

test('every authorized prompt uses project tools without a mode picker, even after a revision or send', async () => {
  const { link, phone } = await mount(workspace);
  const type = text => fireEvent.changeText(screen.getByLabelText('Message'), text);
  expect(screen.queryByLabelText('Project work')).toBeNull();
  expect(screen.queryByLabelText('Chat only')).toBeNull();
  expect(screen.queryByLabelText('Send message')).toBeNull();
  await type('Run tests');
  const held = screen.getByLabelText('Send project prompt');
  const next = { ...workspace, chat: { ...workspace.chat, version: 9 } };
  link.request.mockResolvedValue(next);
  await act(async () => phone.poll());
  expect(held).not.toBeOnTheScreen();
  await press('Send project prompt');
  expect(screen.getByLabelText('Message').props.value).toBe('');
  await type('Explain');
  await press('Send project prompt');
  const base = { id: 4, version: 9, window: workspace.window };
  expect(link.request.mock.calls).toEqual([
    ['state', { window: workspace.window }], ['work', { ...base, text: 'Run tests' }], ['work', { ...base, text: 'Explain' }],
  ]);
});

test('project work refusal explains both actions without hiding the worker list', async () => {
  const work = { canStart: false, canPrompt: false, startReason: 'Another chain is active.', promptReason: 'Enable access in Suite.' };
  const workers = [{ id: 'd'.repeat(32), status: 'running', phase: 'Packaging', count: 2, done: 1, revision: 2, canStop: true }];
  const { link } = await mount({ ...workspace, work, workers });
  await fireEvent.changeText(screen.getByLabelText('Message'), 'Keep this draft');
  expect(screen.getByLabelText('Send project prompt')).toBeDisabled();
  expect(screen.queryByLabelText('Send message')).toBeNull();
  expect(screen.getByText(work.promptReason)).toBeOnTheScreen();
  await visit('Workers');
  expect(screen.getByLabelText('New worker')).toBeDisabled();
  expect(screen.getByText(work.startReason)).toBeOnTheScreen();
  expect(screen.getByText('Packaging')).toBeOnTheScreen();
  expect(screen.getByLabelText('Stop chain')).toBeEnabled();
  expect(link.request).not.toHaveBeenCalled();
});

test('worker launch reviews exact stages and route again after a revision; queue is a separate choice', async () => {
  const { phone, link } = await mount(workspace);
  const control = jest.spyOn(phone, 'act');
  await visit('Workers');
  await press('New worker');
  const review = () => screen.getByLabelText('Review launch');
  expect(review()).toBeDisabled();
  await fireEvent.changeText(screen.getByLabelText('Stage 1'), '🍏'.repeat(4001));
  expect(review()).toBeDisabled();
  await fireEvent.changeText(screen.getByLabelText('Stage 1'), '🍏'.repeat(4000));
  expect(review()).toBeEnabled();
  await fireEvent.changeText(screen.getByLabelText('Stage 1'), 'Inspect');
  await press('Add stage');
  expect(review()).toBeDisabled();
  await fireEvent.changeText(screen.getByLabelText('Stage 2'), 'Fix');
  await press('Review launch');
  for (const text of ['Inspect', 'Fix', 'First', 'Test model', 'Test provider', /model charges/, /commands/]) {
    expect(screen.getByText(text)).toBeOnTheScreen();
  }
  const held = screen.getByLabelText('Confirm start');
  const chat = { ...workspace.chat, version: 9, model: 'Different' };
  link.request.mockResolvedValue({ ...workspace, chat });
  await act(async () => phone.poll());
  expect(held).not.toBeOnTheScreen();
  expect(screen.queryByLabelText('Confirm start')).toBeNull();
  expect(screen.getByLabelText('Stage 2').props.value).toBe('Fix');
  await press('Review launch');
  expect(screen.getByText('Different')).toBeOnTheScreen();
  expect(control).not.toHaveBeenCalled();
  await press('Confirm start');
  expect(control.mock.calls).toEqual([['workerStart', chat, ['Inspect', 'Fix']]]);
  expect(phone.read().workerDraft).toBeNull();
  await press('New worker');
  await press('Project queue');
  await press('Review launch');
  expect(screen.getByText(/queue.mjs/)).toBeOnTheScreen();
  expect(control).toHaveBeenCalledTimes(1);
  await press('Confirm start');
  expect(control.mock.calls[1]).toEqual(['workerQueue', chat]);
  expect(phone.read().workerDraft).toBeNull();
  const base = { id: chat.id, version: chat.version, window: workspace.window };
  expect(link.request.mock.calls).toEqual([
    ['state', { window: workspace.window }], ['workerStart', { ...base, steps: ['Inspect', 'Fix'] }], ['workerQueue', base],
  ]);
});

const field = name => within(screen.getByText(name).parent);

test('worker drafts survive navigation, pause and temporary refusal without restoring confirmation', async () => {
  const single = { ...snapshot, work: workspace.work, workers: [] };
  const { phone, link } = await mount(single);
  const steps = ['Trace the failure', 'Verify the fix'];
  await visit('Workers');
  await press('New worker');
  await fireEvent.changeText(screen.getByLabelText('Stage 1'), steps[0]);
  await press('Add stage');
  await fireEvent.changeText(screen.getByLabelText('Stage 2'), steps[1]);
  await press('Review launch');
  await visit('Tasks');
  await visit('Workers');
  expect(screen.queryByLabelText('Confirm start')).toBeNull();
  expect(screen.getByLabelText('Stage 2').props.value).toBe(steps[1]);
  await press('Project queue');
  await press('Review launch');
  expect(field('Project').getByText('Test workspace · Window 2')).toBeOnTheScreen();
  await act(async () => phone.pause());
  expect(screen.queryByText(/queue.mjs/)).toBeNull();
  await act(async () => phone.resume());
  await visit('Workers');
  expect(screen.queryByLabelText('Confirm start')).toBeNull();
  expect(screen.getByRole('button', { name: 'Project queue', selected: true })).toBeEnabled();
  expect(phone.read().workerDraft).toEqual({ steps, queue: true });
  await press('Review launch');
  await press('Confirm start');
  await press('Custom stages');
  const refusal = Object.assign(new Error('Finish the desktop action.'), { code: 'desktop' });
  link.request.mockRejectedValueOnce(refusal);
  await act(async () => phone.poll());
  expect(screen.getByText(refusal.message)).toBeOnTheScreen();
  expect(screen.getByLabelText('Stage 1').props.value).toBe(steps[0]);
  await press('Review launch');
  link.request.mockResolvedValueOnce({ ...single, work: { ...single.work, canStart: false, startReason: 'Chain is busy.' } });
  await act(async () => phone.poll());
  expect(screen.getByLabelText('Review launch')).toBeDisabled();
  await act(async () => phone.poll());
  await press('Review launch');
  link.request.mockRejectedValueOnce(refusal);
  await press('Confirm start');
  expect(screen.getByRole('alert')).toHaveTextContent(/unconfirmed.*Workers.*Finish the desktop action\./);
  expect(screen.queryByLabelText('Confirm start')).toBeNull();
  steps.forEach((text, i) => expect(screen.getByLabelText(`Stage ${i + 1}`).props.value).toBe(text));
  expect(phone.hasDrafts()).toBe(true);
  await press('Cancel');
  expect(phone.read().workerDraft).toBeNull();
  expect(phone.hasDrafts()).toBe(false);
  expect(screen.getByLabelText('New worker')).toBeEnabled();
  expect(link.request.mock.calls.map(([name]) => name)).toEqual(['workerQueue', 'state', 'state', 'state', 'workerStart']);
});

test('worker review uses the drawer’s distinguishing window label and expires on label or draft changes', async () => {
  const twin = { ...windows[1], id: workspace.window.slice(0, -1) + '1' };
  const twins = { ...workspace, windows: [twin, windows[1]] };
  const label = `Test workspace · Window 2 · ${workspace.window}`;
  const { phone, link } = await mount(twins);
  expect(screen.getByText(label)).toBeOnTheScreen();
  await press('Open navigation');
  expect(screen.getByRole('button', { name: label, selected: true })).toBeDisabled();
  await chooseSection('Settings');
  expect(field('Workspace').getByText(label)).toBeOnTheScreen();
  await visit('Workers');
  await press('New worker');
  await fireEvent.changeText(screen.getByLabelText('Stage 1'), 'Inspect');
  await press('Review launch');
  expect(field('Project').getByText(label)).toBeOnTheScreen();
  const confirm = screen.getByLabelText('Confirm start');
  link.request.mockResolvedValueOnce(workspace);
  await act(async () => phone.poll());
  expect(confirm).not.toBeOnTheScreen();
  const review = screen.getByLabelText('Review launch');
  await act(async () => phone.poll());
  expect(review).not.toBeOnTheScreen();
  expect(screen.queryByLabelText('Confirm start')).toBeNull();
  await press('Review launch');
  await act(async () => phone.editWorker(phone.read().data.chat, { steps: ['Revised'], queue: false }));
  expect(screen.queryByLabelText('Confirm start')).toBeNull();
  expect(screen.getByLabelText('Stage 1').props.value).toBe('Revised');
  await press('Review launch');
  link.request.mockResolvedValueOnce({ ...twins, chat: { ...twins.chat, id: 9 } });
  await act(async () => phone.poll());
  expect(screen.getByLabelText('New worker')).toBeEnabled();
  await act(async () => phone.poll());
  expect(screen.getByLabelText('Stage 1').props.value).toBe('Revised');
  expect(screen.queryByLabelText('Confirm start')).toBeNull();
  expect(link.request.mock.calls.map(([name]) => name)).toEqual(['state', 'state', 'state', 'state']);
});

test('Settings only reveals unavailable drafts on request and discards exactly the reviewed list', async () => {
  const third = { ...windows[0], slot: 3, id: '3'.repeat(32) };
  const all = { ...workspace, windows: [...windows, third] };
  const { phone, link } = await mount(all);
  const select = async row => {
    link.request.mockResolvedValueOnce({ ...all, window: row.id, slot: row.slot });
    await act(async () => phone.switchWindow(row));
  };
  const available = async windows => {
    link.request.mockResolvedValueOnce({ ...all, windows });
    await act(async () => phone.poll());
  };
  const message = 'Unsent private message', stage = 'Unsent private stage';
  await select(windows[0]);
  await fireEvent.changeText(screen.getByLabelText('Message'), message);
  await select(third);
  await visit('Workers');
  await press('New worker');
  await fireEvent.changeText(screen.getByLabelText('Stage 1'), stage);
  await select(windows[1]);
  expect(screen.getByLabelText('Message').props.value).toBe('');
  await visit('Workers');
  expect(screen.getByLabelText('New worker')).toBeEnabled();
  await visit('Settings');
  expect(screen.queryByLabelText('Review unavailable drafts')).toBeNull();
  await available([windows[1], third]);
  expect(screen.queryByText(message, { includeHiddenElements: true })).toBeNull();
  await press('Review unavailable drafts');
  expect(screen.getByText(message)).toHaveProp('selectable', true);
  await press('Discard unavailable drafts');
  await press('Keep drafts');
  expect(phone.read().unavailableDrafts).toHaveLength(1);
  await press('Discard unavailable drafts');
  const held = screen.getByLabelText('Confirm discard');
  await available(windows); // Same count, but now the worker draft is inaccessible instead.
  expect(held).not.toBeOnTheScreen();
  expect(screen.queryByText(new RegExp(stage), { includeHiddenElements: true })).toBeNull();
  await available([windows[1]]);
  await press('Review unavailable drafts');
  const drafts = phone.read().unavailableDrafts;
  expect(drafts).toHaveLength(2);
  expect(drafts.some(draft => draft.text.includes(stage))).toBe(true);
  for (const { label, text } of drafts) {
    expect(screen.getByText(label)).toBeOnTheScreen();
    expect(screen.getByText(text)).toHaveProp('selectable', true);
  }
  await press('Discard unavailable drafts');
  await available([windows[1]]);
  await press('Confirm discard');
  expect(phone.hasDrafts()).toBe(false);
  expect(screen.queryByLabelText('Review unavailable drafts')).toBeNull();
  expect(link.request.mock.calls.every(([name]) => name === 'state')).toBe(true);
});

test('Workers hides the v1 reservation count until the saved queue has assignments', async () => {
  const row = { id: 'a'.repeat(32), revision: 1, status: 'running', phase: '', done: 0, count: 1,
    canStop: true, canPause: false, canResume: false };
  const queue = { ...row, queueUnselected: true };
  const data = { ...snapshot, workerTitles: false, workers: [queue] };
  const { phone, link } = await mount(data);
  await visit('Workers');
  expect(screen.getByText(/Reading saved queue/)).toBeOnTheScreen();
  expect(screen.getByLabelText('Stop chain')).toBeEnabled();
  expect(screen.queryByText(/Stage 1 of 1|0 of 1 complete|Single worker|No checklist/)).toBeNull();
  expect(screen.queryByLabelText('Stages completed')).toBeNull();
  link.request.mockResolvedValueOnce({ ...data, workers: [{ ...queue, status: 'failed', canStop: false }] });
  await act(async () => phone.poll());
  expect(screen.getByText('No assignments selected')).toBeOnTheScreen();
  expect(screen.queryByLabelText('Stages completed')).toBeNull();
  link.request.mockResolvedValueOnce({ ...data, workers: [{ ...row, id: 'b'.repeat(32) }] });
  await act(async () => phone.poll());
  expect(screen.getByText('Stage 1 of 1')).toBeOnTheScreen();
  expect(screen.getByText('0 of 1 complete')).toBeOnTheScreen();
});

test('Workers shows purpose and live stage progress, drops the current task and retires titles on revoke', async () => {
  const run = { id: 'a'.repeat(32), status: 'running', done: 1, count: 4, phase: 'Read a file…',
    revision: 5, canStop: true, canPause: true, canResume: false };
  const titles = { title: 'Prepare release', stageTitle: 'Check packaging' };
  const counts = { done: 2, total: 5, live: true };
  const data = { ...workspace, workerTitles: true,
    workers: [{ ...run, ...titles, checklist: { ...counts, current: 'Inspect assets' } }] };
  const { phone, link } = await mount(data);
  const show = async (workerTitles, changes) => {
    link.request.mockResolvedValueOnce({ ...data, workerTitles, workers: [{ ...run, ...changes }] });
    await act(async () => phone.poll());
  };
  await visit('Workers');
  for (const label of ['Prepare release', 'Check packaging', 'Stage 2 of 4', '1 of 4 complete',
    'Checklist · 2 of 5', 'Inspect assets', run.phase]) expect(screen.getByText(label)).toBeOnTheScreen();
  await show(true, { ...titles, status: 'gate', phase: '', checklist: { ...counts, done: 5, live: false } });
  expect(screen.getByText('Waiting for gate')).toBeOnTheScreen();
  expect(screen.getByText('Last checklist · 5 of 5')).toBeOnTheScreen();
  expect(screen.getByText('1 of 4 complete')).toBeOnTheScreen();
  expect(screen.queryByText('Inspect assets')).toBeNull();
  await show(false, { status: 'paused', phase: '' });
  expect(screen.getByText('Next · Stage 2 of 4')).toBeOnTheScreen();
  expect(screen.getByText(/Share worker titles/)).toBeOnTheScreen();
  for (const label of Object.values(titles)) expect(screen.queryByText(label, { includeHiddenElements: true })).toBeNull();
  await show(undefined, { status: 'failed', phase: '' });
  expect(screen.getByText('Failed')).toBeOnTheScreen();
  expect(screen.getByText(/Check Workers on your computer/)).toBeOnTheScreen();
  expect(screen.queryByText(/Checklist ·/)).toBeNull();
  expect(link.request.mock.calls.every(([name]) => name === 'state')).toBe(true);
});

test('Workers only controls the chosen run and resets confirmation on a changed revision', async () => {
  const run = { id: 'a'.repeat(32), status: 'running', done: 1, count: 4, phase: 'Checking the build',
    revision: 5, canStop: true, canPause: true, canResume: false };
  const finished = { ...run, id: 'b'.repeat(32), status: 'done', done: 4, canStop: false, canPause: false, phase: '' };
  const { phone, link } = await mount({ ...snapshot, workers: [run, finished] });
  const control = jest.spyOn(phone, 'act').mockResolvedValue(true);
  const show = async row => {
    link.request.mockResolvedValueOnce({ ...snapshot, workers: [row, finished] });
    await act(async () => phone.poll());
  };
  await visit('Workers');
  expect(screen.getByText(run.phase)).toBeOnTheScreen();
  expect(screen.getByText('1 of 4 complete')).toBeOnTheScreen();
  expect(screen.queryByLabelText('Resume')).toBeNull();
  await press('Stop chain');
  expect(screen.getByText(run.id)).toBeOnTheScreen();
  await press('Cancel');
  await press('Stop chain');
  const confirm = screen.getByLabelText('Confirm stop');
  const next = { ...run, revision: 6 };
  await show(next);
  expect(confirm).not.toBeOnTheScreen();
  expect(screen.queryByLabelText('Confirm stop')).toBeNull();
  expect(control).not.toHaveBeenCalled();
  await press('Pause after stage');
  const paused = { ...next, revision: 7, status: 'paused', canPause: false, canResume: true };
  await show(paused);
  expect(screen.getByText(/model charges/)).toBeOnTheScreen();
  await press('Resume');
  const gate = { ...paused, revision: 8, status: 'gate' };
  await show(gate);
  await press('Recheck gate');
  await press('Stop chain');
  await press('Confirm stop');
  expect(control.mock.calls).toEqual([
    ['workerPause', snapshot.chat, next], ['workerResume', snapshot.chat, paused],
    ['workerResume', snapshot.chat, gate], ['workerStop', snapshot.chat, gate],
  ]);
});

test('Tasks keeps the live checklist separate from bounded saved progress and older desktops', async () => {
  const tasks = { count: 70, done: 11, items: [{ text: 'Saved item', status: 'pending' }] };
  const { phone, link } = await mount({ ...snapshot, tasks });
  await visit('Tasks');
  for (const label of ['Verified item', '1 of 1 complete', 'Saved item', '11 of 70 complete', /Showing 1 of 70/]) {
    expect(screen.getByText(label)).toBeOnTheScreen();
  }
  link.request.mockResolvedValueOnce(snapshot);
  await act(async () => phone.poll());
  expect(screen.getByText(/Update Suite.*pair again/)).toBeOnTheScreen();
  expect(screen.getByText('Verified item')).toBeOnTheScreen();
  expect(screen.queryByText('Saved item')).toBeNull();
  await visit('Workers');
  expect(screen.getByText(/Update Suite.*pair again/)).toBeOnTheScreen();
  link.request.mockResolvedValueOnce({ ...snapshot, workers: null, tasks: null });
  await act(async () => phone.poll());
  expect(screen.getByText(/unavailable/i)).toBeOnTheScreen();
  await visit('Tasks');
  expect(screen.getByText(/unavailable/i)).toBeOnTheScreen();
});

test('Chat renders selectable Markdown only for replies, with inert references and scrollable code and tables', async () => {
  const open = jest.spyOn(Linking, 'openURL');
  const code = '  const  message = "**literal**";\n\tprint(message);';
  const text = ['## Trail report', 'A **bold** and *quiet* `note`.', '- Supplies\n- [x] Water\n- [ ] Food',
    '3. Start\n4. Finish', '> Keep left', '```js\n' + code + '\n```', '| Waypoint | Miles |\n| --- | ---: |\n| Creek | 5 |',
    '[Map](https://example.org/map) [blocked](javascript:alert(1)) ![ridge](https://image.invalid/track)',
    '<script>notMarkup()</script>'].join('\n\n');
  const messages = [{ who: 'system', text: '## System' }, { who: 'user', text: '**Raw draft**' }, { who: 'hermes', text }];
  const { link } = await mount({ ...snapshot, chat: { ...snapshot.chat, messages } });
  expect(screen.getByText('## System')).toBeOnTheScreen();
  expect(screen.getByText('**Raw draft**')).toBeOnTheScreen();
  expect(screen.getByRole('header', { name: 'Trail report' })).toHaveProp('selectable', true);
  expect(screen.getByText('bold')).toHaveStyle({ fontWeight: '700' });
  expect(screen.getByText('quiet')).toHaveStyle({ fontStyle: 'italic' });
  expect(screen.getByText('note')).toHaveStyle({ fontFamily: Platform.OS === 'ios' ? 'Menlo' : 'monospace' });
  for (const value of ['•', 'Supplies', '3.', 'Start', '4.', 'Finish', 'Water', 'Food', 'Keep left', '<script>notMarkup()</script>']) {
    expect(screen.getByText(value)).toBeOnTheScreen();
  }
  expect(screen.getByLabelText('Checked')).toBeOnTheScreen();
  expect(screen.getByLabelText('Unchecked')).toBeOnTheScreen();
  const block = screen.getByLabelText('Code block');
  expect(block).toHaveProp('horizontal', true);
  expect(within(block).getByText(code, { normalizer: value => value })).toHaveProp('selectable', true);
  const table = screen.getByLabelText('Table');
  expect(table).toHaveProp('horizontal', true);
  expect(within(table).getByRole('header', { name: 'Waypoint' })).toBeOnTheScreen();
  expect(within(table).getByText('Creek')).toBeOnTheScreen();
  expect(screen.queryByRole('link')).toBeNull();
  expect(screen.queryByRole('image')).toBeNull();
  await fireEvent.press(screen.getByText(/Map \(https:\/\/example.org\/map\) blocked .*ridge/));
  expect(open).not.toHaveBeenCalled();
  expect(link.request).not.toHaveBeenCalled();
  await visit('Settings');
  await fireEvent(screen.getByLabelText('Dark mode'), 'valueChange', false);
  await fireEvent(screen.getByLabelText('Larger messages'), 'valueChange', true);
  await visit('Chat');
  expect(screen.getByText('Keep left')).toHaveStyle({ fontSize: 19, color: '#212332' });
});

test('the inverted transcript follows arrivals and resizing unless reading earlier messages', async () => {
  const scroll = jest.spyOn(FlatList.prototype, 'scrollToOffset');
  const { phone, link } = await mount(snapshot);
  const receive = async text => {
    const messages = [...snapshot.chat.messages, { who: 'hermes', text }];
    link.request.mockResolvedValueOnce({ ...snapshot, chat: { ...snapshot.chat, messages } });
    await act(async () => phone.poll());
  };
  scroll.mockClear();
  await receive('New reply');
  expect(scroll).toHaveBeenCalledWith({ offset: 0, animated: false });
  const log = screen.getByLabelText('Conversation');
  scroll.mockClear();
  await fireEvent(log, 'contentSizeChange', 390, 1200);
  expect(scroll).toHaveBeenCalledWith({ offset: 0, animated: false });
  scroll.mockClear();
  await fireEvent(log, 'layout', { nativeEvent: { layout: { width: 390, height: 330 } } });
  expect(scroll).toHaveBeenCalledWith({ offset: 0, animated: false });
  await fireEvent.scroll(log, { nativeEvent: { contentOffset: { x: 0, y: 85 },
    layoutMeasurement: { width: 390, height: 330 }, contentSize: { width: 390, height: 1200 } } });
  scroll.mockClear();
  await receive('## New reply grows\n\n```js\n  stillTyping()');
  expect(screen.getByRole('header', { name: 'New reply grows' })).toBeOnTheScreen();
  await fireEvent(log, 'contentSizeChange', 390, 1500);
  expect(scroll).not.toHaveBeenCalled();
  await press('Latest message');
  expect(scroll).toHaveBeenCalled();
  scroll.mockClear();
  await receive('New reply grows again');
  expect(scroll).toHaveBeenCalledWith({ offset: 0, animated: false });
});

test('a held Stop does not transfer to the next busy turn in the same chat', async () => {
  const busy = { ...snapshot.chat, busy: true, canStop: true, canSend: false };
  const { phone } = await mount({ ...snapshot, chat: busy },
    { request: jest.fn(async () => ({ ...snapshot, chat: { ...busy, version: 9 } })) });
  const stop = screen.getByLabelText('Stop turn');
  await act(async () => phone.poll());
  expect(stop).not.toBeOnTheScreen();
  expect(screen.getByLabelText('Stop turn')).toBeEnabled();
});

test('a poll replaces the Stop control rather than converting an active press to Send', async () => {
  const { phone, link } = await mount({ ...snapshot, chat: { ...snapshot.chat, busy: true, canStop: true, canSend: false } },
    { request: jest.fn(async () => snapshot) });
  await fireEvent.changeText(screen.getByLabelText('Message'), 'Unsent draft');
  const stop = screen.getByLabelText('Stop turn');
  await act(async () => phone.poll());
  expect(stop).not.toBeOnTheScreen();
  expect(screen.getByLabelText('Send message')).toBeEnabled();
  expect(link.request).toHaveBeenCalledTimes(1);
  expect(phone.read().draft).toBe('Unsent draft');
});

test('busy chat offers stop; no sensitive content survives screen pause', async () => {
  const { phone, link } = await mount({ ...snapshot, chat: { ...snapshot.chat, busy: true, canStop: true, canSend: false } });
  expect(screen.queryByLabelText('Send message')).toBeNull();
  await press('Stop turn');
  expect(link.request).toHaveBeenCalledWith('stop', { id: 4, version: 8 });
  await press('Open navigation');
  expect(screen.getByRole('button', { name: 'Agents', busy: true })).toBeOnTheScreen();
  await act(async () => phone.pause());
  expect(screen.queryByText('From desktop', { includeHiddenElements: true })).toBeNull();
  expect(screen.queryAllByText(/Test workspace/, { includeHiddenElements: true })).toHaveLength(0);
  expect(screen.queryByLabelText('Close navigation', { includeHiddenElements: true })).toBeNull();
  await act(async () => phone.resume());
  expect(screen.getByLabelText('Open navigation')).toBeOnTheScreen();
});
