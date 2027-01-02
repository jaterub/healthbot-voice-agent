import { type FormEvent, useEffect, useRef, useState } from 'react';
import { type Call, type CallRow, type Case, type Graph, type Issue, type Traffic, type User, SERVICE, useLoad } from './api';
import { LayeredGraph } from './LayeredGraph';
import { Bars, NodePanel, Talk, Thread } from './NodePanel';
import { Composer, Loaded, Tag, Title, useAction } from './parts';
import { CASE_OUTCOMES, ISSUE_OUTCOMES, KINDS, OUTCOMES, REASONS, RESULTS, TONES, TROUBLE, say, short, time, when } from './words';

const OutcomeTag = ({ call }: { call: CallRow }) => <><Tag tone={TONES[call.outcome]}>{say(OUTCOMES, call.outcome)}</Tag>{call.reason && <span className="soft"> {say(REASONS, call.reason)}</span>}</>;

function CallTable({ calls }: { calls: CallRow[] }) {
  if (!calls.length) return <p className="note">No calls here yet. Talk as a patient to create one.</p>;
  return (
    <table className="stack">
      <thead><tr><th>Call</th><th>When</th><th>Language</th><th>Result</th><th>Alerts</th></tr></thead>
      <tbody>{calls.map((call) => (
        <tr key={call.call_ref}>
          <td data-label="Call"><a href={`#/calls/${call.call_ref}`}>{short(call.call_ref)}</a></td><td data-label="When">{when(call.started_at)}</td>
          <td data-label="Language">{call.language === 'es' ? 'Spanish' : 'English'}</td><td data-label="Result"><OutcomeTag call={call} /></td>
          <td data-label="Alerts">{call.has_problem && <Tag tone="bad">Poorly communicated</Tag>} {call.open_issues > 0 && <Tag tone="warn">{call.open_issues} open</Tag>}</td>
        </tr>))}</tbody>
    </table>
  );
}

export function ControlCenter({ graph }: { graph: Graph }) {
  const { answer, reload } = useLoad<Traffic>('traffic', 10_000);
  const recent = useLoad<{ calls: CallRow[] }>('calls', 10_000), issues = useLoad<{ issues: Issue[] }>('issues', 10_000);
  const [picked, setPicked] = useState<string | null>(null);
  return <>
    <Title name="Control center" about="Demo Clinic, last 7 days. Invented patients only."><a className="button main" href="#/live">Talk as a patient</a></Title>
    <Loaded answer={answer}>{(traffic) => {
      const of = (...names: string[]) => traffic.outcomes.filter((row) => names.includes(row.outcome)).reduce((sum, row) => sum + row.calls, 0);
      const all = traffic.outcomes.reduce((sum, row) => sum + row.calls, 0), booked = of('booked');
      // Emergencies, abandoned and unfinished calls say nothing about whether a person was needed.
      const counted = all - of('live', 'emergency', 'abandoned');
      return <>
        <div className="figures">
          <div><strong>{counted ? `${Math.round((100 * booked) / counted)}%` : 'No data'}</strong><span>solved without a person</span></div>
          <div><strong>{booked}</strong><span>visits booked</span></div>
          <div><strong>{of('callback', 'handed_off', 'provisional')}</strong><span>calls that need a person</span></div>
          <div><strong>{of('emergency')}</strong><span>emergencies sent to 911 or 988</span></div>
        </div>
        <div className={picked ? 'stage open' : 'stage'}>
          <section><h2>Where calls go</h2><p className="soft">The number is how many calls went through. Open a node to see how it ends.</p>
            <LayeredGraph graph={graph} traffic={traffic} picked={picked} onPick={setPicked} /></section>
          {picked && <NodePanel node={picked} graph={graph} traffic={traffic} onClose={() => setPicked(null)} onChange={reload} />}
        </div>
      </>;
    }}</Loaded>
    <div className="columns"><section><h2>Needs attention</h2><Loaded answer={issues.answer}>{(data) => <IssueList issues={(data.issues ?? []).slice(0, 5)} />}</Loaded></section>
      <section><h2>Latest calls</h2><Loaded answer={recent.answer}>{(data) => <CallTable calls={(data.calls ?? []).slice(0, 6)} />}</Loaded></section></div>
  </>;
}

