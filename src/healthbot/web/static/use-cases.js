// Use case tab. The console frame calls mountUseCases(container, { user }), where user is the X-Demo-User value.
// The diagram and the node names come from the server; only result codes are translated here.

const API = "/api/console/use-cases";
const KINDS = {
  phase: ["Fase", "#ffffff", "#5a6472"],
  conversation: ["Conversación", "#e3edfd", "#1f5fbf"],
  rule: ["Regla", "#f1eafc", "#6b3fb5"],
  tool: ["Operación", "#fff3d6", "#97690a"],
  human: ["Persona", "#fde5d6", "#b04a10"],
  safety: ["Seguridad", "#fde3e1", "#b3261e"],
};
const RESULTS = {
  active: "póliza activa", asked: "datos leídos al paciente", booked: "cita reservada", callback: "recado para una persona",
  clear: "sin emergencia", coverage_not_ok: "cobertura no válida", coverage_pending: "cobertura pendiente",
  emergency: "emergencia", emergency_blocked: "bloqueado por emergencia", flagged: "emergencia marcada",
  found: "hay huecos", granted: "acepta", inactive: "póliza inactiva", invalid_arguments: "faltan datos o son incorrectos",
  key_conflict: "petición repetida con otros datos", multiple: "varias pólizas", needs_review: "necesita revisión",
  no_consent: "sin consentimiento", no_permission: "sin permiso para el recado", none: "no hay huecos",
  not_found: "póliza no encontrada", not_found_twice: "póliza no encontrada dos veces", not_verified: "sin identificar",
  offered: "ofrecido", payer_not_accepted: "seguro no aceptado", refused: "no acepta", reply: "responde al paciente",
  resolved: "resuelto", saved: "recado guardado", slot_taken: "hueco ocupado", step: "pide un paso",
  step_not_allowed: "paso no permitido", stop_booking: "deja de reservar", unavailable: "no disponible",
  unclear: "dudoso, se le pregunta",
  unconfirmed: "sin confirmar", ok: "correcto", abandoned: "conversación sin terminar", handed_off: "pasa a una persona",
};
const say = (code) => RESULTS[code] ?? code;

function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter((child) => child != null));
  return node;
}

let mermaidReady;
function loadMermaid() {
  mermaidReady ??= new Promise((resolve, reject) => {
    const script = el("script", { src: new URL("vendor/mermaid/mermaid-13.0.0.min.js", import.meta.url).href });
    script.onload = () => {
      window.mermaid.initialize({ startOnLoad: false, securityLevel: "strict", theme: "neutral" });
      resolve(window.mermaid);
    };
    script.onerror = () => { mermaidReady = undefined; reject(new Error("mermaid")); };
    document.head.append(script);
  });
  return mermaidReady;
}

const allowedPhases = (diagram, id) =>
  diagram.edges.filter((e) => e.target === id && e.result === "allowed").map((e) => e.source);

/** Results of a node and where each one leads; null means that the phase does not change. */
export function resultsOf(diagram, id) {
  const results = new Map();
  for (const { source, target, result } of diagram.edges) {
    if (source === id && result !== "allowed") results.set(result, [...(results.get(result) ?? []), target]);
  }
  // The server draws "same phase" as one arrow back to every phase the step is allowed in.
  const allowed = allowedPhases(diagram, id).sort().join();
  return [...results].map(([result, targets]) => [result, targets.sort().join() === allowed ? null : targets[0]]);
}

/**
 * Mermaid text for the nodes a case needs. part "message" is what happens with every message;
 * part "steps" is how the conversation advances. Results that lead to the same place share one arrow.
 */
