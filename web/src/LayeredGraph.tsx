import { type KeyboardEvent, useEffect, useRef, useState } from 'react';
import type { Graph, Step, Traffic } from './api';
import { TROUBLE } from './words';

// Names come from the service. Only the position of each node is decided here.
const PLACE: Record<string, [column: number, row: 1 | 2]> = {
  emergency_check: [0, 1], assistant: [1, 1], step_rejected: [1, 2], record_consent: [2, 1], enroll_patient: [3, 1], readback: [3, 2],
  find_slots: [4, 1], book_appointment: [5, 1], request_callback: [6, 1], offer_callback: [6, 2], flag_emergency: [7, 1],
};
const PHASES: Record<string, number> = { start: 0, consented: 2, eligible: 3, coverage_pending: 4, booked: 5, handoff: 6, emergency: 7 };
const STORES = ['Conversation', 'Step log', 'Consents', 'Patient and policy', 'Schedule', 'Visits', 'Cases', 'Emergency mark'];
const WRITES = new Set(['record_consent', 'enroll_patient', 'find_slots', 'book_appointment', 'request_callback', 'flag_emergency']);
const USUAL: [string, string][] = [
  ['emergency_check', 'assistant'], ['emergency_check', 'flag_emergency'], ['assistant', 'record_consent'], ['assistant', 'step_rejected'],
  ['assistant', 'offer_callback'], ['record_consent', 'enroll_patient'], ['readback', 'enroll_patient'], ['enroll_patient', 'find_slots'],
  ['find_slots', 'book_appointment'], ['offer_callback', 'request_callback'],
];
const LAYERS = { all: 'All layers', business: 'Business', graph: 'LangGraph', data: 'Data' };
type Layer = keyof typeof LAYERS;
const WIDTH = 108, HEIGHT = 44, TOP = 36, BOTTOM = 372;
const x = (column: number) => 10 + column * 124, middle = (column: number) => x(column) + WIDTH / 2;
const y = (row: 1 | 2) => (row === 1 ? 158 : 254);

function route(from: string, to: string): string {
  const [c1, r1] = PLACE[from], [c2, r2] = PLACE[to], y1 = y(r1), y2 = y(r2);
  if (r1 === r2 && c2 - c1 === 1) return `M${x(c1) + WIDTH} ${y1 + HEIGHT / 2}H${x(c2)}`;
  if (r1 === r2 && c2 - c1 === -1) return `M${x(c1)} ${y1 + HEIGHT / 2 + 9}H${x(c2) + WIDTH}`;
  if (r1 === r2) return `M${middle(c1)} ${y1}V${y1 - 13}H${middle(c2)}V${y2}`;
  if (c1 === c2) return r1 === 1 ? `M${middle(c1)} ${y1 + HEIGHT}V${y2}` : `M${middle(c1)} ${y1}V${y2 + HEIGHT}`;
  return r1 === 1 ? `M${middle(c1)} ${y1 + HEIGHT}V228H${middle(c2)}V${y2}` : `M${middle(c1)} ${y1}V236H${middle(c2)}V${y2 + HEIGHT}`;
}

/** The path of one call. The check and the assistant run on every message, so only their first visit is drawn. */
function pathOf(steps: Step[]): string[] {
  const path: string[] = [];
  for (const { node } of steps) {
    if ((node === 'emergency_check' || node === 'assistant') && path.includes(node)) continue;
    if (path.at(-1) !== node) path.push(node);
  }
  return path;
}

function twoLines(text: string): string[] {
  const lines = ['', ''];
  for (const word of text.split(' ')) {
    const next = `${lines[0]} ${word}`.trim();
    if (!lines[1] && next.length <= 13) lines[0] = next; else lines[1] = `${lines[1]} ${word}`.trim();
  }
  return lines.filter(Boolean);
}

function Box({ left, top, text, look, badge, onOpen }: { left: number; top: number; text: string; look: string; badge?: number; onOpen?: () => void }) {
  const lines = twoLines(text);
  const open = onOpen && {
    role: 'button', tabIndex: 0, 'aria-label': `Open ${text}`, onClick: onOpen,
    onKeyDown: (event: KeyboardEvent) => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); onOpen(); } },
  };
  return (
    <g className={`box ${look}`} {...open}>
      <rect x={left} y={top} width={WIDTH} height={HEIGHT} rx={8} />
      {lines.map((line, i) => <text key={i} x={left + WIDTH / 2} y={top + HEIGHT / 2 + (lines.length > 1 ? (i ? 13 : -3) : 5)}>{line}</text>)}
      {!!badge && <><circle cx={left + WIDTH - 2} cy={top + 1} r={12} /><text className="badge" x={left + WIDTH - 2} y={top + 5.5}>{badge}</text></>}
    </g>
  );
}

interface Props { graph: Graph; steps?: Step[]; traffic?: Traffic; picked: string | null; onPick: (node: string) => void; follow?: boolean }

