import React, { useEffect, useState } from 'react';
import { BackHandler, Keyboard, KeyboardAvoidingView, Platform, Pressable, ScrollView, StyleSheet, Switch, Text, TextInput, View } from 'react-native';
import MessageSquare from 'lucide-react-native/icons/message-square';
import HistoryIcon from 'lucide-react-native/icons/history';
import Bot from 'lucide-react-native/icons/bot';
import Flag from 'lucide-react-native/icons/flag';
import SettingsIcon from 'lucide-react-native/icons/settings';
import Plus from 'lucide-react-native/icons/plus';
import Search from 'lucide-react-native/icons/search';
import ChevronRight from 'lucide-react-native/icons/chevron-right';
import Check from 'lucide-react-native/icons/check';
import Circle from 'lucide-react-native/icons/circle';
import CircleCheck from 'lucide-react-native/icons/circle-check';
import CircleDashed from 'lucide-react-native/icons/circle-dashed';
import Square from 'lucide-react-native/icons/square';
import { Button, Card, Detail, Heading, Label, Mark, Notice, UnlinkButton, common as c, useColors } from './ui';
import { Chat } from './Chat';

const tabs = { Chat: MessageSquare, History: HistoryIcon, Agents: Bot, Mission: Flag, Settings: SettingsIcon };
const titleFor = row => row?.name || 'Untitled chat';

export function Workspace({ state, phone, options, setOptions }) {
  const p = useColors();
  const [tab, setTab] = useState('Chat');
  const { chat, project, mission } = state.data;
  const active = chat.chats.find(row => row.id === chat.id);
  const disabled = !!state.action;
  const switchingLocked = disabled || chat.busy || chat.queue > 0;
  useEffect(() => {
    const back = BackHandler.addEventListener('hardwareBackPress', () => {
      if (tab === 'Chat') return false;
      setTab('Chat');
      return true;
    });
    return () => back.remove();
  }, [tab]);
  function visit(name) { Keyboard.dismiss(); setTab(name); }
  async function changeChat(target) {
    if (target === chat.id || await phone.act(target == null ? 'new' : 'select', chat, target)) visit('Chat');
  }
  return <KeyboardAvoidingView style={c.flex} behavior={Platform.OS === 'ios' ? 'padding' : undefined}>
    <View style={[c.row, s.header, { borderColor: p.line }]}>
      <Mark size={28}/>
      <View style={c.flex}>
        <View style={[c.row, { gap: 6 }]}>
          <View style={[s.dot, { backgroundColor: p.green }]}/>
          <Text numberOfLines={1} style={{ color: p.dim, fontSize: 12, flexShrink: 1 }}>{project || 'Linked workspace'}{state.data.slot > 1 ? ` · Window ${state.data.slot}` : ''}</Text>
        </View>
        <Text accessibilityRole="header" numberOfLines={1} style={[s.title, { color: p.fg }]}>{tab === 'Chat' ? titleFor(active) : tab}</Text>
      </View>
      {['Chat', 'History'].includes(tab) && <Button title="New chat" icon={Plus} compact={tab === 'Chat'}
        onPress={() => changeChat()} disabled={switchingLocked}/>}
    </View>
    {!!state.notice && <View style={{ marginHorizontal: 14, marginTop: 8 }}><Notice message={state.notice} dismiss={phone.dismiss}/></View>}
    <View style={c.flex}>
      {tab === 'Chat' && <Chat key={chat.id} {...{ phone, state, options, visit }}/>}
      {tab === 'History' && <History chat={chat} changeChat={changeChat} disabled={switchingLocked}/>}
      {tab === 'Agents' && <Agents {...{ chat, phone, disabled }}/>}
      {tab === 'Mission' && <Mission mission={mission}/>}
      {tab === 'Settings' && <Settings {...{ state, phone, options, setOptions }}/>}
    </View>
    <View accessibilityRole="tablist" style={[s.tabs, { backgroundColor: p.panel, borderColor: p.line }]}>
      {Object.entries(tabs).map(([name, Icon]) => {
        const selected = name === tab, color = selected ? p.ink : p.dim;
        return <Pressable key={name} accessibilityRole="tab" accessibilityLabel={name} accessibilityState={{ selected }}
          onPress={() => visit(name)} style={({ pressed }) => [s.tab, (selected || pressed) && { backgroundColor: p.tint }]}>
          <Icon color={color} size={21} strokeWidth={selected ? 2.25 : 1.75}/>
          <Text numberOfLines={1} adjustsFontSizeToFit style={{ color, fontSize: 12, fontWeight: selected ? '600' : '400' }}>{name}</Text>
          {name === 'Agents' && chat.busy && <View style={[s.dot, { position: 'absolute', top: 6, right: 10, backgroundColor: p.green }]}/>}
        </Pressable>;
      })}
    </View>
  </KeyboardAvoidingView>;
}