export function diagramText(diagram, expected, run, part) {
  const kind = Object.fromEntries(diagram.nodes.map((node) => [node.id, node.kind]));
  const inPart = (id) => (allowedPhases(diagram, id).length > 0) === (part === "steps");
  const steps = new Set([...expected, ...(run?.steps ?? []).map((step) => step.node)].filter(inPart));
  const allowedIn = new Set(diagram.edges.filter((e) => e.result === "allowed").map((e) => `${e.target}>${e.source}`));
  const edges = diagram.nodes.flatMap(({ id }) => resultsOf(diagram, id)
    .filter(([, target]) => target).map(([result, target]) => ({ source: id, target, result })));
  if (part === "steps") edges.unshift(...diagram.edges.filter((e) => e.result === "allowed"));

  const shown = new Set(steps);
  for (const { source, target } of edges) if (steps.has(source)) shown.add(target);
  if (part === "steps") shown.add("phase:start");
  const visible = edges.filter((e) => shown.has(e.source) && shown.has(e.target)
    && (steps.has(e.source) || (kind[e.source] === "phase" && steps.has(e.target))));

  const arrows = new Map();
  for (const { source, target, result } of visible) {
    const key = `${source}>${target}`;
    arrows.set(key, { source, target, results: [...(arrows.get(key)?.results ?? []), result] });
  }
  const passed = new Set(), taken = new Set();
  for (const step of run?.steps ?? []) {
    if (shown.has(step.node)) passed.add(step.node);
    if (part === "steps" && kind[`phase:${step.phase_from}`] && allowedIn.has(`${step.node}>phase:${step.phase_from}`)) {
      passed.add(`phase:${step.phase_from}`).add(`phase:${step.phase_to}`);
      taken.add(`phase:${step.phase_from}>${step.node}`);
      if (step.phase_from !== step.phase_to) taken.add(`${step.node}>phase:${step.phase_to}`);
    }
  }
  const checks = (run?.steps ?? []).filter((step) => step.node === "emergency_check").map((step) => step.business_result);
  if (checks.includes("clear")) taken.add("emergency_check>assistant");
  if (checks.includes("emergency")) taken.add("emergency_check>flag_emergency");
  if (passed.has("readback")) taken.add("assistant>readback");

  const name = (id) => id.replace(":", "__");
  const quote = (text) => `"${text.replaceAll('"', "'")}"`;
  const lines = ["flowchart TD"];
  for (const { id, label } of diagram.nodes) {
    if (!shown.has(id)) continue;
    lines.push(kind[id] === "phase" ? `${name(id)}([${quote(label)}])` : `${name(id)}[${quote(label)}]`);
    lines.push(`class ${name(id)} ${kind[id]}${passed.has(id) ? "Passed" : ""}`);
  }
  const strong = [];
  [...arrows.values()].forEach(({ source, target, results }, index) => {
    const more = results.length > 1 ? ` y ${results.length - 1} más` : "";
    const label = results[0] === "allowed" ? "" : `|${quote(say(results[0]) + more)}|`;
    lines.push(`${name(source)} -->${label} ${name(target)}`);
    if (taken.has(`${source}>${target}`)) strong.push(index);
  });
  for (const [id, [, fill, stroke]] of Object.entries(KINDS)) {
    lines.push(`classDef ${id} fill:${fill},stroke:${stroke},color:#1b2330`);
    lines.push(`classDef ${id}Passed fill:${fill},stroke:#1c7a3a,color:#1b2330,stroke-width:4px`);
  }
  if (strong.length) lines.push(`linkStyle ${strong.join(",")} stroke:#1c7a3a,stroke-width:4px`);
  return lines.join("\n");
}

