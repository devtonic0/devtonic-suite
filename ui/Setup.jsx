import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { ArrowLeft, ArrowRight, Check, ChevronRight, ExternalLink, KeyRound, LogIn, Server, UserRound } from 'lucide-react';
import { useStudio } from './bridge.js';
import { CatalogNotice, EndpointField, ModelField, ProviderField, modelDraft, resetCodex, useCatalog } from './ModelFields.jsx';
import LocalModels from './LocalModels.jsx';
import { connected, routeArgs, routeLocked, validEndpoint, validModel } from './model-options.mjs';
import logo from './logo-small.png';
import './setup.css';

const methods = [
  ['codex', LogIn, 'Connect ChatGPT / Codex', 'Use your ChatGPT subscription in the browser.'],
  ['key', KeyRound, 'Use an API key', 'Choose a provider and enter a key securely.'],
  ['local', Server, 'Use a local model', 'Find a model for this computer or connect a local server.'],
];

export default function Setup() {
  const { state: { setup, chat: { id, version } } } = useStudio();
  // Retire the request owner, not just the dialog. A phone switch must never
  // render the old draft in a new chat or let its late reply close a new wizard.
  return <SetupRequest key={`${id}:${version}`} scope={{ id, version }} firstRun={setup.firstRun} />;
}

function SetupRequest({ scope, firstRun }) {
  const [request, setRequest] = useState(null);
  useLayoutEffect(() => {
    function show(event) { setRequest(current => current || event.detail || {}); }
    window.addEventListener('studio:setup', show);
    return () => window.removeEventListener('studio:setup', show);
  }, []);
  useEffect(() => { if (firstRun) setRequest({}); }, [firstRun]);
  return request && <Wizard scope={scope} initial={request} onClose={() => setRequest(null)} />;
}

