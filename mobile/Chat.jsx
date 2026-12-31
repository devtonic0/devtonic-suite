import React, { useLayoutEffect, useRef, useState } from 'react';
import { ActivityIndicator, FlatList, Pressable, StyleSheet, Text, TextInput, View } from 'react-native';
import ArrowUp from 'lucide-react-native/icons/arrow-up';
import ArrowDown from 'lucide-react-native/icons/arrow-down';
import ShieldCheck from 'lucide-react-native/icons/shield-check';
import Square from 'lucide-react-native/icons/square';
import { Button, Detail, Heading, Mark, common as c, mono, useColors } from './ui';
import { draftLabel, messageAction } from './session.mjs';
import { Markdown } from './Markdown.jsx';

function Bubble({ item, large }) {
  const p = useColors();
  if (item.who === 'system') return <Text selectable style={[s.system, { color: p.dim }]}>{item.text}</Text>;
  const mine = item.who === 'user';
  return <View style={[s.message, { alignSelf: mine ? 'flex-end' : 'flex-start', alignItems: mine ? 'flex-end' : 'flex-start' }]}>
    <View style={[c.row, { gap: 6 }]}>{!mine && <Mark size={14}/>}
      <Text style={[c.label, { color: mine ? p.ink : p.dim }]}>{mine ? 'You' : 'Devtonic'}</Text>
    </View>
    <View style={[s.bubble, { backgroundColor: mine ? p.tint : p.raised, borderColor: mine ? p.accent + '50' : p.line },
      mine ? { borderTopRightRadius: 4 } : { borderTopLeftRadius: 4 }]}>
      {mine ? <Text selectable style={[c.body, { color: p.fg }, large && { fontSize: 19, lineHeight: 28 }]}>{item.text}</Text>
        : <Markdown text={item.text} large={large}/>}
    </View>
  </View>;
}

export function Chat({ phone, state, options, visit }) {
  const { data: { chat, work }, draft, action } = state;
  const p = useColors(), list = useRef(null), following = useRef(true);
  const [scrolled, setScrolled] = useState(false);
  const prompt = messageAction(state.data);
  const canSend = !prompt.reason && !action && !!draft.trim();
  const target = JSON.stringify([prompt.name, chat.version, chat.provider, chat.model, canSend]);
  // Offset zero is the newest message in this inverted list. Keep user intent
  // synchronous with scroll events, including during a keyboard resize.
  function follow() {
    if (following.current) list.current?.scrollToOffset({ offset: 0, animated: false });
  }
  function latest() {
    following.current = true;
    setScrolled(false);
    follow();
  }
  function scroll({ nativeEvent }) {
    following.current = nativeEvent.contentOffset.y <= 24;
    setScrolled(!following.current);
  }
  const last = chat.messages[chat.messages.length - 1]?.text;
  useLayoutEffect(follow, [last, chat.messages.length]);
  async function send() {
    if (!canSend) return;
    if (await phone.act(prompt.name, chat)) latest();
  }
  return <View style={[c.flex, s.column]}>
    <FlatList ref={list} accessibilityLabel="Conversation" data={[...chat.messages].reverse()} inverted={chat.messages.length > 0} style={c.flex}
      contentContainerStyle={[s.messages, !chat.messages.length && s.empty]}
      keyExtractor={(_, i) => String(chat.messages.length - i)}
      renderItem={({ item }) => <Bubble item={item} large={options.large}/>}
      keyboardDismissMode="on-drag" keyboardShouldPersistTaps="handled"
      maintainVisibleContentPosition={scrolled ? { minIndexForVisible: 0 } : undefined}
      onScroll={scroll} scrollEventThrottle={16} onContentSizeChange={follow} onLayout={follow}
      ListEmptyComponent={<View style={s.empty}>
        <Mark size={42}/><Heading>Start a conversation</Heading>
        <Detail style={{ textAlign: 'center' }}>Messages appear here and in the active chat on your computer.</Detail>
      </View>}/>
    {scrolled && <Button compact title="Latest message" icon={ArrowDown} style={{ alignSelf: 'center' }} onPress={latest}/>}
    {(!!prompt.reason || !!action) && <Pressable accessibilityRole="button" accessibilityLabel="View turn details"
      onPress={() => visit('Agents')} style={[c.row, s.activity]}>
      {(action || chat.busy) && <ActivityIndicator size="small" color={p.accent}/>}
      <Text numberOfLines={2} style={[c.small, c.flex, { color: p.dim }]}>{action === prompt.name ? 'Sending…' : prompt.reason || 'Working…'}</Text>
    </Pressable>}
    <View style={[s.compose, { backgroundColor: p.panel, borderColor: p.edge }]}>
      <View style={[c.row, { alignItems: 'flex-end' }]}>
        <TextInput multiline value={draft} accessibilityLabel="Message" placeholder="Message Devtonic" placeholderTextColor={p.dim}
          editable={!action} onChangeText={value => phone.edit(chat, value)} autoComplete="off" autoCorrect={false}
          importantForAutofill="no" textContentType="none" keyboardAppearance={options.dark ? 'dark' : 'light'}
          style={[c.flex, s.input, { color: p.fg }]}/>
        {chat.canStop ? <Button key={'stop-' + chat.version} title="Stop turn" icon={Square} compact danger disabled={!!action} onPress={() => phone.act('stop', chat)}/> :
          <Button key={target} title={prompt.label}
            icon={ArrowUp} primary compact disabled={!canSend} onPress={send}/>}
      </View>
      <View style={[c.row, { gap: 6, paddingHorizontal: 4, paddingBottom: 3 }]}>
        {!work && <><ShieldCheck size={15} color={p.accent}/>
          <Text style={{ color: p.ink, fontWeight: '600', fontSize: 13 }}>Chat only</Text></>}
        <Text style={[c.flex, { color: p.dim, textAlign: 'right', fontSize: 13 }]} numberOfLines={1}>{draftLabel(draft, chat.model)}</Text>
      </View>
    </View>
  </View>;
}

const s = StyleSheet.create({
  column: { width: '100%', maxWidth: 730, alignSelf: 'center' },
  messages: { padding: 16, gap: 17 },
  message: { maxWidth: '92%', gap: 6 },
  system: { textAlign: 'center', fontFamily: mono, fontSize: 13, lineHeight: 19, paddingHorizontal: 10 },
  bubble: { maxWidth: '100%', paddingHorizontal: 14, paddingVertical: 11, borderWidth: 1, borderRadius: 17 },
  empty: { flexGrow: 1, alignItems: 'center', justifyContent: 'center', paddingHorizontal: 24, gap: 12 },
  activity: { minHeight: 44, marginHorizontal: 16 },
  compose: { padding: 10, gap: 9, marginHorizontal: 12, marginVertical: 10, borderWidth: 1, borderRadius: 19 },
  input: { fontSize: 16, lineHeight: 22, paddingVertical: 12, paddingHorizontal: 5, minHeight: 46, maxHeight: 136 },
});