export async function mountUseCases(container, { user }) {
  const request = async (path = "", options = {}) => {
    const response = await fetch(API + path, { ...options, headers: { "X-Demo-User": user } });
    if (!response.ok) throw new Error(String(response.status));
    return response.json();
  };
  container.className = "uc";
  container.replaceChildren(el("p", { textContent: "Cargando…" }));

  let catalogue;
  try {
    catalogue = await request();
  } catch (error) {
    const text = error.message === "403" ? "Tu rol no puede ver los casos de uso."
      : error.message === "401" ? "No has iniciado sesión." : "No se han podido leer los casos de uso.";
    container.replaceChildren(
      el("p", { textContent: text, role: "alert" }),
      el("button", { className: "uc-run", textContent: "Reintentar", onclick: () => mountUseCases(container, { user }) }),
    );
    return;
  }

  const nodes = Object.fromEntries(catalogue.diagram.nodes.map((node) => [node.id, node]));
  const label = (id) => nodes[id]?.label ?? id;
  const phase = (id) => label(`phase:${id}`);
  const runs = {}; // last run of each case, on this page
  let current = catalogue.cases[0]; // the chosen case; undefined while showing a chat conversation
  let shown; // the run on screen
  let history = [], drawing = 0, choice = 0;

  const list = el("div"), title = el("h2");
  const diagrams = { steps: el("div", { className: "uc-diagram" }), message: el("div", { className: "uc-diagram" }) };
  const detail = el("section", { className: "uc-box" }), result = el("div"), past = el("section", { className: "uc-box uc-history" });
  const note = el("p", { className: "uc-muted", textContent: "Usa un modelo simulado: comprueba el recorrido, no si el modelo real entiende al paciente." });
  const status = el("p", { className: "uc-state", role: "status" });
  const button = el("button", { className: "uc-run", textContent: "Probar caso", onclick: () => test(current) });
  const legend = el("div", { className: "uc-legend" }, ...Object.values(KINDS).map(([text, fill, stroke]) => {
    const mark = el("i");
    mark.style.background = fill;
    mark.style.borderColor = stroke;
    return el("span", {}, mark, text);
  }));
  container.replaceChildren(
    el("h1", { textContent: "Casos de uso" }),
    el("p", { className: "uc-muted", textContent: "Pacientes ficticios. Las pruebas no ocupan huecos ni crean clientes o incidencias." }),
    el("div", { className: "uc-columns" },
      el("section", { className: "uc-box" }, el("h2", { textContent: "Casos" }), list),
      el("section", { className: "uc-box" },
        el("div", { className: "uc-bar" }, title, button),
        note,
        status,
        el("h3", { textContent: "Cómo avanza la conversación" }), diagrams.steps,
        el("h3", { textContent: "Qué pasa con cada mensaje" }), diagrams.message, legend),
      detail),
    result, past,
  );

  /** A saved run has no conversation, and the position of the first different node is worked out here. */
  function fromSaved(run) {
    const expected = catalogue.cases.find((item) => item.id === run.use_case)?.expected_nodes ?? [];
    const old = run.graph_version !== catalogue.graph_version;
    const taken = run.steps?.map((step) => step.node) ?? [];
    let diverged = null;
    if (run.steps && run.matched_expected === false && !old && !run.incomplete) {
      const at = Array.from({ length: Math.max(taken.length, expected.length) }).findIndex((_, i) => taken[i] !== expected[i]);
      diverged = at < 0 ? null : at + 1;
    }
    return { ...run, old, outcome: run.result, matched: run.matched_expected, diverged_at: diverged };
  }

  function verdict(run) {
    if (run.incomplete) return el("span", { className: "uc-bad", textContent: "Registro incompleto" });
    if (run.status === "running") return el("span", { className: "uc-state", textContent: "En curso" });
    if (run.matched == null) return el("span", { className: "uc-state", textContent: "Sin camino esperado" });
    if (!run.matched && !run.steps) return el("span", { className: "uc-bad", textContent: "No coincide con lo esperado" });
    return compared(run);
  }

  const compared = (run) => run.matched
    ? el("span", { className: "uc-ok", textContent: "Coincide con lo esperado" })
    : el("span", { className: "uc-bad", textContent: run.diverged_at
      ? `Se separa en el paso ${run.diverged_at}` : `Termina en «${say(run.outcome)}», no en lo esperado` });

  function showList() {
    list.replaceChildren(...catalogue.cases.map((item) => {
      const last = runs[item.id] ?? history.find((run) => run.use_case === item.id);
      const option = el("button", { className: "uc-case", onclick: () => choose(item) },
        el("span", { textContent: item.title.es }),
        last ? verdict(last) : el("span", { className: "uc-state", textContent: "Sin pruebas recientes" }));
      option.setAttribute("aria-pressed", String(item === current));
      return option;
    }));
  }

  function showNode(id) {
    const node = nodes[id];
    const results = resultsOf(catalogue.diagram, id);
    const allowed = allowedPhases(catalogue.diagram, id);
    const steps = (shown?.steps ?? []).filter((step) => step.node === id);
    detail.replaceChildren(
      el("h2", { textContent: node.label }),
      el("p", { className: "uc-muted", textContent: node.kind === "phase" ? "Fase de la conversación" : `${KINDS[node.kind]?.[0] ?? node.kind} · ${id}` }),
      node.description ? el("p", { textContent: node.description }) : null,
      allowed.length ? el("p", { textContent: `Se permite en: ${allowed.map(label).join(", ")}.` }) : null,
      results.length ? el("p", {}, el("b", { textContent: "Resultados posibles" })) : null,
      results.length ? el("ul", {}, ...results.map(([code, target]) => el("li", { textContent: `${say(code)} → ${target ? label(target) : "sigue en la misma fase"}` }))) : null,
      steps.length ? el("p", {}, el("b", { textContent: "En esta ejecución" })) : null,
      steps.length ? el("ul", {}, ...steps.map((s) => el("li", { textContent: `Paso ${s.seq}: ${say(s.business_result ?? s.technical_status)}, ${s.duration_ms} ms` }))) : null,
    );
  }

  async function draw() {
    const turn = ++drawing;
    const run = shown?.old ? undefined : shown; // its route may not exist in the graph of today
    try {
      const mermaid = await loadMermaid();
      for (const [part, box] of Object.entries(diagrams)) {
        const text = diagramText(catalogue.diagram, current?.expected_nodes ?? [], run, part);
        const { svg } = await mermaid.render(`uc-${part}-${turn}`, text);
        if (turn !== drawing) return; // another case was chosen meanwhile
        box.innerHTML = svg; // built by Mermaid in strict mode, from codes and labels of our own server
        for (const node of box.querySelectorAll("g.node")) makeClickable(node, node.dataset.id.replace("__", ":"));
      }
    } catch {
      if (turn !== drawing) return;
      diagrams.message.replaceChildren();
      diagrams.steps.replaceChildren(el("p", { textContent: "No se ha podido dibujar el diagrama. La prueba y sus pasos sí funcionan." }));
    }
  }

  function makeClickable(node, id) {
    node.setAttribute("tabindex", "0");
    node.setAttribute("role", "button");
    node.setAttribute("aria-label", label(id));
    node.addEventListener("click", () => showNode(id));
    node.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") { event.preventDefault(); showNode(id); }
    });
  }

  function showResult() {
    const run = shown;
    if (!run) {
      result.replaceChildren();
      return;
    }
    const rows = run.steps.map((step) => el("tr", { className: step.seq === run.diverged_at ? "uc-diverged" : "" },
      el("td", { textContent: step.seq }), el("td", { textContent: step.turn }),
      el("td", {}, el("button", { className: "uc-link", textContent: label(step.node), onclick: () => showNode(step.node) })),
      el("td", { textContent: say(step.business_result ?? step.technical_status) + (step.error_type ? ` (${step.error_type})` : "") }),
      el("td", { textContent: step.phase_from === step.phase_to ? phase(step.phase_to) : `${phase(step.phase_from)} → ${phase(step.phase_to)}` }),
      el("td", { textContent: `${step.duration_ms} ms` }), el("td", { textContent: step.attempts })));
    const expected = run.diverged_at && current?.expected_nodes[run.diverged_at - 1];
    result.replaceChildren(el("div", { className: "uc-result" },
      el("section", { className: "uc-box" },
        el("h2", { textContent: "Por dónde ha pasado" }),
        el("p", {}, verdict(run), run.outcome ? ` · Resultado: ${say(run.outcome)}` : ""),
        run.old ? el("p", { textContent: "Se ejecutó con una versión anterior del diagrama, así que el camino no se marca." }) : null,
        run.incomplete ? el("p", { textContent: "Algún paso no se pudo guardar. Puede faltar en la lista." }) : null,
        run.diverged_at ? el("p", { textContent: expected ? `Se esperaba «${label(expected)}».` : "No se esperaban más pasos." }) : null,
        el("div", { className: "uc-table" }, el("table", {},
          el("thead", {}, el("tr", {}, ...["Paso", "Mensaje", "Nodo", "Resultado", "Fase", "Duración", "Intentos"].map((text) => el("th", { textContent: text })))),
          el("tbody", {}, ...rows)))),
      el("section", { className: "uc-box" },
        el("h2", { textContent: "Conversación" }),
        ...(run.messages ?? [["note", run.origin === "chat" ? "Lo que se escribe en el chat no se guarda aquí."
          : "La conversación solo se ve justo después de probar el caso."]]).map(([who, text]) => who === "note" ? el("p", { className: "uc-muted", textContent: text }) : el("p", { className: `uc-message uc-${who}` },
          el("b", { textContent: who === "patient" ? "Paciente" : "Asistente" }), text)))));
  }

  function show(item, run, heading) {
    choice += 1;
    current = item;
    shown = run;
    title.textContent = heading;
    button.hidden = note.hidden = !item;
    status.textContent = "";
    detail.replaceChildren(
      el("h2", { textContent: "Detalle del nodo" }),
      el("p", { className: "uc-muted", textContent: "Pulsa un nodo del diagrama para ver qué hace y qué resultados puede dar." }));
    showList();
    showResult();
    showHistory();
    draw();
  }

  const choose = (item) => show(item, runs[item.id], item.title.es);
  const nameOf = (run) => catalogue.cases.find((item) => item.id === run.use_case)?.title.es ?? run.use_case ?? "Conversación del chat";
  const when = (date) => new Date(date).toLocaleString("es-ES", { dateStyle: "short", timeStyle: "medium" });

  async function test(item) {
    button.disabled = true;
    status.textContent = "Probando…";
    const before = choice;
    let failed = false;
    try {
      runs[item.id] = { ...await request(`/${item.id}/runs`, { method: "POST" }), origin: "test" };
    } catch {
      failed = true;
    }
    button.disabled = false;
    if (choice === before) {
      choose(item);
      status.textContent = failed ? "No se ha podido ejecutar la prueba. Vuelve a intentarlo."
        : `Probado a las ${new Date().toLocaleTimeString("es-ES")}. Los pasos están debajo del diagrama.`;
    }
    await readHistory();
  }

  async function openRun(saved) {
    const before = ++choice;
    let answer;
    try {
      answer = await request(`/runs/${saved.run_id}`);
    } catch { /* told below */ }
    if (choice !== before) return; // something else was chosen meanwhile
    if (answer?.business_result !== "found") {
      status.textContent = "No se ha podido abrir la ejecución. Vuelve a intentarlo.";
      return;
    }
    const run = fromSaved(answer.data.run);
    show(catalogue.cases.find((item) => item.id === run.use_case), run, nameOf(run));
    status.textContent = `Ejecución del ${when(run.started_at)}.`;
    title.scrollIntoView({ block: "center" });
  }

  let historyError = false;
  async function readHistory() {
    let answer;
    try {
      answer = await request("/runs");
    } catch { /* told below */ }
    historyError = answer?.technical_status !== "ok";
    if (!historyError) history = (answer.data.runs ?? []).map(fromSaved);
    showList();
    showHistory();
  }

  function showHistory() {
    const again = el("button", { className: "uc-link", textContent: historyError ? "Reintentar" : "Actualizar", onclick: readHistory });
    const rows = history.map((run) => {
      const row = el("tr", {},
        el("td", {}, el("button", { className: "uc-link", textContent: when(run.started_at), onclick: () => openRun(run) })),
        el("td", { textContent: nameOf(run) }), el("td", { textContent: run.origin === "test" ? "Prueba" : "Chat" }),
        el("td", {}, verdict(run)), el("td", { textContent: run.outcome ? say(run.outcome) : "" }),
        el("td", { textContent: run.ended_at ? `${new Date(run.ended_at) - new Date(run.started_at)} ms` : "" }));
      if (run.run_id === shown?.run_id) row.className = "uc-open";
      return row;
    });
    past.replaceChildren(
      el("div", { className: "uc-bar" }, el("h2", { textContent: "Últimas ejecuciones" }), again),
      historyError ? el("p", { role: "alert", textContent: "No se han podido leer las ejecuciones guardadas." })
        : rows.length ? el("div", { className: "uc-table" }, el("table", {},
          el("thead", {}, el("tr", {}, ...["Cuándo", "Caso", "Origen", "Comparación", "Resultado", "Duración"].map((text) => el("th", { textContent: text })))),
          el("tbody", {}, ...rows)))
          : el("p", { textContent: "Todavía no hay ejecuciones guardadas." }));
  }

  choose(current);
  await readHistory();
}