function Wizard({ scope, initial, onClose }) {
  const { state, writing, call, notify } = useStudio();
  const { setup, chat, project, workspace } = state;
  const { entries, error: catalogError } = useCatalog();
  const dialog = useRef(null);
  const heading = useRef(null);
  const [firstRun] = useState(setup.firstRun);
  const seed = entries.find(item => item.id === initial.provider);
  const [kind, setKind] = useState(seed?.kind || '');
  const [step, setStep] = useState(seed ? 1 : 0);
  const [manual, setManual] = useState(false);
  const [draft, setDraft] = useState(() => ({ ...modelDraft(seed, setup, chat), ...initial }));
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [canceling, setCanceling] = useState(false);
  const signingIn = busy === 'setup.codex';
  const locked = routeLocked(state, writing);
  const disabled = !!busy || locked;
  const providers = entries.filter(item => item.kind === kind);
  const entry = providers.find(item => item.id === draft.provider);
  const ready = connected(entry, setup);
  const local = kind === 'local';
  const codex = kind === 'codex';
  const save = routeArgs(scope, setup, entry, draft, true);
  const route = routeArgs(scope, setup, entry, draft);
  const title = step === 0 ? firstRun ? 'Welcome to Devtonic' : 'Set up chat'
    : step === 2 ? 'Choose a model' : local ? 'Local models' : codex ? 'Connect ChatGPT / Codex' : 'Connect with an API key';

  const loaded = React.useCallback(model => {
    setDraft({ provider: 'custom', model, endpoint: 'http://127.0.0.1:11434/v1' });
    setError('');
    setStep(2);
  }, []);

  useLayoutEffect(() => {
    const el = dialog.current;
    el.showModal();
    return () => el.close();
  }, []);
  useLayoutEffect(() => { heading.current.focus(); }, [step, signingIn]);
  function go(next) {
    setError('');
    setStep(next);
  }
  function choose(method, imported) {
    const available = entries.filter(item => item.kind === method);
    const selected = available.find(item => item.id === (imported?.provider || setup.provider)) || available[0];
    if (!selected) return;
    setKind(method);
    setManual(false);
    setDraft({ ...modelDraft(selected, setup, chat), ...imported });
    go(1);
  }
  async function run(action, args) {
    if (disabled) return;
    setError('');
    setBusy(action);
    try {
      const result = await call(action, args);
      if (result === false) return;
      if (action === 'setup.import') {
        const match = entries.find(item => item.id === result?.provider);
        if (!match || !validModel(result.model)) return setError('Those IDs are unavailable here. Choose a supported provider instead.');
        choose(match.kind, { provider: match.id, model: result.model });
      } else if (action === 'setup.codex' || action === 'setup.key') {
        if (action === 'setup.codex') resetCodex();
        // The refreshed native snapshot may commit on a later React render.
        // Never enable Save from the action result alone.
        go(2);
      } else {
        onClose();
        if (action === 'setup.save') notify('Profile default saved. Workspace pins and chat overrides are unchanged.');
        if (action === 'chat.pinModel') notify(workspace?.slot ? 'Model pinned to this workspace.'
          : 'Model pinned until you leave this temporary workspace.');
      }
    } catch (err) { setError(err.message); }
    finally { setBusy(''); setCanceling(false); }
  }
  async function cancelSignIn() {
    if (canceling) return;
    setCanceling(true);
    try { await call('setup.cancel'); }
    catch (err) { setError(err.message); setCanceling(false); }
    // Only the original sign-in request may release the dialog.
  }
  function dismiss() {
    if (busy) return;
    if (!firstRun) onClose();
    else if (step) go(step - 1);
    else dialog.current.querySelector('[data-action="skip"]')?.focus();
  }
  return <dialog className="setup-tour" ref={dialog} aria-labelledby="setup-title" data-step={step}
    onCancel={e => { e.preventDefault(); dismiss(); }} onKeyDown={e => e.stopPropagation()}>
    <div className="tour-grid">
      <aside>
        <div className="tour-brand"><img src={logo} alt="" />Devtonic</div>
        <ol>{['Welcome', local && step ? 'Library' : 'Account', 'Model'].map((label, i) =>
          <li key={i} aria-current={i === step ? 'step' : undefined} className={step > i ? 'done' : ''}>
            <span>{step > i ? <Check size={14} /> : i + 1}</span>{label}
          </li>)}</ol>
        <div className="tour-home">Profiles stay separate in <code>~/.devtonic</code></div>
      </aside>
      <section>
        <div className="tour-kicker"><UserRound size={13} />Profile · {setup.profile}</div>
        <h1 id="setup-title" tabIndex={-1} ref={heading}>{title}</h1>
        <div className="tour-body" key={step}>
          {step === 0 && <>
            <p>Choose how to use Chat, or work offline with the editor and project tools. You can return here from Settings.</p>
            <div className="tour-methods">{methods.map(([method, Icon, name, hint]) =>
              <button key={method} data-action={method} disabled={disabled || !entries.some(item => item.kind === method)} onClick={() => choose(method)}>
                <Icon size={19} /><span><strong>{name}</strong><small>{hint}</small></span><ChevronRight size={16} />
              </button>)}</div>
            {!entries.length ? <CatalogNotice error={catalogError} disabled={disabled} /> :
              <div className="tour-import"><button data-action="import" disabled={disabled} onClick={() => run('setup.import')}>
                Import model IDs from Hermes</button> · No credentials</div>}
          </>}
          {step === 1 && (signingIn ? <div className="tour-status" role="status">
            <strong>{canceling ? 'Canceling sign-in…' : 'Complete sign-in in your browser.'}</strong>
            <progress aria-label="Waiting for ChatGPT sign-in" />
            <p>Return here when you’re done. Devtonic will wait for the browser to finish.</p>
          </div> : local ? <>
            <div className="local-tabs" role="group" aria-label="Local model source">
              <button data-action="library" aria-pressed={!manual} onClick={() => setManual(false)}>Ollama library</button>
              <button data-action="manual" aria-pressed={manual} onClick={() => setManual(true)}>Custom server</button>
            </div>
            {manual ? <>
              <p>Enter the address of your own OpenAI-compatible server. No API key is needed.</p>
              <EndpointField value={draft.endpoint} disabled={disabled} onChange={endpoint => setDraft({ ...draft, endpoint })} />
            </> : <LocalModels disabled={disabled} onReady={loaded} />}
          </> : <>
            <p>{codex ? 'Sign in through your system browser with a ChatGPT account that includes Codex. This is separate from OpenAI API billing.'
              : 'Select a provider. Enter the key in Suite’s masked field, never in Chat.'}</p>
            {!codex && <ProviderField entries={providers} value={draft.provider} disabled={disabled}
              onChange={id => { setError(''); setDraft(modelDraft(providers.find(item => item.id === id), setup, chat)); }} />}
            <div className="tour-status">
              <strong>{ready ? codex ? 'ChatGPT sign-in saved' : 'API key saved · not verified' : codex ? 'Not signed in' : 'No key selected'}</strong>
              <p>{codex ? 'Sign-in is saved to this profile.' : 'Keys are saved to this profile without a test request.'}</p>
              <button className={ready ? '' : 'primary'} data-action={codex ? 'connect' : 'add-key'} disabled={disabled || !entry}
                onClick={() => codex ? run('setup.codex') : run('setup.key', { provider: entry.id })}>
                {codex ? <ExternalLink size={15} /> : <KeyRound size={15} />}
                {codex ? ready ? 'Reconnect ChatGPT / Codex' : 'Connect ChatGPT / Codex' : ready ? 'Replace API key' : 'Add API key'}
              </button>
            </div>
          </>)}
          {step === 2 && <>
            <p className="tour-provider">{entry?.label} · {local ? draft.endpoint : ready ? codex ? 'Sign-in saved' : 'Key saved · not verified' : 'Waiting for connection'}</p>
            <ModelField entry={entry} value={draft.model} disabled={disabled} onChange={model => setDraft({ ...draft, model })} />
            <p>{local ? manual ? 'Use the exact ID of a model available on your server.' : 'Ollama loaded the selected model. Confirm your choice below.'
              : 'Open the list for current suggestions or type an exact model ID. Access depends on your account.'}</p>
            <p>Save as default updates unpinned workspaces in <strong>{setup.profile}</strong>. No message is sent.
              {!!chat.turn && ' Changing models starts a fresh session without sending earlier messages.'}</p>
          </>}
        </div>
        {locked && <p role="status">Finish the current turn, queue, review or save first.</p>}
        {error && <p role="alert">{error}</p>}
        <footer>
          {signingIn ? <button data-action="cancel-sign-in" disabled={canceling} onClick={cancelSignIn}>Cancel sign-in</button> : <>
            {!!step && <button data-action="back" disabled={!!busy} onClick={() => go(step - 1)}><ArrowLeft size={14} />Back</button>}
            {!firstRun && <button data-action="cancel" disabled={!!busy} onClick={onClose}>Cancel</button>}
            {!step && firstRun && <button data-action="skip" disabled={disabled} onClick={() => run('setup.skip')}>Continue offline</button>}
            {step === 1 && (local ? manual : ready) && <button className="primary" data-action="next" disabled={disabled || (local && !validEndpoint(draft.endpoint))}
              onClick={() => go(2)}>Choose model <ArrowRight size={14} /></button>}
            {step === 2 && <>
              {!firstRun && project && route &&
                <button disabled={disabled} data-action="apply" onClick={() => run('chat.pinModel', route)}>Pin to workspace</button>}
              <button className="primary" data-action="save" disabled={disabled || !save} onClick={() => run('setup.save', save)}>Save as default</button>
            </>}
          </>}
        </footer>
      </section>
    </div>
  </dialog>;
}
