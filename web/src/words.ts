// What people read for each code of the service. An unknown code is shown as it is.
export const OUTCOMES: Record<string, string> = {
  live: 'In progress', booked: 'Visit booked', provisional: 'Provisional visit', callback: 'Passed to a person',
  handed_off: 'Needs a person, no message left', emergency: 'Emergency', resolved: 'Resolved', abandoned: 'Abandoned',
};
export const TONES: Record<string, string> = { live: 'live', booked: 'ok', resolved: 'ok', provisional: 'warn', callback: 'live', handed_off: 'warn', emergency: 'bad' };
export const REASONS: Record<string, string> = {
  no_insurance: 'No insurance', third_party: 'Someone else is calling', minor: 'Patient is a minor', payer_not_accepted: 'Insurance not accepted',
  coverage_inactive: 'Inactive policy', coverage_not_found: 'Policy not found', coverage_multiple: 'Several policies match',
  coverage_unavailable: 'Insurer did not answer', possible_duplicate: 'Possible duplicate record', identity_failed: 'Identity not verified',
  person_requested: 'Asked for a person', clinical_question: 'Clinical question', distress: 'Needs personal care',
  possible_emergency: 'Possible emergency', tool_down: 'Technical failure', other: 'Other reason',
};
export const RESULTS: Record<string, string> = {
  clear: 'no emergency', unclear: 'asks if it is happening now', emergency: 'emergency', reply: 'replies', step: 'asks for a step', asked: 'details read back',
  granted: 'agrees', refused: 'does not agree', active: 'active policy', coverage_pending: 'coverage not checked', inactive: 'inactive policy',
  payer_not_accepted: 'insurance not accepted', multiple: 'several policies match', needs_review: 'needs review', not_found: 'policy not found',
  not_found_twice: 'policy not found twice', found: 'openings found', none: 'no openings', booked: 'booked', slot_taken: 'time already taken',
  coverage_not_ok: 'coverage rejected', stop_booking: 'stops booking', offered: 'offers a person', saved: 'message saved', no_permission: 'no permission',
  flagged: 'flagged', unavailable: 'did not answer', unconfirmed: 'not confirmed', invalid_arguments: 'details missing or wrong',
  step_not_allowed: 'blocked by the graph', emergency_blocked: 'blocked by an emergency',
};
export const TROUBLE = new Set([
  'emergency', 'refused', 'coverage_pending', 'inactive', 'payer_not_accepted', 'multiple', 'needs_review', 'not_found', 'not_found_twice', 'none',
  'slot_taken', 'coverage_not_ok', 'flagged', 'unavailable', 'unconfirmed', 'step_not_allowed', 'emergency_blocked', 'invalid_arguments',
]);
export const KINDS: Record<string, string> = { technical: 'Technical', communication: 'Communication', change: 'Change request' };
export const ISSUE_OUTCOMES: Record<string, string> = { fixed: 'Fixed', rule_changed: 'Rule changed', known_limit: 'Known limit', not_a_problem: 'Not a problem' };
export const CASE_OUTCOMES: Record<string, string> = {
  contacted: 'Contacted', no_contact: 'Close without contact', referred_official: 'Referred to official channels', self_pay: 'Will self-pay',
  has_policy: 'Has a policy after all', declined: 'Not interested', confirmed: 'Confirm visit', cancelled: 'Cancel visit', approved: 'Approve change', rejected: 'Reject change',
};
export const say = (names: Record<string, string>, code: string | null | undefined) => (code ? names[code] ?? code : '');
export const short = (ref: string) => `C-${ref.slice(0, 4).toUpperCase()}`;
const clock = new Intl.DateTimeFormat('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZone: 'America/New_York' });
export const when = (value: string) => clock.format(new Date(value));
export const time = (ms: number) => (ms >= 1000 ? `${(ms / 1000).toFixed(1)} s` : `${Math.round(ms)} ms`);
