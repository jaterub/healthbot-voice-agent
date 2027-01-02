import { useCallback, useEffect, useRef, useState } from 'react';

export type Outcome = 'live' | 'booked' | 'provisional' | 'callback' | 'handed_off' | 'emergency' | 'resolved' | 'abandoned';
export interface User { staff_id: string; display_name: string; roles: string[] }
export interface Step {
  seq: number; turn: number; node: string; technical_status: string; business_result: string | null;
  phase_from: string; phase_to: string; duration_ms: number; model: string | null; input_tokens: number | null; output_tokens: number | null;
}
export interface CallRow {
  call_ref: string; started_at: string; outcome: Outcome; reason: string | null; language: string; has_problem: boolean; open_issues: number;
}
export interface TeamMessage { team_message_id: number; node: string | null; body: string; at: string; by: string }
export interface Issue {
  issue_id: number; kind: 'technical' | 'communication' | 'change'; title: string; call_ref: string | null; node: string | null;
  priority: 'normal' | 'high'; state: 'open' | 'resolved'; outcome: string | null; created_by_name: string; created_at: string;
  assigned_to: string | null; assigned_name: string | null; messages: number; thread?: TeamMessage[];
}
export interface Call extends CallRow {
  steps: Step[]; messages: { turn: number; author: 'patient' | 'assistant'; body: string }[];
  reviews: { node: string; verdict: 'clear' | 'problem'; by: string }[]; issues: Issue[]; threads: TeamMessage[]; text_hidden: boolean;
}
export interface Traffic {
  outcomes: { outcome: Outcome; calls: number }[]; phases: { phase: string; calls: number }[];
  nodes: { node: string; calls: number; p50_ms: number; p95_ms: number }[];
  results: { node: string; result: string; calls: number }[]; edges: { source: string; target: string; calls: number }[];
}
export interface Graph {
  graph_version: string;
  nodes: { id: string; label: string; kind: string; description: string }[];
  edges: { source: string; target: string; result: string }[];
}
export interface Case {
  case_id: string; type: string; reason: string; state: 'open' | 'resolved'; priority: string; name: string | null; phone: string | null;
  call_ref: string; created_at: string; assigned_to: string | null; assigned_name: string | null; outcome: string | null;
  appointment_start: string | null; waiting_for_database?: boolean;
}
export interface Answer<T> { technical_status: 'ok' | 'unavailable' | 'unconfirmed'; business_result: string | null; data: T }

let demoUser = sessionStorage.getItem('demo-user') ?? '';
export const actAs = (id: string) => { demoUser = id; sessionStorage.setItem('demo-user', id); };

// Under /app the service is one level up. A mobile shell would set its full address here.
export const SERVICE: string = import.meta.env.VITE_SERVICE ?? '../';

export async function plain<T>(path: string, method = 'GET', body?: object): Promise<T> {
  const response = await fetch(`${SERVICE}api/console/${path}`, {
    method, headers: { 'X-Demo-User': demoUser, ...(body && { 'Content-Type': 'application/json' }) }, body: body && JSON.stringify(body),
  });
  if (!response.ok) throw new Error(String(response.status));
  return await response.json() as T;
}

/** Every operation answers with the same envelope. Anything else counts as an outage. */
export async function request<T = Record<string, never>>(path: string, method = 'GET', body?: object): Promise<Answer<T>> {
  try {
    return await plain<Answer<T>>(path, method, body);
  } catch {
    return { technical_status: method === 'GET' ? 'unavailable' : 'unconfirmed', business_result: null, data: {} as T };
  }
}

/** Loads a path, again every `every` ms if given. A late answer never replaces a newer one. */
export function useLoad<T>(path: string | null, every = 0) {
  const [state, setState] = useState<{ path: string | null; answer: Answer<T> | null }>({ path: null, answer: null });
  const latest = useRef(0);
  const reload = useCallback(async () => {
    if (!path) return;
    const mine = ++latest.current;
    const answer = await request<T>(path);
    if (mine === latest.current) setState({ path, answer });
  }, [path]);
  useEffect(() => {
    void reload();
    const timer = every ? setInterval(() => { if (!document.hidden) void reload(); }, every) : undefined;
    return () => { clearInterval(timer); latest.current++; };
  }, [reload, every]);
  return { answer: state.path === path ? state.answer : null, reload };
}