function History({ chat, changeChat, disabled }) {
  const p = useColors();
  const [query, setQuery] = useState('');
  const matches = chat.chats.filter(row => titleFor(row).toLowerCase().includes(query.trim().toLowerCase()));
  return <ScrollView contentContainerStyle={c.page} keyboardShouldPersistTaps="handled" keyboardDismissMode="on-drag">
    <View style={[c.row, s.search, { backgroundColor: p.raised, borderColor: p.edge }]}>
      <Search color={p.dim} size={18}/>
      <TextInput value={query} onChangeText={setQuery} accessibilityLabel="Search chats" placeholder="Search chats" placeholderTextColor={p.dim}
        autoCapitalize="none" autoCorrect={false} clearButtonMode="while-editing" style={[c.flex, { fontSize: 16, color: p.fg, minHeight: 46 }]}/>
    </View>
    <Detail>{chat.busy || chat.queue ? 'Finish the turn and queued prompts on your computer before switching chats.' : 'Switching chats here also switches chats on your computer.'}</Detail>
    <Label>Workspace chats</Label>
    {matches.length === 0 && <Card><Detail>{query ? 'No matching chats.' : 'No chats in this workspace.'}</Detail></Card>}
    {matches.map(row => {
      const selected = row.id === chat.id;
      const inactive = !selected && disabled;
      return <Pressable key={row.id} accessibilityLabel={'Open ' + titleFor(row)} accessibilityRole="button"
        accessibilityState={{ selected, disabled: inactive }} disabled={inactive} onPress={() => changeChat(row.id)}
        style={({ pressed }) => [c.row, s.chatRow, { backgroundColor: selected || pressed ? p.tint : p.panel,
          borderColor: selected ? p.accent : p.line, opacity: inactive ? 0.5 : 1 }]}>
        <MessageSquare color={selected ? p.accent : p.dim} size={20}/>
        <Text numberOfLines={2} style={[c.body, c.flex, { color: p.fg }]}>{titleFor(row)}</Text>
        {selected ? <View style={c.row}><Detail style={{ color: p.accent }}>Active</Detail><Check color={p.accent} size={18}/></View> : <ChevronRight color={p.dim} size={19}/>}
      </Pressable>;
    })}
  </ScrollView>;
}

