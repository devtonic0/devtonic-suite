import React, { useEffect, useState } from 'react';
import { ArrowUpRight, Check, Copy, RotateCcw, Save, Search, Zap } from 'lucide-react';
import { useStudio } from './bridge.js';
import { accessLabel } from './access-state.mjs';
import { connected, modelOptions, routeLocked, validModel } from './model-options.mjs';
import { useCatalog } from './ModelFields.jsx';
import { portablePreset, preview, tiers } from './config-options.mjs';
import './config.css';

const labels = {
  'agent.reasoning_effort': 'Reasoning effort', 'agent.max_turns': 'Max turns per message',
  'agent.tool_use_enforcement': 'Task planning', 'display.personality': 'Personality',
  'display.streaming': 'Live streaming progress', 'display.tool_progress': 'Show tasks in Chat',
  'display.show_cost': 'Cost per turn', 'display.skin': 'Accent palette',
  'display.busy_input_mode': 'Enter during a turn', 'suite.show_stats': 'Token count and elapsed time',
  'compression.enabled': 'Context compression', 'compression.threshold': 'Compression threshold',
  'suite.review_tools': 'Review routine tools',
  'suite.env_prompts': 'Prompt for missing variables', 'suite.env_target': 'Project environment file',
};
const hints = {
  'agent.reasoning_effort': 'Profile default for workspaces without an effort pin. Default lets the model choose.',
  'agent.tool_use_enforcement': 'Auto offers a checklist on multi-step prompts. For text-only servers choose never and switch Chat to Chat only.',
  'display.streaming': 'Show incoming character counts. Only checked final text goes into Chat.',
  'display.show_cost': 'Agent estimate, not a charge. Unpriced turns stay unknown.',
  'compression.threshold': 'Fraction of the context window. Agent enforces a 0.75 minimum below 512K.',
  'suite.review_tools': 'Ask first for project reads, edits, inspections and checked output. Saved rules and Full access still apply.',
  'suite.env_prompts': 'Opens a masked field in Suite. No value is sent to a model.',
  'display.busy_input_mode': 'Interrupt stops the current turn before sending the next one.',
};
const pages = { chat: 'Agent', auto: 'Auto routing', persona: 'Personality', portable: 'CLI preset' };
const title = id => labels[id] || id.replaceAll('_', ' ').replaceAll('.', ' · ');

export function Setting({ id, spec, value, update, disabled }) {
  const name = title(id);
  const attrs = { 'aria-label': name, disabled };
  const threshold = id === 'compression.threshold';
  return <div className="cfg-option" data-setting={id}>
    <div><strong title={id}>{name}</strong>{hints[id] && <small>{hints[id]}</small>}</div>
    {Array.isArray(spec) ? <select {...attrs} value={value} onChange={e => update(e.target.value)}>
      {spec.map(v => <option key={v} value={v}>{v || 'Default'}</option>)}
    </select> : typeof spec === 'boolean' ? <button {...attrs} type="button" role="switch" aria-checked={value}
      className="cfg-switch" onClick={() => update(!value)}><span/>{value ? 'On' : 'Off'}</button>
      : <input {...attrs} type="number" min={threshold ? 0.1 : 1} max={threshold ? 0.95 : 100}
        step={threshold ? .01 : 1} required value={value} onChange={e => update(e.target.value === '' ? '' : Number(e.target.value))}/>}
  </div>;
}

