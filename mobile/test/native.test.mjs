import assert from 'node:assert/strict';
import test from 'node:test';
import { createRequire } from 'node:module';
const require = createRequire(import.meta.url);

test('native Android disables OkHttp redirects before React starts; fail the build on template drift', () => {
  const { install } = require('../withRelayPolicy.cjs');
  const kotlin = 'override fun onCreate() {\n    super.onCreate()\n    loadReactNative(this)\n  }';
  const result = install(kotlin);
  assert.ok(result.includes('WebSocketModule.setCustomClientBuilder'));
  assert.ok(result.includes('followRedirects(false)') && result.includes('followSslRedirects(false)'));
  assert.ok(result.indexOf('followRedirects(false)') < result.indexOf('loadReactNative(this)'));
  assert.equal(install(result), result);
  assert.throws(() => install('unsupported'));
});

test('app config enables QR scanning and storage backup exclusion, not microphone capture', () => {
  const { expo } = require('../app.json');
  assert.ok(expo.plugins.includes('./withRelayPolicy.cjs'));
  const plugins = Object.fromEntries(expo.plugins.filter(Array.isArray));
  assert.equal(plugins['expo-camera'].recordAudioAndroid, false);
  assert.equal(plugins['expo-camera'].microphonePermission, false);
  assert.equal(plugins['expo-camera'].barcodeScannerEnabled, true);
  assert.equal(plugins['expo-secure-store'].configureAndroidBackup, true);
  assert.ok(expo.android.blockedPermissions.includes('android.permission.RECORD_AUDIO'));
});
