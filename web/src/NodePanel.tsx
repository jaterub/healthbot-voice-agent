import { useEffect } from 'react';
import type { Call, Graph, Traffic } from './api';
import { Composer, useAction } from './parts';
import { RESULTS, TROUBLE, say, short, time, when } from './words';

const KINDS: Record<string, string> = { tool: 'Operation', rule: 'Rule', human: 'Person', safety: 'Safety', conversation: 'Model, through LangChain' };

interface Props { node: string; graph: Graph; call?: Call; traffic?: Traffic; onClose: () => void; onChange: () => void }

export function NodePanel({ node, graph, call, traffic, onClose, onChange }: Props) {
  const about = graph.nodes.find((each) => each.id === node);
  const { run, problem, busy } = useAction(onChange);
  useEffect(() => {
    const close = (event: KeyboardEvent) => { if (event.key === 'Escape') onClose(); };
    addEventListener('keydown', close);
    return () => removeEventListener('keydown', close);
  }, [onClose]);
  const phases = graph.edges.filter((edge) => edge.target === node && edge.source.startsWith('phase:')).map((edge) => graph.nodes.find((each) => each.id === edge.source)?.label);
  const steps = call?.steps.filter((step) => step.node === node) ?? [];
  const turns = [...new Set(steps.map((step) => step.turn))].slice(-2);
  const said = call?.messages.filter((message) => turns.includes(message.turn)) ?? [];
  const verdict = call?.reviews.find((each) => each.node === node);
  const thread = call?.threads.filter((each) => each.node === node) ?? [];
  const issues = call?.issues.filter((each) => each.node === node) ?? [];
  const path = call && `calls/${call.call_ref}/nodes/${node}`;

  const raise = async () => {
    const answer = await run<{ issue_id: number }>('issues', { kind: 'communication', priority: 'high', title: `Review “${about?.label ?? node}” in call ${short(call!.call_ref)}`, call_ref: call!.call_ref, node });
    if (!answer) return;
    if (!verdict) await run(`${path}/review`, { verdict: 'problem' }, 'PUT');
    location.hash = `#/issues/team/${answer.data.issue_id}`;
  };

  return (
    <aside className="panel" aria-label="Node detail">
      <header><div><h2>{about?.label ?? node}</h2><p className="soft">{say(KINDS, about?.kind)}{call ? `, call ${short(call.call_ref)}` : ', last 7 days'}</p></div><button onClick={onClose}>Close</button></header>
      <p>{about?.description}</p>
      {call ? (steps.length ? <>
        <h3>What happened</h3>
        {steps.length > 4 && <p className="soft">The call came here {steps.length} times. These are the last four.</p>}
        <ul className="plain">{steps.slice(-4).map((step) => <li key={step.seq}><b>{say(RESULTS, step.business_result ?? step.technical_status)}</b> <span className="soft">message {step.turn}, {time(step.duration_ms)}</span></li>)}</ul>
        <h3>What was said at this step</h3>
        {said.length ? <Talk messages={said} /> : <p className="soft">The text is not saved. Only the steps are.</p>}
        <h3>Was it communicated well?</h3>
        <div className="row">
          <button disabled={busy} aria-pressed={verdict?.verdict === 'clear'} onClick={() => run(`${path}/review`, { verdict: 'clear' }, 'PUT')}>Yes, it is clear</button>
          <button disabled={busy} aria-pressed={verdict?.verdict === 'problem'} onClick={() => run(`${path}/review`, { verdict: 'problem' }, 'PUT')}>No, there is a problem</button>
        </div>
        {verdict && <p className="soft">Reviewed by {verdict.by}.</p>}
      </> : <p className="note">This call did not go through here.</p>) : (
        <><h3>How this node ends</h3><Bars rows={(traffic?.results ?? []).filter((row) => row.node === node).map((row) => [say(RESULTS, row.result), row.calls, TROUBLE.has(row.result)])} /></>
      )}
      <h3>Inside</h3>
      <dl><dt>Name in code</dt><dd><code>{node}</code></dd>{phases.length > 0 && <><dt>Allowed in</dt><dd>{phases.length > 5 ? 'Almost any phase' : phases.join(', ')}</dd></>}</dl>
      {issues.length > 0 && <><h3>Issues on this node</h3><div className="row">{issues.map((each) => <a key={each.issue_id} href={`#/issues/team/${each.issue_id}`}>INC-{each.issue_id}</a>)}</div></>}
      {call && steps.length > 0 && <>
        <h3>Talk about this node</h3>
        <Thread messages={thread} />
        <Composer id="node-message" label="Write to business or engineering" path={`${path}/messages`} after={onChange} />
        <button className="main" disabled={busy} onClick={raise}>Raise an issue to engineering</button>
      </>}
      {problem && <p className="problem" role="alert">{problem}</p>}
    </aside>
  );
}

export const Talk = ({ messages }: { messages: Call['messages'] }) => <div className="talk">{messages.map((message, i) => <p key={i} className={message.author}>{message.body}</p>)}</div>;
export const Thread = ({ messages }: { messages: Call['threads'] }) => (messages.length
  ? <ul className="thread">{messages.map((each) => <li key={each.team_message_id}><b>{each.by}</b> <span className="soft">{when(each.at)}</span><p>{each.body}</p></li>)}</ul>
  : <p className="soft">Nobody has written yet.</p>);
export function Bars({ rows }: { rows: [name: string, value: number, bad?: boolean][] }) {
  const most = Math.max(1, ...rows.map((row) => row[1]));
  return <div className="bars">{rows.map(([name, value, bad]) => <div key={name}><span>{name}</span><i><u className={bad ? 'bad' : ''} style={{ width: `${(100 * value) / most}%` }} /></i><b>{value}</b></div>)}</div>;
}
