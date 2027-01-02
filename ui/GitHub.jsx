import React from 'react';
import { Check, ExternalLink, GitMerge, GitPullRequest, Plus, RefreshCw, Sparkles, UserRound } from 'lucide-react';
import { GitAction } from './GitControls.jsx';

// Render remote text as text, never as active links in the privileged webview.
export function PullLink({ git, url, number }) {
  const repo = git.data?.github;
  const id = number ?? url?.split('/').at(-1);
  if (!/^[\w.-]+\/[\w.-]+$/.test(repo) || !/^[1-9]\d*$/.test(id)
    || url?.toLowerCase() !== `https://github.com/${repo}/pull/${id}`.toLowerCase()) return null;
  return <button className="icon-action git-link" type="button" aria-label={`Open PR #${id}`}
    disabled={git.waiting} title="Open in your browser" onClick={() => git.link(url)}>
    #{id} <ExternalLink size={13}/>
  </button>;
}

function Accounts({ git, hub }) {
  const { accounts, login } = hub;
  const names = [...new Set([login, ...accounts].filter(Boolean))];
  return <section className="git-accounts" aria-label="GitHub accounts">
    <div className="git-line">
      <h3><UserRound size={14}/>{login ? 'Accounts' : 'Not signed in'}</h3>
      <GitAction git={git} name="login" disabled={git.prDirty}>
        {login ? 'Add account' : 'Sign in with browser'}
      </GitAction>
    </div>
    {names.map(name => <div className="git-line" key={name}>
      <strong title={name}>{name}</strong>
      {name === login ? <span className="git-active"><Check size={13}/>Active</span>
        : <GitAction git={git} name="switchAccount" disabled={git.prDirty} fields={{ login: name }}
          aria-label={`Switch to ${name}`}>Switch</GitAction>}
      <GitAction git={git} name="logout" disabled={git.prDirty} fields={{ login: name }}
        aria-label={`Sign out ${name}`}>Sign out</GitAction>
    </div>)}
    {git.prDirty && <small>Finish or discard this pull request draft before changing accounts.</small>}
  </section>;
}

function PullForm({ git, login }) {
  const { data, panel: { pr }, edit, waiting, route, chat } = git;
  const update = patch => edit({ pr: { ...pr, ...patch } });
  const base = pr.base.trim();
  const wrongBase = !base || base === data.branch;
  const stale = (pr.title || pr.body) && (pr.snapshot !== data.snapshot || pr.sourceBase !== base
    || (pr.route && pr.route !== route));
  const model = chat.projectTools !== false && !chat.missing && [chat.provider, chat.model].every(value => value && value.toLowerCase() !== 'auto');
  const bound = { snapshot: data.snapshot, sourceBase: base, route: '' };
  function field(name) {
    return { value: pr[name], readOnly: waiting, autoComplete: 'off',
      onChange: e => update({ ...(!pr.title && !pr.body && bound), [name]: e.target.value }) };
  }
  return <section className="git-box git-pr-form" aria-label="New pull request">
    <h3><GitPullRequest size={15}/>New pull request</h3>
    <small>From <bdi>{data.branch}</bdi> as <bdi>{login}</bdi></small>
    <label>Base branch<input aria-label="Base branch" maxLength={200} spellCheck={false} {...field('base')} /></label>
    {wrongBase && <div className="git-warning">Choose a different branch as the base.</div>}
    <label>Title<input aria-label="PR title" maxLength={256} placeholder="What changed?" {...field('title')} /></label>
    <label>Description<textarea aria-label="PR body" maxLength={65536} placeholder="Summary and verification · Markdown" rows={5} {...field('body')} /></label>
    {stale && <div className="git-warning">The snapshot, base or chat changed. Review this draft before using it.
      <button className="icon-action" disabled={waiting || wrongBase} onClick={() => update(bound)}>Keep PR text</button>
    </div>}
    <div className="git-ai">
      <GitAction git={git} name="draftPr" disabled={!model || wrongBase || !!pr.title || !!pr.body} fields={{ base }}>
        <Sparkles size={14}/>Draft with AI
      </GitAction>
      <small>{!model ? 'Choose a specific model with project access in Chat.' : pr.title || pr.body ? 'Clear both fields to generate new text.'
        : git.full ? <span>Draft with AI immediately sends branch names, commit subjects and file statistics to <bdi>{chat.provider} / {chat.model}</bdi>. Charges may apply.</span>
        : <span>Preview what goes to <bdi>{chat.provider} / {chat.model}</bdi> first. You can edit the result.</span>}</small>
    </div>
    <label className="git-check"><input type="checkbox" aria-label="Draft pull request" disabled={waiting}
      checked={pr.draft} onChange={e => update({ draft: e.target.checked })} />Create as draft</label>
    <div className="git-line">
      <button className="tb-btn" disabled={waiting} onClick={() => edit({ pr: null })}>Discard</button>
      <GitAction git={git} name="createPr" className="tb-btn git-primary" disabled={stale || wrongBase || !pr.title.trim()}
        fields={{ title: pr.title.trim(), body: pr.body, draft: pr.draft, base, login }}>
        {pr.draft ? 'Create draft PR' : 'Create PR'}
      </GitAction>
    </div>
  </section>;
}

