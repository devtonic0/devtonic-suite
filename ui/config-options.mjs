// The host supplies fixed expressions, not data from Config or a model. Keep
// the draft on the device. The host reclassifies the final text at dispatch.
export function preview(config, chat, text) {
  const mapping = config?.routes?.[chat.provider];
  if (!mapping?.enabled || !text.trim()) return null;
  const prompt = text.trim().toLowerCase();
  const tier = Object.keys(config.rules).find(key => new RegExp(config.rules[key]).test(prompt)) || 'mid';
  return { model: mapping[tier] || chat.model, tier };
}

export function portablePreset(values, schema) {
  const preset = {};
  for (const key of Object.keys(schema)) {
    const parts = key.split('.');
    const field = parts.pop();
    let row = preset;
    for (const name of parts) row = row[name] ||= {};
    row[field] = values[key];
  }
  return preset;
}

export function taskNote(rows) {
  return rows.filter(row => ['pending', 'in_progress'].includes(row.status))
    .map(row => `- [ ] ${row.content}`).join('\n');
}

export const tiers = { cheap: 'Quick replies', mid: 'Everyday work', strong: 'Refactors', top: 'Deep reasoning' };
