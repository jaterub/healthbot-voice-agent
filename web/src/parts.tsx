import { type FormEvent, type ReactNode, useState } from 'react';
import { type Answer, request } from './api';

export const Tag = ({ tone = '', children }: { tone?: string; children: ReactNode }) => <span className={`tag ${tone}`}>{children}</span>;
export const Title = ({ name, about, children }: { name: string; about: ReactNode; children?: ReactNode }) => (
  <div className="title"><div><h1>{name}</h1><p className="soft">{about}</p></div><div className="row">{children}</div></div>
);

/** An outage must never look like "there is nothing". */
export function Loaded<T>({ answer, children }: { answer: Answer<T> | null; children: (data: T, result: string) => ReactNode }) {
  if (!answer) return <p className="soft">Loading…</p>;
  if (answer.technical_status !== 'ok') return <p className="note bad" role="alert">The service cannot read this right now. Nothing is lost. Reload to try again.</p>;
  return <>{children(answer.data, answer.business_result ?? '')}</>;
}

const PROBLEMS: Record<string, string> = {
  blocked_personal_data: 'This looks like patient data. Remove it and use the call or issue number.',
  already_claimed: 'Someone else took it a moment ago.', already_resolved: 'Someone already closed it.',
  not_found: 'This no longer exists, or the call never reached this node.', conflict: 'The visit changed in the meantime. Check it before closing.',
  invalid_outcome: 'This outcome does not fit this case.',
};
/** Runs a change and explains, in words, why it did not go through. */
export function useAction(after: () => void) {
  const [problem, setProblem] = useState(''), [busy, setBusy] = useState(false);
  const run = async <T,>(path: string, body: object = {}, method = 'POST'): Promise<Answer<T> | null> => {
    setBusy(true);
    const answer = await request<T>(path, method, body);
    setBusy(false);
    const why = answer.technical_status !== 'ok' ? 'We could not confirm that it was saved. Reload and check before trying again.' : PROBLEMS[answer.business_result ?? ''] ?? '';
    setProblem(why);
    after();
    return why ? null : answer;
  };
  return { run, problem, busy };
}

export function Composer({ id, label, path, after }: { id: string; label: string; path: string; after: () => void }) {
  const [text, setText] = useState('');
  const { run, problem, busy } = useAction(after);
  const send = async (event: FormEvent) => {
    event.preventDefault();
    if (text.trim() && await run(path, { body: text.trim() })) setText('');
  };
  return (
    <>
      <form className="composer" onSubmit={send}>
        <label className="hidden" htmlFor={id}>{label}</label>
        <input id={id} value={text} onChange={(event) => setText(event.target.value)} placeholder={label} maxLength={1000} autoComplete="off" />
        <button className="main" disabled={busy}>Send</button>
      </form>
      {problem && <p className="problem" role="alert">{problem}</p>}
    </>
  );
}