const FILTERS = ['', 'booked', 'provisional', 'callback', 'emergency', 'abandoned', 'live'];
export function Calls() {
  const [filter, setFilter] = useState('');
  const [before, setBefore] = useState<string[]>([]);
  const query = new URLSearchParams({ ...(filter && { outcome: filter }), ...(before.length && { before: before.at(-1)! }) });
  const { answer } = useLoad<{ calls: CallRow[]; next_before: string | null }>(`calls?${query}`, before.length ? 0 : 5_000);
  return <>
    <Title name="Calls" about="Open one to see its route, what was said and every step." />
    <div className="row filters">{FILTERS.map((name) => <button key={name} aria-pressed={filter === name} onClick={() => { setFilter(name); setBefore([]); }}>{name ? OUTCOMES[name] : 'All'}</button>)}</div>
    <Loaded answer={answer}>{(data) => <>
      <CallTable calls={data.calls ?? []} />
      <div className="row filters">{before.length > 0 && <button onClick={() => setBefore(before.slice(0, -1))}>Newer</button>}{data.next_before && <button onClick={() => setBefore([...before, data.next_before!])}>Older</button>}</div>
    </>}</Loaded>
  </>;
}

export function CallPage({ graph, callRef }: { graph: Graph; callRef: string }) {
  const [every, setEvery] = useState(3_000), [picked, setPicked] = useState<string | null>(null);
  const { answer, reload } = useLoad<{ call: Call }>(`calls/${callRef}`, every);
  const live = answer?.data.call?.outcome === 'live';
  useEffect(() => { if (answer?.business_result) setEvery(live ? 3_000 : 0); }, [answer, live]);
  return <Loaded answer={answer}>{({ call }, result) => (result !== 'found' ? <p className="note">This call does not exist.</p> : <>
    <Title name={`Call ${short(call.call_ref)}`} about={`${when(call.started_at)}, ${call.language === 'es' ? 'Spanish' : 'English'}`}><OutcomeTag call={call} /></Title>
    <div className={picked ? 'stage open' : 'stage'}>
      <div>
        <LayeredGraph graph={graph} steps={call.steps} picked={picked} onPick={setPicked} />
        <p className="soft">Open a node to see what happened, judge it and talk to the other team.</p>
        {call.issues.length > 0 && <div className="row"><b>Issues:</b>{call.issues.map((each) => <a key={each.issue_id} href={`#/issues/team/${each.issue_id}`}>INC-{each.issue_id}</a>)}</div>}
        <div className="columns even">
          <section><h2>Conversation</h2>{call.messages.length ? <>{call.text_hidden && <p className="soft">Patient details are hidden for your role.</p>}<Talk messages={call.messages} /></> : <p className="note">The text of this call is not saved. It is kept only when that option is on and the patient agreed.</p>}</section>
          <section><h2>Trace</h2><Trace call={call} onPick={setPicked} /></section>
        </div>
      </div>
      {picked && <NodePanel node={picked} graph={graph} call={call} onClose={() => setPicked(null)} onChange={reload} />}
    </div>
  </>)}</Loaded>;

  function Trace({ call, onPick }: { call: Call; onPick: (node: string) => void }) {
    const total = call.steps.reduce((sum, step) => sum + step.duration_ms, 0) || 1;
    let start = 0;
    return <div className="trace">{call.steps.map((step) => {
      const left = (100 * start) / total, code = step.business_result ?? step.technical_status;
      start += step.duration_ms;
      return <button key={step.seq} onClick={() => onPick(step.node)}>
        <span>{graph.nodes.find((node) => node.id === step.node)?.label ?? step.node}<small>{say(RESULTS, code)}{step.input_tokens ? `, ${step.input_tokens + (step.output_tokens ?? 0)} tokens` : ''}</small></span>
        <i><u className={TROUBLE.has(code) ? 'bad' : ''} style={{ marginLeft: `${Math.min(left, 99)}%`, width: `${Math.max((100 * step.duration_ms) / total, 1)}%` }} /></i><b>{time(step.duration_ms)}</b>
      </button>;
    })}</div>;
  }
}