function Pull({ git, login, pull }) {
  const { number, title, head, base, oid, draft, mergeable, url } = pull;
  const ready = !draft && (mergeable === true || mergeable === 'MERGEABLE') && !!base
    && Number.isSafeInteger(number) && number > 0 && /^[a-f0-9]{40}$/i.test(oid);
  return <article className="git-pull">
    <div className="git-line"><strong dir="auto">{title}</strong><PullLink git={git} url={url} number={number}/></div>
    <div className="git-refs"><bdi>{head}</bdi> → <bdi>{base}</bdi></div>
    <div className="git-line">
      <small>#{number} · {draft ? 'Draft' : ready ? 'Mergeable' : mergeable === 'CONFLICTING' ? 'Conflicts' : 'Not ready'}</small>
      <GitAction git={git} name="mergePr" fields={{ number, oid, base, login }} disabled={!ready} aria-label={`Merge PR #${number}`}>
        <GitMerge size={13}/>Merge
      </GitAction>
    </div>
  </article>;
}

export default function GitHub({ git }) {
  const { data, panel: { pr, hub }, waiting, edit } = git;
  const canCreate = data.head && !data.detached;
  const initialBase = data.base || '';
  const start = () => edit({ pr: { title: '', body: '', base: initialBase, initialBase, draft: false, login: hub.login } });
  return <div className="git-scroll git-hub">
    <div className="git-line git-hub-head">
      <strong>{data.github || 'GitHub'}</strong>
      <GitAction git={git} name="github" aria-label="Refresh GitHub" title="Refresh accounts and open pull requests">
        <RefreshCw size={13}/>Refresh GitHub
      </GitAction>
    </div>
    {!hub && !waiting && <p>Refresh GitHub to load accounts and pull requests.</p>}
    {hub && !hub.available && !hub.message && <p>GitHub CLI unavailable. Install it, then refresh GitHub.</p>}
    {hub?.message && <p role="status">{hub.message}</p>}
    {hub?.available && <Accounts git={git} hub={hub}/>}
    {!data.github && <p>Set a GitHub origin in Git to work with pull requests.</p>}
    {data.github && hub?.available && hub.login && <>
      <div className="git-line git-pr-heading">
        <h3>Open pull requests <small>{hub.pulls.length}</small></h3>
        {!pr && <button className="tb-btn" aria-label="New PR" disabled={waiting || !canCreate} onClick={start}><Plus size={14}/>New PR</button>}
      </div>
      {!canCreate && <p>Choose a local branch with commits to open a pull request.</p>}
      {canCreate && pr?.login === hub.login && <PullForm git={git} login={hub.login}/>}
      {!pr && !hub.pulls.length && !hub.message && <p>No open pull requests.</p>}
      {hub.pulls.map(pull => <Pull key={pull.number} git={git} login={hub.login} pull={pull}/>)}
    </>}
  </div>;
}
