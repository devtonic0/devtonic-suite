import React from 'react';
import { ArrowUpRight, CheckCircle2, Circle, CircleDashed, CircleMinus } from 'lucide-react';
import { useStudio } from './bridge.js';
import './tasks.css';

export const statuses = { starting: 'Dispatched', running: 'Running', pausing: 'Pausing after stage', paused: 'Paused',
  gate: 'Waiting for gate', stopping: 'Stopping', stopped: 'Stopped', failed: 'Failed', done: 'Completed', interrupted: 'Interrupted' };
export const queueLabel = run => run.ended ? 'No assignments selected' : 'Reading saved queue…';
const states = { completed: [CheckCircle2, 'Done'], in_progress: [CircleDashed, 'In progress'],
  pending: [Circle, 'Pending'], cancelled: [CircleMinus, 'Cancelled'] };

export function TaskRows({ label, rows, live }) {
  return <ol className="task-rows" aria-label={label}>{rows.map(row => {
    const [Icon, name] = states[row.status];
    const active = row.status === 'in_progress';
    return <li key={row.id} data-state={row.status} data-live={active && live} data-subtask={!!row.parent}>
      <Icon size={16} aria-hidden/><span>{row.content}</span>
      <small>{active && !live ? 'Unfinished' : name}</small>
    </li>;
  })}</ol>;
}

export function WorkerChecklist({ run, index, showLabel = true }) {
  const list = run.tasks?.[index];
  if (!list) return null;
  const { rows, total, done } = list;
  const live = list.live && !run.ended && index === run.results.length && ['running', 'pausing'].includes(run.status);
  const current = Math.min(run.results.length, run.labels.length - 1);
  return <details className="worker-checklist" data-stage={index + 1} open={index === current}>
    <summary>{showLabel && <strong>Stage {index + 1} · {run.labels[index]}</strong>}
      <span role="status">{done} of {total} {total === 1 ? 'task' : 'tasks'} complete</span>
    </summary>
    <TaskRows label={`Stage ${index + 1} worker checklist`} rows={rows} live={live} />
    {rows.length < total && <p>Showing {rows.length} of {total} tasks. Counts include the full checklist.</p>}
  </details>;
}

export function WorkerTasks({ run }) {
  const { openWorker } = useStudio();
  const current = run.results.length;
  return <section aria-label="Worker tasks" className="plan-workers">
    <header><h2>Worker tasks</h2>
      <button className="tb-btn" data-action="worker-task-report" onClick={() => openWorker(run.id)}>
        Open report <ArrowUpRight size={13}/>
      </button>
    </header>
    <p>{statuses[run.status]} · {run.id.slice(0, 8)}</p>
    {run.queueUnselected ? <p>{queueLabel(run)}</p> : run.ended
      ? !run.tasks?.some(Boolean) && <p>No checklist reported for this chain.</p>
      : !run.tasks?.[current] && <p>No checklist reported for stage {current + 1} yet.</p>}
    {run.labels.map((_, index) => <WorkerChecklist key={index} run={run} index={index} />).reverse()}
  </section>;
}
