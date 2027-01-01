import React, { useEffect, useMemo, useRef, useState } from 'react';
import { AccessibilityInfo, Animated, BackHandler, Easing, Keyboard, KeyboardAvoidingView, Platform, Pressable,
  ScrollView, StyleSheet, Switch, Text, TextInput, useAnimatedValue, View } from 'react-native';
import Menu from 'lucide-react-native/icons/menu';
import X from 'lucide-react-native/icons/x';
import Folder from 'lucide-react-native/icons/folder';
import MessageSquare from 'lucide-react-native/icons/message-square';
import HistoryIcon from 'lucide-react-native/icons/history';
import Bot from 'lucide-react-native/icons/bot';
import Workflow from 'lucide-react-native/icons/workflow';
import ListChecks from 'lucide-react-native/icons/list-checks';
import Pause from 'lucide-react-native/icons/pause';
import Play from 'lucide-react-native/icons/play';
import RotateCcw from 'lucide-react-native/icons/rotate-ccw';
import Flag from 'lucide-react-native/icons/flag';
import SettingsIcon from 'lucide-react-native/icons/settings';
import SquarePen from 'lucide-react-native/icons/square-pen';
import Search from 'lucide-react-native/icons/search';
import ChevronRight from 'lucide-react-native/icons/chevron-right';
import Check from 'lucide-react-native/icons/check';
import Circle from 'lucide-react-native/icons/circle';
import CircleCheck from 'lucide-react-native/icons/circle-check';
import CircleDashed from 'lucide-react-native/icons/circle-dashed';
import Square from 'lucide-react-native/icons/square';
import { Button, Card, Choice, Detail, Heading, Label, Notice, UnlinkButton, common as c, mono, useColors } from './ui';
import { Chat } from './Chat';
import { messageAction, validSteps, windowTitle, workerNotice, workerView } from './session.mjs';

const sections = { Chat: MessageSquare, History: HistoryIcon, Agents: Bot, Workers: Workflow, Tasks: ListChecks, Mission: Flag, Settings: SettingsIcon };
const drawerWidth = 316;
const titleFor = row => row?.name || 'Untitled chat';
const olderLink = 'Update Suite and the phone app. If you paired before the update, copy your drafts, unlink and pair again to enable Workers and saved tasks.';

function focusButton(button) {
  if (!button) return;
  button.focus();
  AccessibilityInfo.sendAccessibilityEvent(button, 'focus');
}

function HeaderButton({ label, ...props }) {
  const p = useColors();
  return <Pressable accessibilityRole="button" accessibilityLabel={label} {...props}
    style={({ pressed }) => [s.icon, pressed && { backgroundColor: p.tint }, props.disabled && { opacity: 0.45 }]}/>;
}