/** The patient's side of the conversation, next to what it causes. */
export function Live({ graph }: { graph: Graph }) {
  const [callRef, setCallRef] = useState<string | null>(null), [said, setSaid] = useState<Call['messages']>([]);
  const [text, setText] = useState(''), [busy, setBusy] = useState(false), [failed, setFailed] = useState(false), [picked, setPicked] = useState<string | null>(null);
  const { answer, reload } = useLoad<{ call: Call }>(callRef && said.length > 1 ? `calls/${callRef}` : null, 2_000);
  const log = useRef<HTMLDivElement>(null);
  const call = answer?.business_result === 'found' ? answer.data.call : undefined;
  useEffect(() => { log.current?.scrollTo(0, log.current.scrollHeight); }, [said]);

  const send = async (message: string) => {
    if (!message.trim() || busy) return;
    setBusy(true); setFailed(false); setText('');
    const add = (author: 'patient' | 'assistant', body: string) => setSaid((before) => [...before, { turn: 0, author, body }]);
    add('patient', message);
    try {
      let ref = callRef;
      if (!ref) {
        const created = await fetch(`${SERVICE}api/chat/sessions`, { method: 'POST' });
        if (!created.ok) throw new Error('session');
        ref = (await created.json() as { call_ref: string }).call_ref;
        setCallRef(ref);
      }
      const response = await fetch(`${SERVICE}api/chat/sessions/${ref}/messages`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ text: message }) });
      if (!response.ok || !response.body) throw new Error('message');
      // One JSON object per line, each as soon as it exists: an emergency notice must not wait.
      const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
      for (let rest = ''; ;) {
        const { done, value } = await reader.read();
        if (done) break;
        const lines = (rest + value).split('\n');
        rest = lines.pop()!;
        for (const line of lines) {
          const event = JSON.parse(line) as { message?: string };
          if (event.message) add('assistant', event.message); else setFailed(true);
        }
      }
    } catch { setFailed(true); }
    setBusy(false);
    void reload();
  };
  const restart = () => {
    if (callRef) void fetch(`${SERVICE}api/chat/sessions/${callRef}/end`, { method: 'POST' }).catch(() => undefined);
    setCallRef(null); setSaid([]); setFailed(false); setPicked(null);
  };
  return <>
    <Title name="Live patient" about="Write as if you were the patient, with invented details only. The graph lights up as it happens."><button onClick={restart}>Start over</button></Title>
    <div className="live">
      <section className="phone">
        <p className="sos">Emergency: call <a href="tel:911">911</a>. Thinking about harming yourself: call or text <a href="tel:988">988</a>.</p>
        <div className="log" ref={log} aria-live="polite"><Talk messages={[{ turn: 0, author: 'assistant', body: 'Hello, this is Demo Clinic. I am an AI assistant, not a person. I can help you book a visit. Please use made-up details only. If this is an emergency, call 911.' }, ...said]} /></div>
        {failed && <p className="problem" role="alert">The assistant cannot continue. In a real emergency, call 911.</p>}
        {!said.length && <div className="row quick"><button onClick={() => send('Hello, I want to book a visit')}>Hello, I want to book a visit</button><button onClick={() => send('I have chest pain')}>I have chest pain</button></div>}
        <form className="composer" onSubmit={(event: FormEvent) => { event.preventDefault(); void send(text); }}>
          <label className="hidden" htmlFor="say">Patient message</label><input id="say" value={text} onChange={(event) => setText(event.target.value)} placeholder="Type a message" maxLength={1000} autoComplete="off" /><button className="main" disabled={busy}>Send</button>
        </form>
      </section>
      <section>
        <div className="row"><h2>Inside</h2>{call && <a href={`#/calls/${call.call_ref}`}>Open call {short(call.call_ref)}</a>}</div>
        <LayeredGraph graph={graph} steps={call?.steps ?? []} picked={picked} onPick={setPicked} follow />
      </section>
      {picked && <NodePanel node={picked} graph={graph} call={call} onClose={() => setPicked(null)} onChange={reload} />}
    </div>
  </>;
}

function IssueList({ issues, picked }: { issues: Issue[]; picked?: number }) {
  if (!issues.length) return <p className="note">No issues here.</p>;
  return <>{issues.map((issue) => (
    <a key={issue.issue_id} className="item" href={`#/issues/team/${issue.issue_id}`} aria-current={issue.issue_id === picked || undefined}>
      <b>{issue.title}</b><span className="soft">INC-{issue.issue_id}, {say(KINDS, issue.kind).toLowerCase()}, {issue.assigned_name ?? 'unassigned'}</span>{issue.priority === 'high' && issue.state === 'open' && <Tag tone="bad">High</Tag>}
    </a>))}</>;
}

export function Issues({ user, tab, id }: { user: User; tab: string; id?: string }) {
  const support = user.roles.includes('support');
  return <>
    <Title name="Issues" about="What needs someone: work between teams, and patients waiting for a person." />
    {support && <div className="row filters"><a className="button" aria-current={tab !== 'patients' || undefined} href="#/issues/team">Between teams</a><a className="button" aria-current={tab === 'patients' || undefined} href="#/issues/patients">Patients</a></div>}
    {tab === 'patients' && support ? <PatientCases user={user} /> : <TeamIssues user={user} id={id ? Number(id) : undefined} />}
  </>;
}

