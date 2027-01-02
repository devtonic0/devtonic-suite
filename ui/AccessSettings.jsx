import React, { useCallback, useEffect, useId, useRef, useState } from 'react';
import { ExternalLink, ShieldCheck, Smartphone, TriangleAlert } from 'lucide-react';
import { canUnlink, changeAccess, initialAccess, linkLabel } from './access-state.mjs';
import { useStudio } from './bridge.js';
import './access-settings.css';

// One controller per workspace, not per cached Settings tab. No grant creation,
// relay URLs, QR codes or pairing secrets pass through this UI.
export function useAccess(call, project, version, visible, notify) {
  const [status, setStatus] = useState(initialAccess);
  const [pending, setPending] = useState(false);
  const [failure, setFailure] = useState(null);
  const sequence = useRef(0);
  const changing = useRef(false);
  const run = useCallback(async (name, args = {}) => {
    if (changing.current || !project) return;
    const ticket = ++sequence.current;
    const write = name !== 'access.status';
    if (write) { changing.current = true; setPending(true); setFailure(null); }
    try {
      const next = await call(name, args);
      if (ticket === sequence.current) setStatus(changeAccess(next));
    } catch (e) {
      if (write && ticket === sequence.current) {
        setFailure({ name, message: e.message });
        notify(e.message);
      }
    } finally {
      if (write) { changing.current = false; setPending(false); }
    }
  }, [call, notify, project]);
  useEffect(() => {
    setStatus(initialAccess);
    setFailure(null);
    return () => { sequence.current++; };
  }, [call]);
  useEffect(() => {
    if (!project) return;
    const refresh = () => run('access.status');
    refresh();
    const timer = visible || status.phone !== 'closed' ? setInterval(refresh, 4000) : undefined;
    window.addEventListener('focus', refresh);
    return () => { clearInterval(timer); window.removeEventListener('focus', refresh); };
  }, [project, version, visible, run, status.phone]);
  return { ...status, pending, failure, run };
}

function blocker({ project, chat, review }, writing, saving) {
  if (!project) return { text: 'Open a project folder first.', action: 'Open folder', panel: 'folder' };
  if (saving || Object.values(writing).some(Boolean)) return { text: 'Wait for the current save to finish.' };
  if (review.locked) return { text: 'Finish or cancel the file review first.', action: 'Open review', panel: 'review' };
  if (chat.busy) return { text: 'Wait for the current turn to finish or stop it in Chat.', action: 'Open chat', panel: 'chat' };
  if (chat.pending.length) return { text: 'Finish or remove the queued prompts in Chat first.', action: 'Open chat', panel: 'chat' };
  return null;
}

function AccessHint({ id, reason }) {
  const { open, pick, access } = useStudio();
  if (!reason) return null;
  const { text, action, panel } = reason;
  return <div className="access-hint">
    <span id={id} role="status">{text}</span>
    {action && <button type="button" className="tb-btn" onClick={panel === 'folder' ? pick
      : panel === 'status' ? () => access.run('access.status') : () => open(panel)}>{action}</button>}
  </div>;
}

const repository = 'github.com/devtonic0/devtonic-suite';
const koyeb = new URLSearchParams({
  type: 'git', repository, branch: 'main', name: 'devtonic-relay', builder: 'dockerfile', ports: '8080;http;/',
});

function RelaySetup() {
  const { act } = useStudio();
  const outside = (label, url) => <button type="button" className="tb-btn"
    onClick={() => act('ui.link', { url })}>{label} <ExternalLink size={12} aria-hidden="true" /></button>;
  return <details className="relay-setup">
    <summary>Create your own relay</summary>
    <p>Sign in with a host in your browser. Review pricing before deploying. Use one instance in one region.</p>
    <div className="relay-host">
      {outside('Render', `https://render.com/deploy?repo=https://${repository}`)}
      <p>Apply the Blueprint and open the service’s onrender.com URL. Free services can sleep.</p>
    </div>
    <div className="relay-host">
      {outside('Koyeb', `https://app.koyeb.com/deploy?${koyeb}`)}
      <p>Deploy the prefilled web service and open its koyeb.app URL.</p>
    </div>
    <div className="relay-host">
      <div>{outside('Fork on GitHub', `https://${repository}/fork`)}{outside('Railway', 'https://railway.com/new')}</div>
      <p>Fork Suite, select your fork under GitHub in Railway and deploy. Open Settings → Networking → Generate Domain.</p>
    </div>
    <p>Open the public HTTPS URL and choose <strong>Copy relay address</strong>. For the web app, open the same URL in Chrome on Android or Safari on iPhone and tap <strong>Open phone app</strong>. Only use a deployment you trust.</p>
  </details>;
}

