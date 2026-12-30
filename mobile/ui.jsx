import React, { createContext, useContext, useState } from 'react';
import { Platform, Pressable, StyleSheet, Text, View } from 'react-native';
import Svg, { Path } from 'react-native-svg';
import X from 'lucide-react-native/icons/x';
import Unlink from 'lucide-react-native/icons/unlink';

// Suite's workspace.css, adjusted only for native foreground contrast and touch targets.
export const dark = {
  bg: '#101116', panel: '#15171d', raised: '#191b22', line: '#292c35', edge: '#393e49',
  fg: '#eceef4', dim: '#a0a6b6', accent: '#a9afff', ink: '#c7caff', tint: '#8885ff22',
  onAccent: '#141431', green: '#34d399', red: '#ff9595', amber: '#fbbf24',
};
export const light = {
  bg: '#f2f3f7', panel: '#ffffff', raised: '#f7f8fb', line: '#e0e2ea', edge: '#ccd0dd',
  fg: '#212332', dim: '#61687a', accent: '#4b48c0', ink: '#4642b3', tint: '#5955e413',
  onAccent: '#ffffff', green: '#0d805b', red: '#bf3030', amber: '#935004',
};
export const Palette = createContext(dark);
export const useColors = () => useContext(Palette);
export const mono = Platform.OS === 'ios' ? 'Menlo' : 'monospace';
export const common = StyleSheet.create({
  flex: { flex: 1 }, row: { flexDirection: 'row', gap: 10, alignItems: 'center' },
  page: { width: '100%', maxWidth: 680, alignSelf: 'center', paddingHorizontal: 18, paddingTop: 16, paddingBottom: 32, gap: 14 },
  title: { fontSize: 28, fontWeight: '700', letterSpacing: -0.85 },
  heading: { fontSize: 18, fontWeight: '600', letterSpacing: -0.3 },
  body: { fontSize: 16, lineHeight: 23 }, small: { fontSize: 14, lineHeight: 20 },
  label: { fontSize: 11, letterSpacing: 1.25, fontWeight: '700', textTransform: 'uppercase' },
  card: { padding: 16, gap: 14, borderRadius: 16, borderWidth: 1 },
  press: { minHeight: 48, paddingHorizontal: 16, justifyContent: 'center', borderRadius: 13, borderWidth: 1 },
});

export function Mark({ size = 30 }) {
  const p = useColors();
  return <Svg width={size} height={size} viewBox="0 0 32 32" accessible={false}>
    <Path fill={p.fg} d="M2 2H16A14 14 0 0 1 16 30H13V24H16A8 8 0 0 0 16 8H8V17H2Z"/>
    <Path fill={p.accent} d="M2 24H8V30H2Z"/>
  </Svg>;
}
export function Card({ children, style }) {
  const p = useColors();
  return <View style={[common.card, { backgroundColor: p.panel, borderColor: p.line }, style]}>{children}</View>;
}
export function Label({ children }) {
  return <Text style={[common.label, { color: useColors().dim, marginTop: 8 }]}>{children}</Text>;
}
export function Detail({ children, style }) {
  return <Text style={[common.small, { color: useColors().dim }, style]}>{children}</Text>;
}
export function Heading({ children }) {
  return <Text accessibilityRole="header" style={[common.heading, { color: useColors().fg }]}>{children}</Text>;
}
export function Choice({ labels, value, onChange, disabled, blockSecond }) {
  const p = useColors();
  return <View style={[common.row, { gap: 3, borderRadius: 13, backgroundColor: p.bg, padding: 3 }]}>
    {labels.map((label, i) => {
      const selected = value === label, blocked = !!disabled || (i === 1 && !!blockSecond);
      return <Pressable key={label} accessibilityRole="button" accessibilityLabel={label}
        accessibilityState={{ selected, disabled: blocked }} disabled={blocked} onPress={() => onChange(label)}
        style={({ pressed }) => [common.flex, { minHeight: 44, justifyContent: 'center', borderRadius: 10,
          backgroundColor: selected || pressed ? p.tint : 'transparent', opacity: blocked ? 0.55 : 1 }]}>
        <Text style={{ textAlign: 'center', color: selected ? p.ink : p.dim, fontSize: 14, fontWeight: '600' }}>{label}</Text>
      </Pressable>;
    })}
  </View>;
}
export function Button({ title, icon: Icon, onPress, primary, danger, disabled, compact, style }) {
  const p = useColors();
  const color = danger ? p.red : primary ? p.onAccent : p.fg;
  return <Pressable accessibilityRole="button" accessibilityLabel={title} accessibilityState={{ disabled: !!disabled }}
    disabled={!!disabled} onPress={onPress} style={({ pressed }) => [common.row, common.press, {
      opacity: disabled ? 0.45 : pressed ? 0.7 : 1, backgroundColor: primary ? p.accent : danger ? p.red + '13' : p.raised,
      borderColor: primary ? p.accent : danger ? p.red + '48' : p.edge,
    }, compact && { width: 46, minHeight: 46, paddingHorizontal: 0 }, style]}>
    {Icon && <Icon color={color} size={21} strokeWidth={2}/>}
    {!compact && <Text style={{ color, fontWeight: '600', fontSize: 16, flexShrink: 1 }}>{title}</Text>}
  </Pressable>;
}
export function Notice({ message, dismiss }) {
  const p = useColors();
  if (!message) return null;
  return <View style={[common.row, { paddingLeft: 14, paddingRight: 4, borderRadius: 12, backgroundColor: p.amber + '13' }]}>
    <Text accessibilityRole="alert" style={[common.small, common.flex, { color: p.amber, paddingVertical: 10 }]}>{message}</Text>
    {dismiss && <Button compact icon={X} title="Dismiss" onPress={dismiss} style={{ backgroundColor: 'transparent', borderWidth: 0 }}/>}
  </View>;
}
export function UnlinkButton({ phone, disabled }) {
  const [confirm, setConfirm] = useState(false);
  if (!confirm) return <Button danger title="Unlink phone" icon={Unlink} disabled={disabled} onPress={() => setConfirm(true)}/>;
  return <Card>
    <Heading>Remove this link?</Heading>
    <Detail>Unsaved phone drafts will be lost. Conversations stay on your computer.</Detail>
    <Button danger title="Confirm unlink" disabled={disabled} onPress={phone.unlink}/>
    <Button title="Cancel" onPress={() => setConfirm(false)}/>
  </Card>;
}