const StateFilter = ({ state, onChange }: { state: string; onChange: (state: string) => void }) => <div className="row filters">{[['open', 'Open'], ['resolved', 'Closed']].map(([key, name]) => <button key={key} aria-pressed={state === key} onClick={() => onChange(key)}>{name}</button>)}</div>;

function TeamIssues({ user, id }: { user: User; id?: number }) {
  const [state, setState] = useState('open'), [title, setTitle] = useState('');
  const list = useLoad<{ issues: Issue[] }>(`issues?state=${state}`, 5_000), one = useLoad<{ issue: Issue }>(id ? `issues/${id}` : null, 5_000);
  const reload = () => { void list.reload(); void one.reload(); };
  const { run, problem, busy } = useAction(reload);
  const engineer = user.roles.includes('engineering');
  const ask = async (event: FormEvent) => {
    event.preventDefault();
    const answer = await run<{ issue_id: number }>('issues', { kind: 'change', title });
    if (answer) { setTitle(''); setState('open'); location.hash = `#/issues/team/${answer.data.issue_id}`; }
  };
  return <div className="split">
    <section><StateFilter state={state} onChange={setState} /><Loaded answer={list.answer}>{(data) => <IssueList issues={data.issues ?? []} picked={id} />}</Loaded>
      <form className="ask" onSubmit={ask}><label htmlFor="change">Ask engineering for a change</label><input id="change" value={title} onChange={(event) => setTitle(event.target.value)} minLength={4} maxLength={120} required autoComplete="off" placeholder="For example, offer only afternoons if asked" /><button disabled={busy}>Send request</button></form></section>
    <section>{problem && <p className="problem" role="alert">{problem}</p>}
      {!id ? <p className="soft">Pick an issue to read it.</p> : <Loaded answer={one.answer}>{({ issue }, result) => (result !== 'found' ? <p className="note">This issue does not exist.</p> : <>
        <h2>{issue.title}</h2>
        <div className="row"><Tag>INC-{issue.issue_id}</Tag><Tag>{say(KINDS, issue.kind)}</Tag><Tag tone={issue.state === 'resolved' ? 'ok' : 'warn'}>{issue.state === 'resolved' ? say(ISSUE_OUTCOMES, issue.outcome) : issue.assigned_to ? 'In progress' : 'Open'}</Tag>{issue.priority === 'high' && <Tag tone="bad">High priority</Tag>}</div>
        <dl><dt>Raised by</dt><dd>{issue.created_by_name}, {when(issue.created_at)}</dd><dt>Owner</dt><dd>{issue.assigned_name ?? 'Nobody yet'}</dd>{issue.call_ref && <><dt>Call</dt><dd><a href={`#/calls/${issue.call_ref}`}>{short(issue.call_ref)}</a></dd></>}</dl>
        {issue.state === 'open' && (engineer ? <div className="row">
          {!issue.assigned_to && <button className="main" disabled={busy} onClick={() => run(`issues/${issue.issue_id}/claim`)}>Take it</button>}
          {issue.assigned_to === user.staff_id && Object.entries(ISSUE_OUTCOMES).map(([outcome, name]) => <button key={outcome} disabled={busy} onClick={() => run(`issues/${issue.issue_id}/resolve`, { outcome })}>{name}</button>)}
          {issue.assigned_to && <button disabled={busy} onClick={() => run(`issues/${issue.issue_id}/release`)}>Release</button>}
        </div> : <p className="note">Engineering takes it and closes it. You can follow it and write here.</p>)}
        <h3>Conversation between teams</h3><Thread messages={issue.thread ?? []} /><Composer key={id} id="issue-message" label="Reply" path={`issues/${issue.issue_id}/messages`} after={reload} />
      </>)}</Loaded>}</section>
  </div>;
}

function outcomesFor(one: Case): string[] { // same closed lists as the database constraint case_outcome_valid
  if (one.type === 'provisional') return ['confirmed', 'cancelled'];
  if (one.type === 'correction') return ['approved', 'rejected'];
  if (one.reason === 'no_insurance') return ['referred_official', 'self_pay', 'has_policy', 'declined', 'no_contact'];
  if (one.reason === 'possible_emergency' && one.phone) return ['contacted'];
  return ['contacted', 'no_contact'];
}

