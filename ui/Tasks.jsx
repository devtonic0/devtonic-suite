import React from 'react';
import { ArrowUpRight, ListChecks, NotebookPen } from 'lucide-react';
import { useStudio } from './bridge.js';
import { taskNote } from './config-options.mjs';
import { legacyConfig } from './Mission.jsx';
import { TaskRows, WorkerTasks } from './WorkerTasks.jsx';

export default function Tasks() {
  const { state: { chat, config, workers }, open, note, setNote, mission, act, setConfigPage } = useStudio();
  const run = !workers?.error && workers?.runs?.[0];
  const rows = chat.plan || [];
  const done = rows.filter(row => row.status === 'completed').length;
  const remaining = taskNote(rows);
  const stopped = !chat.busy || chat.stopping;
  const available = config?.['agent.tool_use_enforcement'] !== 'never';
  const last = chat.turn > 0 && chat.status !== 'Ready';
  return <section className="panel-body suite-plan">
    <header className="studio-bar"><ListChecks size={16}/><strong>Tasks</strong>
      <button className="tb-btn" onClick={() => open('chat')}>Chat <ArrowUpRight size={13}/></button>
    </header>
    <div className="plan-scroll">
      {run && <h2>Chat tasks</h2>}
      {last && <div className="plan-meta">
        <div><strong>{chat.busy ? 'Current' : 'Last'} turn · {chat.turn}</strong>
          <span>{chat.elapsed}s</span></div>
        <p>{chat.actualModel || chat.model}</p>
        <div role="status"><span>{chat.status}</span>
          {chat.canStop && <button className="tb-btn" onClick={() => act('chat.stop', { id: chat.id, version: chat.version })}>Stop</button>}
        </div>
      </div>}
      {rows.length ? <>
        <div className="plan-count"><strong>{done} of {rows.length} complete</strong>
          <div role="progressbar" aria-label="Tasks complete" aria-valuemin="0" aria-valuemax={rows.length} aria-valuenow={done}>
            <div style={{ width: `${done * 100 / rows.length}%` }} />
          </div>
        </div>
        <TaskRows label="Agent checklist" rows={rows} live={!stopped} />
        {!!remaining && (legacyConfig(mission?.doc)
          ? <button className="tb-btn" onClick={() => open('mission')}>Copy legacy config in Mission to edit Notes</button>
          : <button className="tb-btn" disabled={mission?.busy} onClick={() => {
            setNote([note, remaining].filter(Boolean).join('\n\n')); open('notes');
          }}><NotebookPen size={14}/> Add unfinished tasks to Notes</button>)}
        <p>Reported by the model. Each new prompt starts a fresh list.</p>
      </> : <div className="plan-empty"><ListChecks size={26}/>
        <h3>{!last ? (run ? 'No chat tasks' : 'No active tasks') : chat.busy ? 'Waiting for a checklist' : 'No checklist for this turn'}</h3>
        <p>{chat.reviewing ? 'File reviews run separately.' : !available ? 'Task planning is off in Config.'
          : 'Ask for a multi-step plan. Tasks appear here as a compatible model updates its checklist.'}</p>
        <button className="tb-btn" onClick={() => { setConfigPage('chat'); open('config'); }}>Planning settings</button>
      </div>}
      {run && <WorkerTasks key={run.id} run={run} />}
      <footer><button className="tb-btn" onClick={() => open('tasks')}>Agents · {chat.pending.length} queued</button>
        <button className="tb-btn" onClick={() => open('progress')}>Project Progress</button></footer>
    </div>
  </section>;
}
