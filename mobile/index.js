import React, { useEffect, useState } from 'react';
import { AppState, Keyboard, Platform, Text, View } from 'react-native';
import { isRunningInExpoGo, registerRootComponent } from 'expo';
import { getRandomValues } from 'expo-crypto';
import * as SecureStore from 'expo-secure-store';
import * as Capture from 'expo-screen-capture';
import { SafeAreaProvider } from 'react-native-safe-area-context';
import { Companion } from './App';
import { createLink } from './link.mjs';
import { createSession } from './session.mjs';

const phone = createSession(createLink({
  WebSocket,
  randomBytes: n => getRandomValues(new Uint8Array(n)),
  storage: {
    getItemAsync: SecureStore.getItemAsync,
    deleteItemAsync: SecureStore.deleteItemAsync,
    setItemAsync: (key, value) => SecureStore.setItemAsync(key, value, {
      keychainAccessible: SecureStore.WHEN_UNLOCKED_THIS_DEVICE_ONLY,
    }),
  },
}));

function App() {
  const [blocked, setBlocked] = useState('');
  useEffect(() => {
    // Expo Go does not install our Android WebSocket policy.
    if (isRunningInExpoGo()) {
      setBlocked('Use a native Devtonic Suite build, not Expo Go.');
      return;
    }
    let mounted = true, ready = false, foreground = false, timer;
    function update(status) {
      const active = ready && status === 'active';
      if (active === foreground) return;
      foreground = active;
      clearInterval(timer);
      if (active) {
        phone.resume();
        timer = setInterval(phone.poll, 4000);
      } else {
        Keyboard.dismiss();
        phone.pause();
      }
    }
    const changes = AppState.addEventListener('change', update);
    const blur = Platform.OS === 'android' && AppState.addEventListener('blur', () => update('inactive'));
    const focus = Platform.OS === 'android' && AppState.addEventListener('focus', () => update(AppState.currentState));
    async function protect() {
      try {
        await Capture.preventScreenCaptureAsync();
        if (Platform.OS === 'ios') await Capture.enableAppSwitcherProtectionAsync(1);
        if (!mounted) return;
        ready = true;
        update(AppState.currentState);
      } catch {
        if (mounted) setBlocked('Screen privacy is unavailable. Restart the app to connect.');
      }
    }
    protect();
    return () => {
      mounted = false;
      changes.remove();
      if (blur) blur.remove();
      if (focus) focus.remove();
      update('background');
    };
  }, []);
  return <SafeAreaProvider>{blocked ?
    <View style={{ flex: 1, backgroundColor: '#101116', padding: 32, justifyContent: 'center' }}>
      <Text style={{ color: '#eceef4', fontSize: 17 }}>{blocked}</Text>
    </View> : <Companion phone={phone}/>}</SafeAreaProvider>;
}

registerRootComponent(App);
