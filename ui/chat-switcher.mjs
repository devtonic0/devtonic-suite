const fold = text => text.normalize('NFKC').toLowerCase();

// The switcher operates on public titles only, never drafts or messages.
export function matchingChats(chats, query) {
  const term = fold(query.trim());
  return term ? chats.filter(chat => fold(chat.name).includes(term)) : chats;
}

export function nextChatIndex(key, index, count) {
  if (!count) return -1;
  return (index + (key === 'ArrowUp' ? -1 : 1) + count) % count;
}
