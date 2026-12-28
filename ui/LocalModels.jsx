import React, { useEffect, useState } from 'react';
import { Cpu, Download, ExternalLink, Play, RefreshCw } from 'lucide-react';
import { useStudio } from './bridge.js';

const gib = bytes => bytes == null ? 'Unknown' : `${Math.floor(bytes / 1024 ** 3)} GiB`;
const gb = bytes => `${(bytes / 1e9).toFixed(1)} GB`;
const phases = { starting: 'Starting Ollama', checking: 'Checking model', downloading: 'Downloading layer', loading: 'Loading 64K context' };

export function ModelList({ models, disabled, choose }) {
  return <div className="local-list" aria-label="Ollama models">
    {models.map(item => <div className="local-card" key={item.id} data-model={item.id}>
      <div>
        <strong>{item.name}</strong>
        {item.suggested && <span className="local-pick">Recommended</span>}
        <small>{item.id} · {item.installed ? 'Installed' : item.use}</small>
        <small>{!item.installed && '≈ '}{gb(item.size)}{item.ram > 0 && ` · ${item.ram} GiB RAM suggested`}</small>
        {item.blocked && <small className="model-warning">{item.blocked}</small>}
      </div>
      <button type="button" disabled={disabled || !!item.blocked} onClick={() => choose(item)}
        aria-label={`${item.installed ? 'Run' : 'Download and run'} ${item.id}`}>
        {item.installed ? <Play size={13} /> : <Download size={13} />}{item.installed ? 'Run model' : 'Download & run'}
      </button>
    </div>)}
  </div>;
}

export default function LocalModels({ disabled, onReady }) {
  const { call } = useStudio();
  const [data, setData] = useState(null);
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  const [job, setJob] = useState(null);
  const [version, setVersion] = useState(0);
  const [query, setQuery] = useState('');
  const refresh = () => setVersion(v => v + 1);
  useEffect(() => {
    let active = true;
    setPending(true);
    setError('');
    call('local.list').then(result => {
      if (!active) return;
      setData(result);
      if (result.job.busy) setJob(result.job);
    }).catch(e => { if (active) setError(e.message); })
      .finally(() => { if (active) setPending(false); });
    return () => { active = false; };
  }, [call, version]);

  // A completed job never applies a route on its own. If the wizard was closed
  // or the user went back, no stale result can replace the current selection.
  useEffect(() => {
    if (!job?.busy) return;
    let active = true;
    const timer = setTimeout(async () => {
      try {
        const next = await call('local.status');
        if (!active) return;
        setJob(next);
        if (next.busy) return;
        if (next.job === job.job && next.phase === 'ready' && next.model) onReady(next.model);
        else refresh();
      } catch (e) {
        if (active) { setJob(null); setError(e.message); }
      }
    }, 450);
    return () => { active = false; clearTimeout(timer); };
  }, [job, call, onReady]);

  async function command(action, args = {}) {
    if (pending || disabled) return;
    setPending(true);
    setError('');
    try {
      const next = await call(action, args);
      if (next && typeof next === 'object') setJob(next);
    } catch (e) { setError(e.message); }
    finally { setPending(false); }
  }
  const busy = pending || disabled || job?.busy;
  const matching = data?.models.filter(m => `${m.id} ${m.name} ${m.use}`.toLowerCase().includes(query.trim().toLowerCase()));
  const progress = job?.phase === 'downloading' && job.total > 0;
  return <div className="local-library">
    <div className="local-heading">
      <strong><Cpu size={15} />{data ? `${gib(data.ram)} RAM · ${data.threads} threads · ${gib(data.disk)} free` : 'Checking this computer…'}</strong>
      <button type="button" disabled={busy} aria-label="Refresh local models" onClick={() => { setJob(null); refresh(); }}><RefreshCw size={14} /></button>
    </div>
    {data && !data.online && <div className="local-service">
      <p>{data.available ? 'Ollama is installed but not running.' : 'Install or start Ollama to download and run models. Then refresh.'}</p>
      {data.available ? <button className="primary" disabled={busy} onClick={() => command('local.start')}>Start Ollama</button>
        : <button disabled={busy} onClick={() => command('ui.link', { url: 'https://ollama.com/download' })}>Get Ollama <ExternalLink size={13} /></button>}
    </div>}
    {job?.busy && <div className="local-progress" role="status">
      <span>{phases[job.phase]} · {job.model || 'Ollama'}{progress && ` · ${Math.floor(100 * job.completed / job.total)}%`}</span>
      {job.phase !== 'starting' && <button type="button" disabled={pending} onClick={() => command('local.cancel', { job: job.job })}>Stop</button>}
      <progress aria-label={phases[job.phase]} value={progress ? job.completed : undefined} max={progress ? job.total : undefined} />
    </div>}
    {job?.phase === 'cancelled' && <p role="status">Stopped. Choose the model again to retry.</p>}
    {(error || job?.error) && <p role="alert">{error || job.error}</p>}
    {data && <>
      <label className="model-field"><input type="search" autoComplete="off" value={query} aria-label="Search local models"
        onChange={e => setQuery(e.target.value)} placeholder="Search installed and available models" /></label>
      {matching.length ? <ModelList models={matching} disabled={busy || !data.online}
        choose={item => command(item.installed ? 'local.run' : 'local.pull', { model: item.id })} />
        : <p role="status">No matching models. Try another name.</p>}
      <p className="local-hint">{data.online && 'Ollama connected · '}Estimates allow for 64K context. Models are shared with other Ollama apps. Downloads need confirmation.</p>
    </>}
  </div>;
}