function Routing({ data, change, disabled }) {
  const { state: { setup, chat, config }, open } = useStudio();
  const { entries } = useCatalog();
  const [provider, select] = useState(chat.provider || setup.provider);
  const [sample, setSample] = useState('');
  const entry = entries.find(row => row.id === provider);
  const mapping = data.routes[provider] || { enabled: false };
  const models = modelOptions(entry, setup, chat);
  const base = provider === chat.provider ? chat.model : provider === setup.provider ? setup.model : '';
  function set(key, value) {
    const next = { ...mapping, [key]: value };
    if (value === '') delete next[key];
    const routes = { ...data.routes, [provider]: next };
    if (Object.keys(next).length === 1 && !next.enabled) delete routes[provider];
    change({ ...data, routes });
  }
  const predicted = preview({ ...config, routes: data.routes }, { provider, model: base }, sample);
  return <section className="cfg-section">
    <h3><Zap size={15}/> Automatic model switching</h3>
    <p>Assign models for one provider at a time. Unassigned tiers use the chat model. Switching models starts a fresh session without sending earlier messages. File review stays on its confirmed model.</p>
    <label className="cfg-provider">Provider<select value={provider} disabled={disabled} aria-label="Routing provider"
      onChange={e => select(e.target.value)}><option value="" disabled>Choose a provider</option>
      {entries.map(row => <option key={row.id} value={row.id}>{row.label || row.id}</option>)}
    </select></label>
    {entry && <>
      {!connected(entry, setup) && <p>Not connected. <button type="button" className="tb-btn" onClick={() => open('settings')}>Set up chat</button></p>}
      <Setting id="Enable Auto for this provider" spec={false} value={mapping.enabled} update={v => set('enabled', v)} disabled={disabled}/>
      <datalist id="suite-tier-models">{models.map(id => <option key={id} value={id}/>)}</datalist>
      {Object.entries(tiers).map(([key, name]) => <label key={key} className="cfg-tier">
        <span>{name}<small>{key}</small></span>
        <input type="text" aria-label={`${name} model`} autoComplete="off" spellCheck={false} list="suite-tier-models" disabled={disabled}
          placeholder={base || 'Use chat model'} value={mapping[key] || ''} maxLength={192}
          aria-invalid={!!mapping[key] && !validModel(mapping[key])} onChange={e => set(key, e.target.value.trim())}/>
      </label>)}
      {mapping.enabled && Object.keys(mapping).length === 1 && <p className="model-warning">Assign at least one model before saving.</p>}
      <p>Choose from suggestions or enter an exact ID. Availability and prices depend on your account. Auto never downloads models.</p>
      <label className="cfg-sample">Test routing locally<input value={sample} onChange={e => setSample(e.target.value)}
        maxLength={1000} placeholder="Try: design an API" autoComplete="off" /></label>
      <output>{predicted ? `${tiers[predicted.tier]} → ${predicted.model || 'Chat model'}` : mapping.enabled ? 'No request will be sent.' : 'Auto is off.'}</output>
    </>}
  </section>;
}

function Persona({ data, change, setValue, disabled }) {
  const id = data.values['display.personality'];
  const [name, setName] = useState('');
  function create() {
    const key = name.trim();
    change({ ...data, values: { ...data.values, 'display.personality': key }, personas: { ...data.personas, [key]: '' } });
    setName('');
  }
  return <section className="cfg-section"><h3>Personality prompts</h3>
    <p>The selected instructions are sent with ordinary messages from this profile, across projects. Keep them free of keys and private data. Reviews are separate.</p>
    <Setting id="display.personality" value={id} spec={['', ...Object.keys(data.personas)]}
      update={v => setValue('display.personality', v)} disabled={disabled}/>
    {id && <><textarea aria-label="Personality instructions" autoComplete="off" rows={6} maxLength={4096} required
      value={data.personas[id]} disabled={disabled} onChange={e => change({ ...data, personas: { ...data.personas, [id]: e.target.value } })}/>
      <button type="button" className="tb-btn" disabled={disabled} onClick={() => {
        const personas = { ...data.personas };
        delete personas[id];
        change({ ...data, personas, values: { ...data.values, 'display.personality': '' } });
      }}>Remove personality</button></>}
    <div className="cfg-add"><input value={name} maxLength={40} aria-label="New personality name" placeholder="Personality name" disabled={disabled}
      onChange={e => setName(e.target.value)}/>
      <button className="tb-btn" type="button" onClick={create}
        disabled={disabled || !/^[A-Za-z][A-Za-z0-9 _-]{0,39}$/.test(name.trim()) || Object.hasOwn(data.personas, name.trim())}>Add & select</button>
    </div></section>;
}

function Preset({ data, schema, notify }) {
  const [shown, show] = useState(false);
  const text = JSON.stringify(portablePreset(data.values, schema.portable), null, 2);
  return <section className="cfg-section"><h3>External Agent settings</h3>
    <p>These Desktop controls are a portable preset only. They do not activate CLI services, plugins or extra tools inside Suite. Saving keeps the preset in this profile. Copy it to review and merge into a separate CLI configuration.</p>
    <button className="tb-btn" type="button" onClick={() => show(!shown)}>{shown ? 'Hide' : 'Preview'} preset</button>{' '}
    <button className="tb-btn" type="button" onClick={async () => {
      try { await navigator.clipboard.writeText(text); notify('Copied CLI preset. No credentials included.'); }
      catch { show(true); notify('Select the preset text and copy with the keyboard.'); }
    }}><Copy size={13}/> Copy JSON</button>
    {shown && <textarea aria-label="CLI preset JSON" readOnly rows="6" value={text} onFocus={e => e.target.select()}/>}
  </section>;
}

