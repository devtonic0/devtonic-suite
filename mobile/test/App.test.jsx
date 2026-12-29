import React from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react-native';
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

test('a queued prompt explains why a new chat and composer cannot send', async () => {
  const { link } = await mount({ ...snapshot, chat: { ...snapshot.chat, queue: 1 } });
  await fireEvent.changeText(screen.getByLabelText('Message'), 'Keep this draft');
  expect(screen.getByLabelText('New chat')).toBeDisabled();
  expect(screen.getByLabelText('Send message')).toBeDisabled();
  expect(screen.getByText(/queued prompt/)).toBeOnTheScreen();
  await press('History');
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
  await press('History');
  await press('Open Second');
  expect(link.request).toHaveBeenCalledWith('select', { id: 4, version: 8, target: 9 });
  await press('History');
  await press('New chat');
  expect(link.request).toHaveBeenCalledWith('new', { id: 4, version: 8 });
  await press('Agents');
  expect(screen.getByText('Verified item')).toBeOnTheScreen();
  await press('Mission');
  expect(screen.getByText('Next item')).toBeOnTheScreen();
  expect(screen.getByText('Current phase')).toBeOnTheScreen();
  await press('Settings');
  expect(screen.getByText('Test provider')).toBeOnTheScreen();
  expect(screen.getByText('Test model')).toBeOnTheScreen();
  expect(screen.getByText('Test provider')).toHaveStyle({ color: '#eceef4' });
  await fireEvent(screen.getByLabelText('Dark mode'), 'valueChange', false);
  expect(screen.getByText('Test provider')).toHaveStyle({ color: '#212332' });
  await press('Unlink phone');
  expect(link.unlink).not.toHaveBeenCalled();
  await press('Confirm unlink');
  expect(link.unlink).toHaveBeenCalledTimes(1);
  expect(screen.getByLabelText('Scan QR code')).toBeOnTheScreen();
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
  await act(async () => phone.pause());
  expect(screen.queryByText('From desktop')).toBeNull();
  expect(screen.queryByText('Test workspace')).toBeNull();
});
