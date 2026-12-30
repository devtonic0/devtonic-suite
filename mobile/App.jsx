import React, { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { ActivityIndicator, BackHandler, Linking, ScrollView, StatusBar, StyleSheet, Text, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { Camera, CameraView } from 'expo-camera';
import Monitor from 'lucide-react-native/icons/monitor';
import Smartphone from 'lucide-react-native/icons/smartphone';
import ScanQrCode from 'lucide-react-native/icons/scan-qr-code';
import Lock from 'lucide-react-native/icons/lock-keyhole';
import WifiOff from 'lucide-react-native/icons/wifi-off';
import Refresh from 'lucide-react-native/icons/refresh-cw';
import { Button, Card, Detail, Heading, Mark, Notice, Palette, UnlinkButton, common as c, dark, light, mono, useColors } from './ui';
import { Workspace } from './Workspace';

function Devices() {
  const p = useColors();
  return <View style={s.devices} accessible={false} accessibilityElementsHidden importantForAccessibility="no-hide-descendants">
    <View style={[s.device, { backgroundColor: p.raised, borderColor: p.edge }]}><Monitor color={p.fg} size={43} strokeWidth={1.4}/></View>
    <View style={[s.wire, { backgroundColor: p.accent }]}/>
    <View style={[s.seal, { backgroundColor: p.tint, borderColor: p.accent }]}><Lock color={p.ink} size={18}/></View>
    <View style={[s.wire, { backgroundColor: p.accent }]}/>
    <View style={[s.device, { backgroundColor: p.raised, borderColor: p.edge }]}><Smartphone color={p.fg} size={39} strokeWidth={1.4}/></View>
  </View>;
}

function Step({ number, children }) {
  const p = useColors();
  return <View style={c.row}>
    <View style={[s.step, { backgroundColor: p.tint }]}><Text style={{ color: p.ink, fontWeight: '600' }}>{number}</Text></View>
    <Detail style={[c.flex, { color: p.fg }]}>{children}</Detail>
  </View>;
}

function Invitation({ phone, state }) {
  const p = useColors();
  const [now, setNow] = useState(() => Math.floor(Date.now() / 1000));
  useEffect(() => {
    const timer = setInterval(() => setNow(Math.floor(Date.now() / 1000)), 1000);
    return () => clearInterval(timer);
  }, []);
  const reviewing = state.status === 'review';
  const expired = now >= state.expires;
  return <>
    <Text style={[s.headline, { color: p.fg }]}>{reviewing ? 'Check the relay' : 'Compare the code'}</Text>
    <Detail style={c.body}>{reviewing ? 'Connect only if you recognize this relay and it matches the one in Suite.' :
      'Approve on your computer only if all six digits match. Otherwise, cancel on both devices.'}</Detail>
    <Card>
      <Text style={[c.label, { color: p.dim }]}>Relay host</Text>
      <Text style={{ color: p.ink, fontSize: 17, fontFamily: mono }}>{state.host}</Text>
      {state.code ? <Text accessibilityLabel={'Confirmation code ' + state.code.split('').join(' ')}
        adjustsFontSizeToFit numberOfLines={1} style={[s.code, { color: p.fg }]}>{state.code.slice(0, 3)} {state.code.slice(3)}</Text> :
        !reviewing && <ActivityIndicator color={p.accent}/>}
      <Detail>{expired ? 'Invitation expired. Scan a new QR code.' : `Invitation expires in ${state.expires - now}s`}</Detail>
    </Card>
    {reviewing && <Button primary title="Connect to relay" disabled={expired} onPress={() => { phone.confirm(); }}/>}
    <Button title="Cancel" onPress={phone.cancel}/>
  </>;
}

function Connect({ phone, state, scanner, setScanner, error, scan }) {
  const p = useColors();
  const consumed = useRef(false);
  const welcome = state.status === 'welcome';
  useEffect(() => {
    const back = BackHandler.addEventListener('hardwareBackPress', () => {
      if (scanner) setScanner(false);
      else if (['review', 'pairing'].includes(state.status)) phone.cancel();
      else return false;
      return true;
    });
    return () => back.remove();
  }, [phone, state.status, scanner, setScanner]);
  useEffect(() => { consumed.current = false; }, [scanner]);
  return <ScrollView contentContainerStyle={s.intro}>
    <View style={c.row}><Mark size={25}/><Text style={[c.heading, { color: p.fg }]}>Devtonic</Text>
      <Text style={[c.label, { color: p.dim, marginLeft: 'auto' }]}>Companion</Text></View>
    <View style={{ flexGrow: 1, justifyContent: 'center', gap: 16, paddingVertical: 24 }}>
      {state.status === 'offline' ? <>
        <WifiOff color={p.amber} size={46}/>
        <Text style={[s.headline, { color: p.fg }]}>Out of reach</Text>
        <Detail style={c.body}>{state.notice}</Detail>
        <Button title={state.retrying ? 'Reconnecting…' : 'Retry now'} primary icon={Refresh} disabled={state.retrying} onPress={phone.resume}/>
        <UnlinkButton phone={phone}/>
      </> : welcome && scanner ? <>
        <Heading>Scan the code in Suite</Heading>
        <View style={[s.camera, { borderColor: p.accent }]}>
          <CameraView testID="scanner" style={StyleSheet.absoluteFill} facing="back" barcodeScannerSettings={{ barcodeTypes: ['qr'] }}
            onMountError={() => setScanner(false, 'Camera unavailable. Check your camera permissions and try again.')}
            onBarcodeScanned={({ data }) => {
              if (consumed.current) return;
              consumed.current = true;
              setScanner(false);
              phone.review(data);
            }}/>
        </View>
        <Detail>Center the private QR code in the frame. No photo is saved.</Detail>
        <Button title="Cancel" onPress={() => setScanner(false)}/>
      </> : welcome ? <>
        <Devices/>
        <View style={{ gap: 8 }}>
          <Text accessibilityRole="header" style={[s.headline, { color: p.fg }]}>Link your computer</Text>
          <Detail style={c.body}>Follow open windows, chat and manage workers. Enable project work on your computer only if you want this phone to use its tools.</Detail>
        </View>
        <Card>
          <Step number="1">In Suite, open a saved workspace and go to Settings → Mobile companion.</Step>
          <Step number="2">Choose Link a phone and enter your secure relay address.</Step>
          <Step number="3">Scan the code and compare all six digits before approving on your computer.</Step>
        </Card>
        <Detail>This phone stays linked until you unlink it in Settings.</Detail>
        <Notice message={error || state.notice}/>
        <Button primary title="Scan QR code" icon={ScanQrCode} onPress={scan}/>
        {error && <Button title="Open phone settings" onPress={() => Linking.openSettings().catch(() => {})}/>}
      </> : <Invitation phone={phone} state={state}/>}
    </View>
    <View style={[c.row, { justifyContent: 'center' }]}><Lock size={15} color={p.dim}/><Detail>End-to-end encrypted</Detail></View>
  </ScrollView>;
}

export function Companion({ phone }) {
  const state = useSyncExternalStore(phone.subscribe, phone.read);
  const [options, setOptions] = useState({ dark: true, large: false });
  const [scanner, setScanning] = useState(false);
  const [error, setError] = useState('');
  const asking = useRef(false);
  function setScanner(open, message = '') { setScanning(open); setError(message); }
  async function scan() {
    if (asking.current) return;
    asking.current = true;
    phone.dismiss();
    try {
      const { granted } = await Camera.requestCameraPermissionsAsync();
      setScanner(granted, granted ? '' : 'Allow camera access in phone settings to scan your computer’s QR code.');
    } catch { setScanner(false, 'Camera unavailable. Check camera access in phone settings.'); }
    finally { asking.current = false; }
  }
  useEffect(() => {
    if (state.status === 'paused') setScanner(false);
  }, [state.status]);
  const p = options.dark ? dark : light;
  if (state.status === 'paused') return <View style={[c.flex, { backgroundColor: dark.bg }]}/>;
  return <Palette.Provider value={p}>
    <StatusBar barStyle={options.dark ? 'light-content' : 'dark-content'}/>
    <SafeAreaView style={[c.flex, { backgroundColor: p.bg }]}>
      {state.status === 'online' ? <Workspace key={state.data.window ?? state.data.draftScope} {...{ phone, state, options, setOptions }}/> :
        ['connecting', 'unlinking'].includes(state.status) ? <View style={[c.flex, { gap: 16, justifyContent: 'center', alignItems: 'center' }]}>
          <Mark size={42}/><ActivityIndicator color={p.accent}/>
          <Detail>{state.status === 'connecting' ? 'Connecting to Suite…' : 'Removing link…'}</Detail>
        </View> : <Connect {...{ phone, state, scanner, setScanner, scan, error }}/>}
    </SafeAreaView>
  </Palette.Provider>;
}

const s = StyleSheet.create({
  intro: { flexGrow: 1, width: '100%', maxWidth: 520, alignSelf: 'center', padding: 24 },
  headline: { fontWeight: '700', fontSize: 33, letterSpacing: -1 },
  code: { textAlign: 'center', fontFamily: mono, fontSize: 42, fontWeight: '600', letterSpacing: 2, paddingVertical: 16 },
  devices: { flexDirection: 'row', alignItems: 'center', justifyContent: 'center', marginVertical: 12 },
  device: { width: 76, height: 76, borderRadius: 21, alignItems: 'center', justifyContent: 'center', borderWidth: 1 },
  step: { width: 28, height: 28, borderRadius: 14, alignItems: 'center', justifyContent: 'center' },
  seal: { width: 40, height: 40, borderRadius: 20, alignItems: 'center', justifyContent: 'center', borderWidth: 1 },
  wire: { height: 1, width: '10%' },
  camera: { width: '100%', aspectRatio: 1, borderRadius: 24, borderWidth: 2, overflow: 'hidden' },
});
