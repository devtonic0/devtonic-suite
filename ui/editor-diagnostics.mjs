import { ensureSyntaxTree, language, syntaxTree, syntaxTreeAvailable } from '@codemirror/language';
import { jsonParseLinter } from '@codemirror/lang-json';
import { forEachDiagnostic, linter, lintGutter, nextDiagnostic } from '@codemirror/lint';
import { activateHover, ViewPlugin } from '@codemirror/view';

export const errorLimit = 20;
const maxLength = 256 * 1024; // Same ceiling as the host; a paste may temporarily exceed it.
const delay = 300;

function problem(doc, from, to, message) {
  const line = doc.lineAt(from);
  // Highlight at least one whole character when possible. At EOL CodeMirror
  // shows a point marker rather than selecting the newline or the next line.
  if (from === to && from < line.to) to += line.text.codePointAt(from - line.from) > 0xffff ? 2 : 1;
  return { from, to: Math.min(line.to, to), severity: 'error', message, source: `Line ${line.number}` };
}

function syntaxMessage(doc, cursor) {
  const token = doc.sliceString(cursor.from, Math.min(cursor.to, cursor.from + 24)).trim();
  if (cursor.name === 'MismatchedCloseTag') return `Unmatched closing tag “${token}”.`;
  if (!token && /(?:^|[^=<>!])=\s*$/.test(doc.sliceString(Math.max(0, cursor.from - 80), cursor.from))) {
    return 'Expected a value after “=”.';
  }
  const parent = cursor.node.parent?.name || 'syntax';
  const context = parent.replace(/([a-z])([A-Z])/g, '$1 $2').toLowerCase();
  return token ? `Unexpected “${token}” in ${context}.`
    : `Incomplete ${context}. Check for a missing value or delimiter.`;
}

function onIdle(win, run) {
  if (win.requestIdleCallback && win.cancelIdleCallback) {
    const id = win.requestIdleCallback(run, { timeout: 250 });
    return () => win.cancelIdleCallback(id);
  }
  const id = win.setTimeout(run, 16);
  return () => win.clearTimeout(id);
}

// CodeMirror can stop 100k past the viewport. Only the debounced tree
// checker requests extra work, and only for the current document/grammar.
const grammarChanged = ({ startState, state }) => startState.facet(language) !== state.facet(language);
const maxSlices = 256; // Also stop if the parser never produces a complete tree.
const finishParsing = ViewPlugin.define(view => {
  let cancel, remaining = maxSlices;
  function schedule() {
    if (cancel || !remaining) return;
    const ticket = onIdle(view.dom.ownerDocument.defaultView, deadline => {
      if (cancel !== ticket) return;
      cancel = null;
      remaining--;
      const { state } = view;
      const budget = Math.max(1, Math.min(8, deadline?.timeRemaining() ?? 8));
      const tree = ensureSyntaxTree(state, state.doc.length, budget);
      if (!tree) return schedule();
      // Publish once at EOF. The linter's needsRefresh observes this change.
      if (tree !== syntaxTree(state)) view.dispatch({});
    });
    cancel = ticket;
  }
  function reset() {
    cancel?.();
    cancel = null;
    remaining = maxSlices;
  }
  return {
    schedule,
    update(update) {
      if (update.docChanged || grammarChanged(update)) reset();
    },
    destroy: reset,
  };
});

function treeErrors(view) {
  const { state } = view;
  const { doc } = state;
  if (!doc.length || doc.length > maxLength) return [];
  const tree = syntaxTree(state);
  // A viewport parse ends with synthetic recovery nodes. Wait for the real
  // end of the document instead of flagging an unfinished background parse.
  if (tree.length !== doc.length || !syntaxTreeAvailable(state)) {
    view.plugin(finishParsing)?.schedule();
    return [];
  }
  const errors = [];
  const cursor = tree.cursor();
  let through = -1;
  do {
    // HTML/XML retain mismatches as regular nodes, not recovery nodes.
    if (cursor.from <= through || (!cursor.type.isError && cursor.name !== 'MismatchedCloseTag')) continue;
    errors.push(problem(doc, cursor.from, cursor.to, syntaxMessage(doc, cursor)));
    through = doc.lineAt(cursor.from).to; // Collapse parser recovery cascades on this line.
  } while (errors.length < errorLimit && cursor.next());
  return errors;
}

const parseJSON = jsonParseLinter();
function jsonErrors(view) {
  const { state } = view;
  const { doc } = state;
  if (!doc.length || doc.length > maxLength) return [];
  const [error] = parseJSON(view);
  if (!error) return [];
  // WebKit and some V8 messages omit the position. Prefer the parser's first
  // recovery point to a misleading jump to the start of the file.
  let { from, message } = error;
  if (!from && !/at (?:position|line) \d+/.test(message)) {
    from = /unexpected end/i.test(message) ? doc.length : treeErrors(view)[0]?.from ?? 0;
  }
  return [problem(doc, from, from, message.slice(0, 180))];
}

const gutter = lintGutter();
export const jsonChecks = [gutter, linter(jsonErrors, { delay })];
export const syntaxChecks = [gutter, finishParsing, linter(treeErrors, { delay,
  needsRefresh: update => grammarChanged(update) ||
    (syntaxTree(update.startState) !== syntaxTree(update.state) && syntaxTreeAvailable(update.state)),
})];

function explain(view, from) {
  activateHover(view, from, 1, { until: tr => tr.docChanged || !!tr.selection });
}

export function nextError(view) {
  if (view.composing) return;
  view.focus();
  if (!nextDiagnostic(view)) explain(view, view.state.selection.main.from);
}

export function inspectError(view, target) {
  const marker = target.closest('.cm-lint-marker, .cm-lintRange-error, .cm-lintPoint');
  if (!marker || view.composing) return;
  // Clicking underlined text must leave the caret where the user put it.
  if (!marker.matches('.cm-lint-marker')) return explain(view, view.posAtDOM(marker));
  const { top, height } = marker.getBoundingClientRect();
  const line = view.lineBlockAtHeight(top + height / 2 - view.documentTop);
  let range;
  forEachDiagnostic(view.state, (_, from, to) => {
    if (!range && from >= line.from && from <= line.to) range = { anchor: from, head: to };
  });
  if (range) {
    view.dispatch({ selection: range, scrollIntoView: true });
    view.focus();
    explain(view, range.anchor);
  }
}