export default function Config() {
  const { state, access, call, open, markDirty, markWriting, writing, notify, confirm, configPage: page, setConfigPage } = useStudio();
  const [schema, setSchema] = useState(null);
  const [saved, setSaved] = useState(null);
  const [data, change] = useState(null);
  const [error, setError] = useState('');
  const [query, search] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const saving = submitting || !!writing?.effort;
  const dirty = data !== saved;
  const revision = state.config?.revision;
  const stale = !!saved && saved.revision !== revision;
  const needsRefresh = !dirty && (!saved || stale);
  const locked = stale || routeLocked(state, writing);
  useEffect(() => {
    // A sibling tab can save Config. Refresh a clean panel, but never
    // replace an edited snapshot or rebase its optimistic revision.
    if (!needsRefresh) return;
    let current = true;
    Promise.all([call('config.schema'), call('config.read')]).then(([fields, initial]) => {
      if (current) { setSchema(fields); change(initial); setSaved(initial); setError(''); }
    }, e => { if (current) setError(e.message); });
    return () => { current = false; };
  }, [call, revision, needsRefresh]);
  useEffect(() => { markDirty('config', dirty); }, [dirty, markDirty]);
  useEffect(() => { search(''); }, [page]);
  async function save(event) {
    event.preventDefault();
    if (!dirty || locked || saving) return;
    setSubmitting(true); setError(''); markWriting('config', true);
    try {
      const next = await call('config.save', data);
      change(next); setSaved(next);
    } catch (e) { setError(e.message); }
    finally { markWriting('config', false); setSubmitting(false); }
  }
  if (needsRefresh) return <div className="editor-start" role="status">{error || 'Loading Config…'}</div>;
  function setValue(id, value) { change({ ...data, values: { ...data.values, [id]: value } }); }
  const portable = page === 'portable';
  const fields = Object.entries(portable ? schema.portable : schema.live).filter(([key]) =>
    `${key} ${title(key)} ${hints[key] || ''}`.toLowerCase().includes(query.trim().toLowerCase()));
  const connections = [...state.setup.keys, ...(state.setup.codex ? ['ChatGPT / Codex'] : []), ...(state.setup.endpoint ? ['Local'] : [])];
  return <form className="panel-body suite-config" onSubmit={save} autoComplete="off">
    <header className="studio-bar"><strong>Config · {state.setup.profile}</strong>
      <button type="button" className="tb-btn" onClick={() => open('settings')}>Models & accounts <ArrowUpRight size={13}/></button>
    </header>
    <nav aria-label="Config sections">{Object.entries(pages).map(([id, name]) => <button key={id} type="button" data-section={id}
      aria-pressed={page === id} onClick={() => setConfigPage(id)}>{name}</button>)}</nav>
    <div className="cfg-content" key={page}>
      {page === 'chat' && <section className="cfg-section"><h3>Chat · {state.chat.model || 'No model selected'}</h3>
        {Object.hasOwn(state.chat.pins || {}, 'effort') && <p>Workspace effort: {state.chat.effort || 'Default'} (pinned). In Chat, choose the option under “Use profile default” to follow Config.</p>}
        <p>Connections: {connections.join(', ') || 'None'}. Access is checked before sending.</p>
        <p>Project tools: {accessLabel(!!state.chat.projectTools, access, state.config?.['suite.review_tools'])}. Manage permissions in Settings.</p>
      </section>}
      {page === 'auto' && <Routing data={data} change={change} disabled={saving}/>}
      {page === 'persona' && <Persona data={data} change={change} setValue={setValue} disabled={saving}/>}
      {portable && <Preset data={data} schema={schema} notify={notify}/>}
      {(page === 'chat' || portable) && <>
        <label className="cfg-search"><Search size={14}/><input type="search" placeholder="Filter settings" aria-label="Filter settings" value={query} onChange={e => search(e.target.value)}/></label>
        {!fields.length && <p>No matching settings in this section.</p>}
        {fields.map(([key, spec], i) => <React.Fragment key={key}>
          {key.split('.')[0] !== fields[i - 1]?.[0].split('.')[0] && <h4>{key.split('.')[0]}</h4>}
          <Setting id={key} spec={key === 'display.personality' ? ['', ...Object.keys(data.personas)] : spec} value={data.values[key]}
            update={v => setValue(key, v)} disabled={saving}/>
        </React.Fragment>)}
      </>}
    </div>
    {error && <p className="cfg-feedback" role="alert">{error}</p>}
    {locked && !saving && <p className="cfg-feedback" role="status">{stale
      ? 'Config changed. Copy your edits before discarding to load the latest settings.'
      : 'Finish the turn, queue, review or file save to apply changes.'}</p>}
    <footer>
      <button className="tb-btn" type="button" disabled={saving} onClick={async () => {
        if (await confirm('Reset Agent preferences, personalities, routing and CLI preset? Save Config to apply. Connections are not affected.'))
          change({ ...data, values: schema.defaults, personas: schema.personas, routes: {} });
      }}><RotateCcw size={13}/> Defaults</button>
      {dirty && <button type="button" className="tb-btn" disabled={saving} onClick={() => { change(saved); setError(''); }}>Discard</button>}
      <button className="tb-btn active" type="submit" data-action="save-config" aria-live="polite" disabled={!dirty || saving || locked}>
        {dirty ? <Save size={14}/> : <Check size={14}/>}{submitting ? 'Saving…' : dirty ? 'Save Config' : 'Saved'}</button>
    </footer>
  </form>;
}