// Keep the drawer inside the protected safe area. A separate Android dialog can
// blur the activity, which intentionally pauses the phone session.
function Navigation({ workspace, windowLabel, tab, data, phone, disabled, visit, closing, setDrawer, closeButton }) {
  const p = useColors();
  const progress = useAnimatedValue(0);
  const dismiss = () => setDrawer('closing');
  useEffect(() => {
    let animation, cancelled = false;
    function slide(reduced) {
      if (cancelled) return;
      animation = Animated.timing(progress, {
        toValue: closing ? 0 : 1, duration: reduced ? 0 : 220,
        easing: Easing.bezier(0.2, 0.75, 0.25, 1), useNativeDriver: true,
      });
      animation.start(({ finished }) => {
        if (cancelled || !finished) return;
        if (closing) setDrawer('closed');
        else focusButton(closeButton.current);
      });
    }
    AccessibilityInfo.isReduceMotionEnabled().then(slide, () => slide(false));
    return () => { cancelled = true; animation?.stop(); };
  }, [closing, progress, setDrawer, closeButton]);
  const translateX = useMemo(() => progress.interpolate({ inputRange: [0, 1], outputRange: [-drawerWidth, 0] }), [progress]);
  return <View style={StyleSheet.absoluteFill} accessibilityViewIsModal onAccessibilityEscape={dismiss}
    pointerEvents={closing ? 'none' : 'auto'} accessibilityElementsHidden={closing}
    importantForAccessibility={closing ? 'no-hide-descendants' : 'auto'}>
    <Pressable testID="navigation-backdrop" accessible={false} focusable={false} style={StyleSheet.absoluteFill} onPress={dismiss}>
      <Animated.View style={[c.flex, s.scrim, { opacity: progress }]}/>
    </Pressable>
    <Animated.View style={[s.drawer, { backgroundColor: p.panel, borderColor: p.line, transform: [{ translateX }] }]}>
      <View style={[c.row, s.drawerHeader, { borderColor: p.line }]}>
        <View style={[s.folder, { backgroundColor: p.tint }]}><Folder color={p.accent} size={20}/></View>
        <View style={c.flex}>
          <Text style={[c.label, s.drawerLabel, { color: p.dim }]}>Workspace{windowLabel}</Text>
          <Text accessibilityRole="header" numberOfLines={1} style={[c.heading, { color: p.fg }]}>{workspace}</Text>
        </View>
        <HeaderButton ref={closeButton} label="Close navigation" onPress={dismiss} onAccessibilityEscape={dismiss}>
          <X color={p.dim} size={21}/>
        </HeaderButton>
      </View>
      <ScrollView contentContainerStyle={s.sections}>
        {data.windows && <>
          <Label>Open workspaces</Label>
          {data.windows.map(row => {
            const current = row.id === data.window, label = windowTitle(data, row);
            return <Pressable key={row.id} accessibilityRole="button" accessibilityLabel={label}
              accessibilityState={{ selected: current, disabled: disabled || current }} disabled={disabled || current}
              onPress={async () => { if (await phone.switchWindow(row)) { visit('Chat'); dismiss(); } }}
              style={({ pressed }) => [c.row, s.windowRow, pressed && { backgroundColor: p.tint }]}>
              <Text style={[c.flex, c.small, { color: current ? p.ink : p.fg }]}>{label}</Text>
              {current ? <Check size={18} color={p.ink}/> : <ChevronRight size={18} color={p.dim}/>}
            </Pressable>;
          })}
          <View style={{ borderBottomWidth: 1, borderColor: p.line, marginVertical: 6 }}/>
        </>}
        {Object.entries(sections).map(([name, Icon]) => {
          const selected = name === tab, running = name === 'Agents' && data.chat.busy;
          return <Pressable key={name} accessibilityRole="button" accessibilityLabel={name}
            accessibilityState={{ selected, busy: running }} onAccessibilityEscape={dismiss}
            onPress={() => { visit(name); dismiss(); }}
            style={({ pressed }) => [c.row, s.section, (selected || pressed) && { backgroundColor: p.tint }]}>
            <Icon color={selected ? p.ink : p.dim} size={21} strokeWidth={selected ? 2.25 : 1.75}/>
            <Text style={[c.body, c.flex, { color: selected ? p.ink : p.fg, fontWeight: selected ? '600' : '500' }]}>{name}</Text>
            {running && <View style={[s.dot, { backgroundColor: p.green }]}/>}
          </Pressable>;
        })}
      </ScrollView>
    </Animated.View>
  </View>;
}