export function AccessSettings({ saving }) {
  const { state, writing = {}, access } = useStudio();
  const { project } = state;
  const { full, count, phone, run, pending, failure } = access;
  const review = state.config?.['suite.review_tools'];
  const unavailable = count === null;
  const linked = canUnlink(phone);
  const reason = blocker(state, writing, saving);
  const phoneReason = reason || (state.workspace?.slot === 0
    ? { text: 'Reopen this folder and remember the workspace to link a phone.', action: 'Open folder', panel: 'folder' }
    : null);
  const fullReason = full ? null : unavailable && project
    ? { text: 'Cannot verify this folder’s permissions. Check the folder and profile.', action: 'Check again', panel: 'status' }
    : reason;
  const phoneHint = useId(), fullHint = useId();
  return <>
    <section className="route-card access-card" aria-label="Agent permissions">
      <h2><ShieldCheck size={16} /> Agent permissions</h2>
      {!project ? <p>Open a project to manage its permissions.</p>
        : unavailable ? <p role="status">Permissions unavailable. Saved rules and Full access cannot be verified.</p>
          : <><p>{full ? `Full access is on for this project tab. ${review ? 'Ask first' : 'Project access'} resumes when you turn it off.`
            : review ? 'Ask first is on. Review ordinary file and output requests unless a saved rule applies.'
            : 'Project access lets the model read and edit project files and receive checked output automatically. Commands that run code or discard work need permission.'}</p>
            <p>Change <strong>Review routine tools</strong> in Config → Agent. <strong>Always allow</strong> remembers a rule for this folder, profile and model. Command rules match exact arguments or shell text.</p></>}
      {project && !unavailable && <div className="access-row">
        <span>{count} saved {count === 1 ? 'rule' : 'rules'} · {project}</span>
        <button className="tb-btn" disabled={pending || !count} onClick={() => run('access.clear')}>Forget rules</button>
      </div>}
      {failure?.name === 'access.clear' && <p role="alert">{failure.message}</p>}
    </section>
    <section className="route-card access-card" aria-label="Link a phone">
      <h2><Smartphone size={16} /> Mobile companion</h2>
      {!linked && <p>Paste your relay’s public HTTPS or wss:// address in <strong>Link a phone</strong>, then scan the private code. When comparing codes, choose <strong>Allow project work</strong> to prompt workers and start chains or <strong>Share open workspaces</strong> to switch windows.</p>}
      <div className="access-row">
        <span role="status">{linkLabel(phone)}</span>
        {linked ? <button className="tb-btn" disabled={pending} onClick={() => run('phone.unlink')}>Unlink phone</button>
          : <button className="tb-btn" disabled={!!phoneReason || pending} aria-describedby={phoneReason ? phoneHint : undefined}
            title={phoneReason?.text || 'Enter a secure relay address'} onClick={() => run('phone.pair')}>Link a phone</button>}
      </div>
      {!linked && <AccessHint id={phoneHint} reason={phoneReason} />}
      {failure?.name.startsWith('phone.') && <p role="alert">{failure.message}</p>}
      {!linked && <RelaySetup />}
      {linked && phone !== 'unavailable' && <>
        <p><strong>{access.work ? 'Project work enabled' : 'Chat only'} · {access.windows ? 'All open workspaces' : 'This window only'}</strong></p>
        <p>New links show Tasks and can pause, resume or stop worker chains. {access.work && 'Every phone message can use project tools. Messages and workers follow desktop permissions and may incur charges. '}The phone cannot approve tools.</p>
        {typeof access.workerTitles === 'boolean' && <>
          <div className="access-row">
            <span role="status">Worker titles · {access.workerTitles ? 'Shared' : 'Hidden'}</span>
            {access.workerTitles
              ? <button className="tb-btn" disabled={pending} onClick={() => run('phone.hideWorkerTitles')}>Hide worker titles</button>
              : <button className="tb-btn" disabled={pending || !!reason} aria-describedby={reason ? phoneHint : undefined}
                onClick={() => run('phone.shareWorkerTitles')}>Share worker titles</button>}
          </div>
          {!access.workerTitles && <AccessHint id={phoneHint} reason={reason} />}
          <p>Share short titles from stage first lines and the current checklist item for recent and new runs.
            {' '}These can reveal a short prompt. Applies to {access.windows ? 'all shared windows and tabs, including later ones' : 'this project tab only'} until you hide titles, change this folder or close the linked tab.</p>
        </>}
        <p>{access.windows && 'Keep this window open to use the switcher. '}To change project work or workspace access, save your phone drafts, unlink and pair again.</p>
      </>}
      {phone === 'unavailable' ? <p role="alert">Check profile permissions and reopen Suite, or unlink to remove the saved pairing.</p>
        : <p>Your phone reconnects when you reopen this workspace window. Unlink to stop access. Full access is not required.</p>}
    </section>
    <section className="route-card access-card danger-card" aria-label="Danger zone">
      <h2><TriangleAlert size={16} /> Danger zone</h2>
      <div className="update-controls">
        <button role="switch" type="button" aria-label="Full access" aria-checked={full}
          disabled={!!fullReason || pending} aria-describedby={fullReason ? fullHint : undefined}
          title={fullReason?.text || (full ? 'Turn off Full access' : 'Review Full access for this project tab')}
          onClick={() => run('access.full', { enabled: !full })}>Full access
          <strong aria-hidden>{unavailable ? 'Unavailable' : full ? 'On · this tab' : 'Off'}</strong>
        </button>
      </div>
      <AccessHint id={fullHint} reason={fullReason} />
      {failure?.name === 'access.full' && <p role="alert">{failure.message}</p>}
      <p>Desktop chats and custom workers started here can run shell commands without asking. They run as you and can change files outside the project. Only enter a sudo password in the system prompt, never in Chat.</p>
      <p>Worker chains can start, accept changes and run full gates without asking. Workers and reviews may incur charges.</p>
      <p>Git actions can commit, push, publish to GitHub and merge pull requests without asking. Required checks and reviews still apply. GitHub account changes still ask.</p>
      <p>Also approves file edits, checked output and saved context. Phone project work can use Git setup. Phone work and saved queues can run builds including Make, but cannot request a general shell.</p>
      <p>Full access stays with this tab, even in the background. Changing its folder or closing it turns this off. Saved rules remain until you forget them. Chat only stays off-limits.</p>
    </section>
  </>;
}