/** One call if it gets steps, or the sum of many if it gets traffic. */
export function LayeredGraph({ graph, steps, traffic, picked, onPick, follow }: Props) {
  const [layer, setLayer] = useState<Layer>('all');
  const scroller = useRef<HTMLDivElement>(null);
  const label = (id: string) => graph.nodes.find((node) => node.id === id)?.label ?? id;
  const path = steps ? pathOf(steps) : [];
  const visits = new Map<string, number>(), phases = new Map<string, number>(), trouble = new Set<string>();
  let wires: { from: string; to: string; width: number }[];
  if (steps) {
    phases.set('start', 1);
    for (const step of steps) {
      visits.set(step.node, (visits.get(step.node) ?? 0) + 1);
      phases.set(step.phase_to, 1);
      if (TROUBLE.has(step.business_result ?? step.technical_status)) trouble.add(step.node);
    }
    wires = path.slice(1).map((to, i) => ({ from: path[i], to, width: 3.5 }));
  } else {
    for (const row of traffic?.nodes ?? []) visits.set(row.node, row.calls);
    for (const row of traffic?.phases ?? []) phases.set(row.phase, row.calls);
    const most = Math.max(1, ...(traffic?.nodes ?? []).map((row) => row.calls));
    wires = (traffic?.edges ?? []).map((row) => ({ from: row.source, to: row.target, width: 1.5 + (7 * row.calls) / most }));
  }
  wires = wires.filter(({ from, to }) => PLACE[from] && PLACE[to]);
  const moved = new Set((steps ?? []).filter((step) => step.phase_from !== step.phase_to).map((step) => `${step.node}>${step.phase_to}`));
  if (!steps) for (const edge of graph.edges) {
    const phase = edge.target.replace('phase:', '');
    if (edge.target.startsWith('phase:') && traffic?.results.some((row) => row.node === edge.source && row.result === edge.result)
      && !graph.edges.some((other) => other.source === edge.target && other.target === edge.source)) moved.add(`${edge.source}>${phase}`);
  }
  const current = steps?.at(-1)?.phase_to, last = path.at(-1), focus = picked ?? (follow ? last : null);
  const dim = (name: Layer) => (layer === 'all' || layer === name ? '' : 'dim');

  useEffect(() => {
    const box = scroller.current;
    if (!box || !focus || !PLACE[focus]) return;
    const scale = box.scrollWidth / 1010, left = x(PLACE[focus][0]) * scale;
    if (left < box.scrollLeft || left + WIDTH * scale > box.scrollLeft + box.clientWidth) box.scrollLeft = left - box.clientWidth / 2;
  }, [focus]);

  return (
    <div>
      <div className="row layers" role="group" aria-label="Layers of the graph">
        {(Object.keys(LAYERS) as Layer[]).map((name) => <button key={name} aria-pressed={layer === name} onClick={() => setLayer(name)}>{LAYERS[name]}</button>)}
      </div>
      <div className="scroll" ref={scroller}>
        <svg className="graph" viewBox="-2 -2 1010 440" role="group" aria-label="Layered graph">
          {([['business', 0, 98, 'Business: where the patient is'], ['graph', 108, 210, 'LangGraph: which node decides'], ['data', 328, 106, 'PostgreSQL: what is saved']] as const).map(([name, top, height, title]) => (
            <g key={name} className={`lane ${name} ${dim(name)}`}><rect x={0} y={top} width={1004} height={height} rx={10} /><text x={12} y={top + 20}>{title}</text></g>
          ))}
          <g className={`wires ${dim('graph')}`}>
            {USUAL.map(([from, to]) => <path key={`${from}>${to}`} d={route(from, to)} />)}
            {wires.map(({ from, to, width }, i) => <path key={i} className={`used ${trouble.has(to) ? 'bad' : ''}`} style={{ strokeWidth: width }} d={route(from, to)} />)}
          </g>
          <g className={`ties ${layer === 'all' ? '' : 'dim'}`}>
            {[...moved].map((key) => {
              const [node, phase] = key.split('>');
              if (!PLACE[node] || PHASES[phase] === undefined) return null;
              const [column, row] = PLACE[node], straight = column === PHASES[phase];
              return <path key={key} d={`M${middle(column)} ${y(row)}V${straight ? TOP + HEIGHT : `103H${middle(PHASES[phase])}V${TOP + HEIGHT}`}`} />;
            })}
            {[...visits.keys()].filter((node) => WRITES.has(node)).map((node) => <path key={node} d={`M${middle(PLACE[node][0])} ${y(1) + HEIGHT}V${BOTTOM}`} />)}
          </g>
          <g className={dim('business')}>
            {Object.entries(PHASES).map(([phase, column]) => (
              <Box key={phase} left={x(column)} top={TOP} text={label(`phase:${phase}`)} badge={steps ? undefined : phases.get(phase)}
                look={`${phases.has(phase) ? 'hit' : 'off'} ${current === phase ? 'current' : ''} ${phase === 'emergency' && phases.has(phase) ? 'bad' : ''}`} />
            ))}
          </g>
          <g className={dim('graph')}>
            {Object.entries(PLACE).map(([node, [column, row]]) => {
              const times = visits.get(node);
              return <Box key={node} left={x(column)} top={y(row)} text={label(node)} badge={steps && times === 1 ? undefined : times} onOpen={() => onPick(node)}
                look={`${times ? 'hit' : 'off'} ${trouble.has(node) ? 'bad' : ''} ${picked === node ? 'picked' : ''}`} />;
            })}
          </g>
          <g className={dim('data')}>
            {STORES.map((text, column) => (
              <Box key={text} left={x(column)} top={BOTTOM} text={text}
                look={`store ${column < 2 || [...visits.keys()].some((node) => WRITES.has(node) && PLACE[node][0] === column) ? 'hit' : 'off'}`} />
            ))}
          </g>
        </svg>
      </div>
    </div>
  );
}