export function Workspace({ state, phone, options, setOptions }) {
  const p = useColors();
  const [tab, setTab] = useState('Chat');
  const [drawer, setDrawer] = useState('closed');
  const menuButton = useRef(null), closeButton = useRef(null);
  const visible = drawer !== 'closed';
  const { chat, project, slot, mission, tasks } = state.data;
  const workspace = project || 'Linked workspace';
  const currentWindow = windowTitle(state.data, { id: state.data.window, project: workspace, slot });
  const windowLabel = currentWindow.slice(workspace.length);
  const active = chat.chats.find(row => row.id === chat.id);
  const disabled = !!state.action;
  const switchingLocked = disabled || chat.busy || chat.queue > 0;
  useEffect(() => {
    if (visible) return () => focusButton(menuButton.current);
  }, [visible]);
  useEffect(() => {
    const back = BackHandler.addEventListener('hardwareBackPress', () => {
      if (visible) { setDrawer('closing'); return true; }
      if (tab === 'Chat') return false;
      setTab('Chat');
      return true;
    });
    return () => back.remove();
  }, [tab, visible]);
  function visit(name) { Keyboard.dismiss(); setTab(name); }
  async function changeChat(target) {
    if (target === chat.id || await phone.act(target == null ? 'new' : 'select', chat, target)) visit('Chat');
  }
  return <KeyboardAvoidingView style={c.flex} behavior={Platform.OS === 'ios' ? 'padding' : undefined}
    onKeyDown={({ nativeEvent }) => { if (visible && nativeEvent.key === 'Escape') setDrawer('closing'); }}>
    <View key={state.data.window} style={c.flex} pointerEvents={visible ? 'none' : 'auto'} accessibilityElementsHidden={visible}
      importantForAccessibility={visible ? 'no-hide-descendants' : 'auto'}
      onClickCapture={visible ? event => event.stopPropagation() : undefined}
      onFocus={visible ? () => { Keyboard.dismiss(); focusButton(closeButton.current); } : undefined}>
      <View style={[c.row, s.header, { borderColor: p.line }]}>
        <HeaderButton ref={menuButton} label="Open navigation" accessibilityState={{ expanded: visible }}
          onPress={() => { Keyboard.dismiss(); setDrawer('open'); }}>
          <Menu color={p.fg} size={24}/>
        </HeaderButton>
        <View style={c.flex}>
          <Text accessibilityRole="header" numberOfLines={1} style={[s.title, { color: p.fg }]}>{tab === 'Chat' ? titleFor(active) : tab}</Text>
          <View style={[c.row, { gap: 6 }]}>
            <View style={[s.dot, { backgroundColor: p.green }]}/>
            <Text numberOfLines={1} ellipsizeMode="middle" style={{ color: p.dim, fontSize: 12, flexShrink: 1 }}>{currentWindow}</Text>
          </View>
        </View>
        {['Chat', 'History'].includes(tab) && <HeaderButton label="New chat" onPress={() => changeChat()} disabled={switchingLocked}>
          <SquarePen color={p.accent} size={21}/>
        </HeaderButton>}
      </View>
      {!!state.notice && <View style={{ marginHorizontal: 14, marginTop: 8 }}><Notice message={state.notice} dismiss={phone.dismiss}/></View>}
      <View style={c.flex}>
        {tab === 'Chat' && <Chat key={chat.id} {...{ phone, state, options, visit }}/>}
        {tab === 'History' && <History chat={chat} changeChat={changeChat} disabled={switchingLocked}/>}
        {tab === 'Agents' && <Agents {...{ chat, phone, disabled }} reason={messageAction(state.data).reason}/>}
        {tab === 'Workers' && <Workers {...{ state, currentWindow, phone, disabled }}/>}
        {tab === 'Tasks' && <Tasks {...{ chat, tasks }}/>}
        {tab === 'Mission' && <Mission mission={mission}/>}
        {tab === 'Settings' && <Settings {...{ state, currentWindow, phone, options, setOptions }}/>}
      </View>
    </View>
    {visible && <Navigation {...{ workspace, windowLabel, tab, visit, setDrawer, closeButton, phone, disabled }}
      closing={drawer === 'closing'} data={state.data}/>}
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
function Agents({ phone, chat, disabled, reason }) {
  const p = useColors();
  return <ScrollView contentContainerStyle={c.page}>
    <Label>Active conversation</Label>
    <Card>
      <View style={c.row}>
        <View style={[s.avatar, { backgroundColor: p.tint }]}><Bot size={26} color={p.accent}/></View>
        <View style={c.flex}><Heading>{chat.busy ? 'Turn in progress' : 'No active turn'}</Heading><Detail>{chat.status}</Detail></View>
      </View>
      {!!reason && reason !== chat.status && <Detail>{reason}</Detail>}
      <Field name="Provider" value={chat.provider}/><Field name="Model" value={chat.model}/>
      <Field name="Queued" value={String(chat.queue)}/>
      {chat.canStop && <Button key={`${chat.id}:${chat.version}`} danger title="Stop turn" icon={Square} disabled={disabled} onPress={() => phone.act('stop', chat)}/>}
    </Card>
    <Checklist chat={chat}/>
    <Detail>Only tasks reported to Suite appear here. A new prompt starts a fresh checklist.</Detail>
  </ScrollView>;
}
function Checklist({ chat }) {
  return <>
    <Label>Turn checklist</Label>
    <Card>
      {chat.plan.length ? <>
        <Progress done={chat.plan.filter(item => item.status === 'completed').length} count={chat.plan.length}/>
        {chat.plan.map((item, i) => <Item key={i} title={item.text} status={item.status} stopped={!chat.busy}/>)}
      </> : <Detail>No checklist reported for this turn.</Detail>}
    </Card>
  </>;
}
function Tasks({ chat, tasks }) {
  return <ScrollView contentContainerStyle={c.page}>
    <Checklist chat={chat}/>
    <Label>Saved project progress</Label>
    <Card>{tasks?.count ? <>
      <Progress count={tasks.count} done={tasks.done}/>
      {tasks.items.length < tasks.count && <Detail>Showing {tasks.items.length} of {tasks.count} tasks. See the full list in Progress on your computer.</Detail>}
      {tasks.items.map((item, i) => <Item key={i} title={item.text} status={item.status}/>)}
    </> : <Detail>{tasks === undefined ? olderLink
      : tasks === null ? 'Saved progress is unavailable. Check Progress on your computer.' : 'No saved tasks yet.'}</Detail>}</Card>
  </ScrollView>;
}

function Worker({ row, chat, phone, disabled, shared }) {
  const p = useColors();
  const [confirm, setConfirm] = useState(false);
  const gate = row.status === 'gate';
  const view = workerView(row, shared);
  const color = p[view.tone];
  async function control(name) {
    setConfirm(false);
    await phone.act(name, chat, row);
  }
  return <Card style={{ gap: 12 }}>
    <View style={{ gap: 6 }}>
      <View style={c.row}>
        <Workflow color={color} size={17}/>
        <Detail style={{ color, flex: 1, fontWeight: '600' }}>{view.status}</Detail>
        <Detail style={{ fontFamily: mono, fontSize: 12 }}>Run {row.id.slice(0, 8)}</Detail>
      </View>
      <Heading>{view.title}</Heading>
    </View>
    <View style={{ gap: 6 }}>
      {!!view.stage && <>
        <View style={[c.row, { justifyContent: 'space-between', flexWrap: 'wrap', rowGap: 0 }]}>
          <Detail style={{ color: p.fg, fontWeight: '600' }}>{view.stage}</Detail>
          <Detail>{row.done} of {row.count} complete</Detail>
        </View>
        <View accessibilityRole="progressbar" accessibilityLabel="Stages completed"
          accessibilityValue={{ min: 0, max: row.count, now: row.done }} style={[s.track, { backgroundColor: p.edge }]}>
          <View style={{ height: '100%', width: `${100 * row.done / row.count}%`, backgroundColor: row.done === row.count ? p.green : p.accent }}/>
        </View>
      </>}
      {!!view.stageTitle && <Text style={[c.body, { color: p.fg }]}>{view.stageTitle}</Text>}
      {!!view.note && <Detail>{view.note}</Detail>}
    </View>
    {!!view.checklist && <View style={row.checklist && { gap: 4, padding: 10, borderRadius: 10, backgroundColor: p.tint }}>
      <View style={c.row}>
        {!!row.checklist && <ListChecks color={p.ink} size={16}/>}
        <Detail style={[c.flex, row.checklist && { color: p.ink, fontWeight: '600' }]}>{view.checklist}</Detail>
      </View>
      {!!view.current && <Text style={[c.body, { color: p.fg }]}>{view.current}</Text>}
    </View>}
    {row.canResume && !confirm && <Detail>Continuing this chain may incur model charges.</Detail>}
    {confirm && row.canStop ? <>
      <View>
        <Detail>Stop this chain?</Detail>
        <Detail style={{ fontFamily: mono, fontSize: 12, color: p.fg }}>{row.id}</Detail>
        <Detail>Remaining stages will be canceled. Completed changes will not be undone.</Detail>
      </View>
      <Button key="cancel" title="Cancel" onPress={() => setConfirm(false)}/>
      <Button key="confirm" danger title="Confirm stop" disabled={disabled} onPress={() => control('workerStop')}/>
    </> : <>
      {row.canPause && <Button key="pause" title="Pause after stage" icon={Pause} disabled={disabled} onPress={() => control('workerPause')}/>}
      {row.canResume && <Button key="resume" title={gate ? 'Recheck gate' : row.status === 'pausing' ? 'Cancel pause' : 'Resume'}
        icon={gate ? RotateCcw : Play} disabled={disabled} onPress={() => control('workerResume')}/>}
      {row.canStop && <Button key="stop" danger title="Stop chain" icon={Square} disabled={disabled} onPress={() => setConfirm(true)}/>}
    </>}
  </Card>;
}
function Launch({ state, currentWindow, phone, disabled, list }) {
  const p = useColors();
  const { chat, work } = state.data;
  const { steps, queue } = state.workerDraft ?? {};
  const [review, setReview] = useState(null);
  const name = titleFor(chat.chats.find(row => row.id === chat.id));
  const target = JSON.stringify([state.data.window, currentWindow, chat.id, chat.version, name, chat.provider, chat.model, queue]);
  const ready = work.canStart && !chat.busy && !chat.queue && !disabled;
  const reviewing = ready && !!steps && review?.target === target && review.steps.length === steps.length &&
    steps.every((step, i) => step === review.steps[i]);
  useEffect(() => {
    if (!reviewing) setReview(null);
    if (reviewing) list.current?.scrollTo({ y: 0, animated: false });
  }, [reviewing, list]);
  const reason = !work.canStart || chat.busy || chat.queue > 0 ? <Detail>{work.startReason || 'Finish the current turn and queued prompts first.'}</Detail> : null;
  if (!steps) return <><Button primary icon={Workflow} title="New worker" disabled={!ready}
    onPress={() => phone.editWorker(chat, { steps: [''], queue: false })}/>{reason}</>;
  const setSteps = steps => phone.editWorker(chat, { steps, queue });
  function start() {
    if (!reviewing) return;
    setReview(null);
    return queue ? phone.act('workerQueue', chat) : phone.act('workerStart', chat, steps);
  }
  const description = 'Runs scripts/chain/queue.mjs on your computer to choose up to 32 stages. Only use a project queue you trust.';
  if (reviewing) return <Card key="review">
    <Heading>Review worker launch</Heading>
    <Field name="Project" value={currentWindow}/><Field name="Chat" value={name}/>
    <Field name="Provider" value={chat.provider}/><Field name="Model" value={chat.model}/>
    {queue ? <Detail>{description}</Detail> : steps.map((step, i) => <View key={i}>
      <Label>Stage {i + 1} of {steps.length}</Label><Text selectable style={[c.body, { color: p.fg }]}>{step}</Text>
    </View>)}
    <Detail>Each stage can incur model charges, share project files, edit files and run commands under desktop permissions. Workers may continue after you disconnect.</Detail>
    <Button title="Edit request" onPress={() => setReview(null)}/>
    <Button primary title="Confirm start" onPress={start}/>
  </Card>;
  const valid = queue || validSteps(steps);
  return <Card key="edit">
    <Heading>New worker</Heading>
    <Choice labels={['Custom stages', 'Project queue']} value={queue ? 'Project queue' : 'Custom stages'}
      disabled={disabled} onChange={choice => phone.editWorker(chat, { steps, queue: choice === 'Project queue' })}/>
    {queue ? <Detail>{description}</Detail> : <>
      <Detail>Write one prompt for a single worker. Add stages to run a chain in order.</Detail>
      {steps.map((step, i) => <View key={i} style={{ gap: 6 }}>
        <View style={[c.row, { justifyContent: 'space-between' }]}><Label>Stage {i + 1}</Label>
          {steps.length > 1 && <Button key={steps.length} danger compact icon={X} title={`Remove stage ${i + 1}`} disabled={disabled}
            onPress={() => setSteps(steps.filter((_, n) => n !== i))}/>}
        </View>
        <TextInput accessibilityLabel={`Stage ${i + 1}`} multiline editable={!disabled} value={step}
          onChangeText={value => setSteps(steps.map((old, n) => n === i ? value : old))}
          autoCorrect={false} autoComplete="off" textContentType="none" importantForAutofill="no" textAlignVertical="top"
          placeholder="What should the worker do?" placeholderTextColor={p.dim}
          style={[c.body, { color: p.fg, backgroundColor: p.raised, borderWidth: 1, borderColor: p.edge,
            borderRadius: 12, padding: 12, minHeight: 96, maxHeight: 180 }]}/>
      </View>)}
      <Detail style={!valid && steps.every(Boolean) && { color: p.amber }}>Use 1–32 nonempty plain text stages, up to 4,000 characters each and 100,000 UTF-8 bytes total.</Detail>
      <Button title="Add stage" disabled={disabled || steps.length >= 32} onPress={() => setSteps([...steps, ''])}/>
    </>}
    {reason}
    <Button key={target} primary title="Review launch" disabled={!ready || !valid} onPress={() => { Keyboard.dismiss(); setReview({ target, steps }); }}/>
    <Button title="Cancel" disabled={disabled} onPress={() => phone.editWorker(chat, null)}/>
  </Card>;
}
function Workers({ state, currentWindow, phone, disabled }) {
  const list = useRef(null);
  const { chat, work, workers, workerTitles: shared } = state.data;
  const notice = workerNotice(shared);
  return <ScrollView ref={list} contentContainerStyle={c.page} keyboardShouldPersistTaps="handled" keyboardDismissMode="on-drag">
    {work && <Launch key={chat.id} {...{ state, currentWindow, phone, disabled, list }}/>}
    {workers?.length ? <>
      {!!notice && <Detail>{notice}</Detail>}
      {workers.map(row => <Worker key={`${row.id}:${row.revision}`} {...{ row, chat, phone, disabled, shared }}/>)}
    </> : <Card><Detail>{workers === undefined ? olderLink
      : workers === null ? 'Worker status is unavailable. Check Workers on your computer.' : 'No worker runs yet.'}</Detail></Card>}
    {!work && Array.isArray(workers) && <Detail>Starting workers requires Allow project work. To change this, save drafts and pair again on your computer.</Detail>}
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
function UnavailableDrafts({ drafts, phone, disabled }) {
  const p = useColors();
  const [review, setReview] = useState(null);
  // Polls can recreate the same list, or replace it with different drafts of the same count.
  const matches = list => !!review && list?.length === review.drafts.length && review.drafts.every(({ key, label, text }, i) =>
    list[i].key === key && list[i].label === label && list[i].text === text);
  const open = matches(drafts);
  useEffect(() => { if (!open) setReview(null); }, [open]);
  function discard() {
    const latest = phone.read();
    if (!latest.action && matches(latest.unavailableDrafts)) return phone.discardUnavailable();
  }
  if (!open) return <Button title="Review unavailable drafts" onPress={() => setReview({ drafts })}/>;
  return <Card>
    <Heading>Unavailable drafts</Heading>
    <Detail>These drafts belong to windows or chats you can’t open. Select any text you want to copy. Nothing will be sent.</Detail>
    {drafts.map(({ key, label, text }) => <View key={key} style={{ gap: 6 }}>
      <Detail>{label}</Detail>
      <Text selectable style={[c.body, { color: p.fg }]}>{text}</Text>
    </View>)}
    {review.confirm ? <>
      <Detail>Discard all drafts shown here? This can’t be undone.</Detail>
      <Button key="keep" title="Keep drafts" onPress={() => setReview({ drafts })}/>
      <Button key="confirm" danger title="Confirm discard" disabled={disabled} onPress={discard}/>
    </> : <>
      <Button key="hide" title="Hide drafts" onPress={() => setReview(null)}/>
      <Button key="discard" danger title="Discard unavailable drafts" disabled={disabled} onPress={() => setReview({ drafts, confirm: true })}/>
    </>}
  </Card>;
}
function Settings({ state, currentWindow, phone, options, setOptions }) {
  const p = useColors();
  const { chat } = state.data;
  return <ScrollView contentContainerStyle={c.page}>
    <Label>Linked workspace</Label>
    <Card>
      <Field name="Workspace" value={currentWindow}/>
      <Field name="Relay" value={state.host}/><Field name="Provider" value={chat.provider}/><Field name="Model" value={chat.model}/>
      <Detail>{state.data.work ? 'Every message can use project tools. Messages and workers follow desktop permissions and may incur charges.'
        : 'Messages use Chat only. To start work, pair again with Allow project work.'} Tool approvals stay on the computer.</Detail>
      <Detail>{state.data.windows ? 'Switch open workspaces in the menu. Keep the originally linked window open.'
        : 'To switch windows, pair again with Share open workspaces.'}</Detail>
    </Card>
    {!!state.unavailableDrafts?.length && <UnavailableDrafts drafts={state.unavailableDrafts} phone={phone} disabled={!!state.action}/>}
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
    <Detail>This phone reconnects automatically when you reopen the same Suite workspace window. Unlink to remove access.</Detail>
  </ScrollView>;
}

const s = StyleSheet.create({
  header: { paddingHorizontal: 10, paddingVertical: 6, gap: 9, borderBottomWidth: 1 },
  title: { fontSize: 17, letterSpacing: -0.4, fontWeight: '600', marginBottom: 2 },
  dot: { width: 7, height: 7, borderRadius: 4 },
  icon: { width: 44, height: 44, borderRadius: 13, alignItems: 'center', justifyContent: 'center' },
  scrim: { backgroundColor: '#0608138c' },
  drawer: { position: 'absolute', top: 0, bottom: 0, left: 0, right: 52, maxWidth: drawerWidth, borderRightWidth: 1,
    boxShadow: '8px 0 40px #0002' },
  drawerHeader: { paddingVertical: 16, paddingLeft: 20, paddingRight: 12, borderBottomWidth: 1 },
  drawerLabel: { marginBottom: 3, fontSize: 10, letterSpacing: 0.8 },
  folder: { width: 38, height: 38, borderRadius: 12, alignItems: 'center', justifyContent: 'center' },
  sections: { paddingHorizontal: 12, paddingVertical: 16, gap: 5 },
  windowRow: { minHeight: 44, paddingHorizontal: 12, paddingVertical: 6, borderRadius: 12 },
  section: { minHeight: 52, paddingHorizontal: 16, paddingVertical: 10, borderRadius: 14, gap: 15 },
  chatRow: { paddingHorizontal: 14, paddingVertical: 15, borderWidth: 1, borderRadius: 14 },
  avatar: { alignItems: 'center', justifyContent: 'center', borderRadius: 14, width: 48, height: 48 },
  search: { paddingHorizontal: 12, borderWidth: 1, borderRadius: 13 },
  track: { height: 7, overflow: 'hidden', borderRadius: 6 },
});