function Field({ name, value }) {
  const p = useColors();
  return <View style={c.row}>
    <Detail style={{ flex: 2 }}>{name}</Detail>
    <Text style={{ color: p.fg, fontSize: 15, textAlign: 'right', flex: 3 }}>{value || 'Not set'}</Text>
  </View>;
}
function Progress({ count, done }) {
  const p = useColors();
  const percent = count ? Math.round(100 * done / count) : 0;
  return <View style={{ gap: 10 }}>
    <View style={[c.row, { justifyContent: 'space-between' }]}>
      <Heading>{done} of {count} complete</Heading>
      <Text style={{ color: p.accent, fontSize: 16, fontWeight: '600' }}>{percent}%</Text>
    </View>
    <View accessibilityRole="progressbar" accessibilityValue={{ min: 0, max: 100, now: percent }} style={[s.track, { backgroundColor: p.edge }]}>
      <View style={{ height: '100%', width: `${percent}%`, backgroundColor: done === count ? p.green : p.accent }}/>
    </View>
  </View>;
}
function Item({ title, status, stopped }) {
  const p = useColors();
  const done = ['completed', 'done', 'complete'].includes(status);
  const current = ['active', 'in_progress'].includes(status);
  const Icon = done ? CircleCheck : current ? CircleDashed : Circle;
  const color = done ? p.green : current && !stopped ? p.accent : p.dim;
  return <View style={[c.row, { alignItems: 'flex-start' }]}>
    <Icon size={20} color={color}/>
    <View style={c.flex}>
      <Text style={[c.body, { color: p.fg }]}>{title}</Text>
      {!!status && <Detail style={{ color, textTransform: 'capitalize' }}>{stopped && current ? 'Unfinished' : status.replaceAll('_', ' ')}</Detail>}
    </View>
  </View>;
}
function Agents({ phone, chat, disabled }) {
  const p = useColors();
  return <ScrollView contentContainerStyle={c.page}>
    <Label>Active conversation</Label>
    <Card>
      <View style={c.row}>
        <View style={[s.avatar, { backgroundColor: p.tint }]}><Bot size={26} color={p.accent}/></View>
        <View style={c.flex}><Heading>{chat.busy ? 'Turn in progress' : 'No active turn'}</Heading><Detail>{chat.status}</Detail></View>
      </View>
      <Field name="Provider" value={chat.provider}/><Field name="Model" value={chat.model}/>
      <Field name="Queued" value={String(chat.queue)}/>
      {chat.canStop && <Button danger title="Stop turn" icon={Square} disabled={disabled} onPress={() => phone.act('stop', chat)}/>}
    </Card>
    <Label>Turn checklist</Label>
    <Card>
      {chat.plan.length ? <>
        <Progress done={chat.plan.filter(item => item.status === 'completed').length} count={chat.plan.length}/>
        {chat.plan.map((item, i) => <Item key={i} title={item.text} status={item.status} stopped={!chat.busy}/>)}
      </> : <Detail>No checklist reported for this turn.</Detail>}
    </Card>
    <Detail>Only tasks reported to Suite appear here. A new prompt starts a fresh checklist.</Detail>
  </ScrollView>;
}
function Mission({ mission }) {
  const p = useColors();
  return <ScrollView contentContainerStyle={c.page}>
    {!mission ? <Card><Flag color={p.accent} size={26}/><Heading>No mission available</Heading>
      <Detail>Set up Mission in Suite on your computer to see saved workspace progress here.</Detail></Card> : <>
      <Label>Workspace progress</Label>
      <Card>{mission.count ? <Progress count={mission.count} done={mission.done}/> : <Detail>No saved tasks yet.</Detail>}</Card>
      <Label>Up next</Label>
      <Card>{mission.upNext.length ? mission.upNext.map((text, i) => <Item key={i} title={text}/>) : <Detail>No upcoming tasks.</Detail>}</Card>
      <Label>Phases</Label>
      <Card>{mission.phases.length ? mission.phases.map((phase, i) => <Item key={i} {...phase}/>) : <Detail>No phases saved.</Detail>}</Card>
      <Detail>Read only · Edit this mission on your computer.</Detail>
    </>}
  </ScrollView>;
}
function Settings({ state, phone, options, setOptions }) {
  const p = useColors();
  const { project, slot, chat } = state.data;
  return <ScrollView contentContainerStyle={c.page}>
    <Label>Linked workspace</Label>
    <Card>
      <Field name="Workspace" value={project}/><Field name="Window" value={String(slot)}/>
      <Field name="Relay" value={state.host}/><Field name="Provider" value={chat.provider}/><Field name="Model" value={chat.model}/>
      <Detail>Phone messages use Chat only. Tools, permissions and account settings stay on the computer.</Detail>
    </Card>
    <Label>Phone display</Label>
    <Card>
      {[['dark', 'Dark mode'], ['large', 'Larger messages']].map(([key, title]) => <View style={c.row} key={key}>
        <Text style={[c.body, c.flex, { color: p.fg }]}>{title}</Text>
        <Switch accessibilityLabel={title} value={options[key]} trackColor={{ true: '#6564dc', false: p.edge }}
          onValueChange={value => setOptions(old => ({ ...old, [key]: value }))}/>
      </View>)}
      <Detail>Applies to this app session only.</Detail>
    </Card>
    <UnlinkButton phone={phone} disabled={!!state.action}/>
    <Detail>Closing the linked Suite window or switching workspaces ends the link. Scan a fresh code to reconnect.</Detail>
  </ScrollView>;
}

const s = StyleSheet.create({
  header: { paddingHorizontal: 16, paddingVertical: 10, minHeight: 68, borderBottomWidth: 1 },
  title: { fontSize: 20, letterSpacing: -0.4, fontWeight: '600', marginTop: 2 },
  dot: { width: 7, height: 7, borderRadius: 4 },
  tabs: { flexDirection: 'row', paddingVertical: 7, paddingHorizontal: 6, gap: 3, borderTopWidth: 1 },
  tab: { flex: 1, minHeight: 56, borderRadius: 13, paddingVertical: 7, gap: 4, alignItems: 'center', justifyContent: 'center' },
  chatRow: { paddingHorizontal: 14, paddingVertical: 15, borderWidth: 1, borderRadius: 14 },
  avatar: { alignItems: 'center', justifyContent: 'center', borderRadius: 14, width: 48, height: 48 },
  search: { paddingHorizontal: 12, borderWidth: 1, borderRadius: 13 },
  track: { height: 7, overflow: 'hidden', borderRadius: 6 },
});