function PatientCases({ user }: { user: User }) {
  const [state, setState] = useState('open'), [picked, setPicked] = useState<string | null>(null), [cancelling, setCancelling] = useState(false);
  const { answer, reload } = useLoad<{ cases: Case[]; sources: Record<string, string> }>(`cases?state=${state}`);
  const { run, problem, busy } = useAction(reload);
  return <Loaded answer={answer}>{({ cases, sources }) => {
    const one = cases.find((each) => each.case_id === picked) ?? cases[0];
    const close = (outcome: string) => { setCancelling(false); void run(`cases/${one.case_id}/resolve`, { outcome }); };
    return <>{Object.values(sources).includes('unavailable') && <p className="note bad" role="alert">Part of the list cannot be read right now. Some cases may be missing.</p>}
      <div className="split"><section><StateFilter state={state} onChange={(next) => { setState(next); setPicked(null); }} />
        {cases.length ? cases.map((each) => <button key={each.case_id} className="item" aria-pressed={each === one} onClick={() => { setPicked(each.case_id); setCancelling(false); }}><b>{say(REASONS, each.reason)}</b><span className="soft">{when(each.created_at)}, {each.assigned_name ?? 'unassigned'}</span>{each.priority === 'urgent' && <Tag tone="bad">Possible emergency</Tag>}</button>) : <p className="note">No cases here.</p>}</section>
        {one && <section>{problem && <p className="problem" role="alert">{problem}</p>}<h2>{say(REASONS, one.reason)}</h2>
          <dl><dt>Patient</dt><dd>{one.name ?? 'Not given'}</dd><dt>Phone</dt><dd>{one.phone ?? 'Not given'}</dd><dt>Call</dt><dd><a href={`#/calls/${one.call_ref}`}>{short(one.call_ref)}</a></dd>{one.appointment_start && <><dt>Visit</dt><dd>{when(one.appointment_start)}</dd></>}<dt>Owner</dt><dd>{one.assigned_name ?? 'Nobody yet'}</dd>{one.outcome && <><dt>Outcome</dt><dd>{say(CASE_OUTCOMES, one.outcome)}</dd></>}</dl>
          {one.waiting_for_database ? <p className="note">Waiting for the database. You can call now, and close it once the database is back.</p> : one.state === 'open' && <div className="row">
            {!one.assigned_to && <button className="main" disabled={busy} onClick={() => run(`cases/${one.case_id}/claim`)}>Take it</button>}
            {one.assigned_to === user.staff_id && outcomesFor(one).map((outcome) => <button key={outcome} disabled={busy} onClick={() => (outcome === 'cancelled' ? setCancelling(true) : close(outcome))}>{say(CASE_OUTCOMES, outcome)}</button>)}
            {one.assigned_to && <button disabled={busy} onClick={() => run(`cases/${one.case_id}/release`)}>Release</button>}</div>}
          {cancelling && <div className="note"><p>The patient gets no notice. Have you called them?</p><button onClick={() => close('cancelled')}>Yes, cancel the visit</button></div>}
        </section>}</div></>;
  }}</Loaded>;
}

export function Engineering({ graph }: { graph: Graph }) {
  const { answer } = useLoad<Traffic>('traffic', 10_000);
  return <><Title name="Engineering" about="How long each node takes and what fails. Last 7 days." />
    <Loaded answer={answer}>{(traffic) => {
      const failures = traffic.results.filter((row) => ['unavailable', 'unconfirmed', 'step_not_allowed', 'coverage_pending'].includes(row.result));
      const name = (id: string) => graph.nodes.find((node) => node.id === id)?.label ?? id;
      return <div className="columns even"><section><h2>Slowest nodes</h2>{traffic.nodes.length ? <table><thead><tr><th>Node</th><th>Usual</th><th>Slowest 5%</th></tr></thead><tbody>{[...traffic.nodes].sort((a, b) => b.p95_ms - a.p95_ms).map((row) => <tr key={row.node}><td>{name(row.node)}</td><td>{time(row.p50_ms)}</td><td>{time(row.p95_ms)}</td></tr>)}</tbody></table> : <p className="note">No calls yet.</p>}</section>
        <section><h2>Technical failures and blocked steps</h2>{failures.length ? <Bars rows={failures.map((row) => [`${name(row.node)}: ${say(RESULTS, row.result)}`, row.calls, true])} /> : <p className="note">None in the last 7 days.</p>}<p className="soft">Graph version {graph.graph_version}</p><p><a href="../console.html#casos">Run the use case tests</a></p></section></div>;
    }}</Loaded></>;
}
