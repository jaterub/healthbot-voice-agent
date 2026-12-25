// Staff console. Server data only enters the page as text, never as HTML.
const TABS = [
  { id: 'casos', name: 'Casos de uso', role: 'engineering', draw: drawUseCases },
  { id: 'incidencias', name: 'Incidencias', role: 'support', draw: drawCases },
  { id: 'clientes', name: 'Clientes', role: 'support', draw: drawPatients },
];
const TYPES = { callback: 'Recado', handoff: 'Derivación', provisional: 'Cita provisional', correction: 'Corrección' };
const REASONS = {
  no_insurance: 'Sin seguro', third_party: 'Llama otra persona', minor: 'Paciente menor', payer_not_accepted: 'Seguro no aceptado',
  coverage_inactive: 'Póliza inactiva', coverage_not_found: 'Póliza no encontrada', coverage_multiple: 'Varias pólizas coinciden',
  coverage_unavailable: 'La aseguradora no respondió', possible_duplicate: 'Posible ficha duplicada', identity_failed: 'Identidad no verificada',
  person_requested: 'Pide una persona', clinical_question: 'Pregunta clínica', distress: 'Necesita atención personal',
  possible_emergency: 'Posible emergencia', tool_down: 'Fallo técnico', other: 'Otro motivo',
};
const TRIED = {
  identity: 'Identidad', enrollment: 'Alta', coverage: 'Cobertura', booking: 'Reserva', change: 'Cambio de cita',
  cancellation: 'Cancelación', correction: 'Corrección', clinic_question: 'Pregunta sobre la clínica', none: 'Nada',
};
const MISSING = {
  identity: 'Identidad', coverage: 'Cobertura', appointment: 'Cita', correction: 'Corrección', answer: 'Respuesta', contact_only: 'Contactar',
};
const OUTCOMES = {
  contacted: 'Contactado', no_contact: 'Cerrar sin contacto', referred_official: 'Derivado a canales oficiales', self_pay: 'Pagará por su cuenta',
  has_policy: 'Sí tenía póliza', declined: 'No le interesa', confirmed: 'Confirmar cita', cancelled: 'Cancelar cita',
  approved: 'Aprobar cambio', rejected: 'Rechazar cambio',
};
const COVERAGE = {
  active: 'Activa', inactive: 'Inactiva', not_found: 'No encontrada', multiple: 'Varias coincidencias',
  unavailable: 'La aseguradora no respondió', not_checked: 'Sin comprobar',
};
const EVENTS = { created: 'Creada', claimed: 'La toma', released: 'La suelta', resolved: 'La cierra' };
const ENDINGS = { emergency: 'Emergencia', handed_off: 'Pasó a una persona', callback: 'Dejó recado', resolved: 'Resuelta', abandoned: 'Sin terminar' };
const LANGUAGES = { es: 'Español', en: 'Inglés' };
const DOWN = 'No se sabe si se guardó. Puedes reintentar sin riesgo.';

const page = document.getElementById('page');
const picker = document.getElementById('user');
let demoUser = sessionStorage.getItem('demo-user');
let me = null;
let visit = 0; // a slow answer must not repaint a tab or a user that was left behind
const cases = { state: 'open', show: 'all', picked: null, notice: '' };
const patients = { type: 'last_name', query: '', filter: '', picked: null };

function h(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.flat().filter((child) => child !== null && child !== undefined && child !== false));
  return node;
}
const button = (text, onclick, className = '') => h('button', { type: 'button', onclick, className }, text);
const facts = (pairs) => h('dl', {}, pairs.map(([name, value]) => h('div', {}, h('dt', {}, name), h('dd', {}, value || 'Sin dato'))));
const list = (codes, names) => (codes ?? []).map((code) => names[code] ?? code).join(', ');
const clock = new Intl.DateTimeFormat('es', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'America/New_York' });
const when = (value) => (value ? clock.format(new Date(value)) : '');
const birth = (value) => new Intl.DateTimeFormat('es', { dateStyle: 'long', timeZone: 'UTC' }).format(new Date(value));
const phone = (value) => (value ?? '').replace(/^\+1(\d{3})(\d{3})(\d{4})$/, '($1) $2-$3');

// Every operation answers with the same envelope. Anything else counts as an outage.
async function call(path, body) {
  const headers = { ...(demoUser && { 'X-Demo-User': demoUser }), ...(body && { 'Content-Type': 'application/json' }) };
  try {
    const response = await fetch(`api/console/${path}`, { method: body ? 'POST' : 'GET', headers, body: body && JSON.stringify(body) });
    if (response.ok) return await response.json();
  } catch { /* same as an outage */ }
  return { technical_status: 'unavailable', business_result: null, data: {} };
}

function select(id, label, options, value, onchange) {
  const node = h('select', { id, onchange: () => onchange(node.value) }, Object.entries(options).map(([key, text]) => h('option', { value: key }, text)));
  node.value = value;
  return [h('label', { htmlFor: id }, label), node];
}
function item(picked, onclick, ...children) {
  const node = button('', onclick, 'item');
  node.setAttribute('aria-pressed', picked);
  node.append(...children.filter(Boolean));
  return node;
}
const failure = (text, retry) => h('div', { className: 'note', role: 'alert' }, h('p', {}, text), button('Reintentar', retry));

// Cases ----------------------------------------------------------------------

function outcomes(one) { // same closed lists as the database constraint case_outcome_valid
  if (one.type === 'provisional') return ['confirmed', 'cancelled'];
  if (one.type === 'correction') return ['approved', 'rejected'];
  if (one.reason === 'no_insurance') return ['referred_official', 'self_pay', 'has_policy', 'declined', 'no_contact'];
  if (one.reason === 'possible_emergency' && one.phone) return ['contacted'];
  return ['contacted', 'no_contact'];
}

async function drawCases(mine) {
  const answer = await call(`cases?state=${cases.state}`);
  if (mine !== visit) return;
  const title = [h('h1', {}, 'Incidencias'), h('p', { className: 'soft' }, 'Lo que necesita a una persona. Horas de la clínica (Nueva York).')];
  if (answer.technical_status !== 'ok') return page.replaceChildren(...title, failure('No se pueden leer las incidencias.', draw));

  const all = answer.data.cases;
  const { database, callback_queue: queue } = answer.data.sources;
  const complete = database === 'ok' && queue === 'ok';
  const visible = all.filter((one) => cases.show === 'all' || (cases.show === 'free' ? !one.assigned_to : one.assigned_to === me.staff_id));
  const one = visible.find((each) => each.case_id === cases.picked) ?? visible[0];
  const figure = (test, text) => h('div', {}, h('strong', {}, complete ? String(all.filter(test).length) : 'No disponible'), text);

  page.replaceChildren(...[
    ...title,
    database !== 'ok' && h('p', { className: 'down', role: 'alert' }, 'La base de datos no responde. Solo se ven los recados en espera: faltan las demás incidencias.'),
    queue !== 'ok' && h('p', { className: 'down', role: 'alert' }, 'No se puede leer la cola de recados. Puede faltar alguno.'),
    cases.state === 'open' && h('div', { className: 'figures' },
      figure((each) => !each.assigned_to, 'sin asignar'), figure((each) => each.assigned_to, 'en curso'),
      figure((each) => each.priority === 'urgent', 'posibles emergencias')),
    h('div', { className: 'row', style: 'margin-bottom: 16px' },
      ...select('state', 'Estado', { open: 'Abiertas', resolved: 'Cerradas' }, cases.state, (value) => { cases.state = value; cases.show = 'all'; cases.notice = ''; draw(); }),
      ...(cases.state === 'open' ? select('show', 'Mostrar', { all: 'Todas', free: 'Sin asignar', mine: 'Mías' }, cases.show, (value) => { cases.show = value; draw(); }) : []),
      button('Actualizar', () => { cases.notice = ''; draw(); })),
    cases.notice && h('p', { className: 'note', role: 'status' }, cases.notice),
    h('div', { className: 'split' },
      h('section', { ariaLabel: 'Lista de incidencias' }, visible.map((each) => item(each === one, () => { cases.picked = each.case_id; cases.notice = ''; draw(); },
        each.priority === 'urgent' && h('span', { className: 'urgent' }, 'Posible emergencia'),
        h('b', {}, REASONS[each.reason] ?? each.reason),
        h('span', { className: 'soft' }, [TYPES[each.type], each.outcome ? OUTCOMES[each.outcome] : each.assigned_name ?? 'Sin asignar', when(each.created_at)].join(' · ')))),
      !visible.length && h('p', {}, complete ? 'No hay incidencias con este filtro.' : 'No se ve ninguna, pero faltan datos por leer.')),
      h('section', { ariaLabel: 'Detalle' }, one && caseDetail(one))),
  ].filter(Boolean));
}

function caseDetail(one) {
  const act = (action, body) => async (event) => {
    for (const each of event.target.closest('section').querySelectorAll('button')) each.disabled = true;
    const mine = visit;
    const answer = await call(`cases/${one.case_id}/${action}`, body ?? {});
    if (mine !== visit) return;
    const now = answer.data.case;
    cases.picked = one.case_id;
    cases.notice = answer.technical_status !== 'ok' ? DOWN : {
      claimed: 'La llevas tú.', released: 'Incidencia sin asignar.', resolved: 'Incidencia cerrada.', not_claimed: 'Ya estaba sin asignar.',
      already_claimed: `Ya la lleva ${now?.assigned_name}.`, already_resolved: `Ya la cerró ${now?.resolved_by}: ${OUTCOMES[now?.outcome]}.`,
      conflict: 'La cita cambió mientras tanto. Revísala antes de cerrar.', invalid_outcome: 'Ese cierre no vale para esta incidencia.',
      not_found: 'Esa incidencia ya no existe.',
    }[answer.business_result] ?? 'Respuesta inesperada. Actualiza la lista.';
    if (['resolved', 'already_resolved'].includes(answer.business_result)) { cases.state = 'resolved'; cases.show = 'all'; }
    draw();
  };
  const cancel = h('div', { className: 'note', hidden: true }, h('p', {}, 'El paciente no recibe ningún aviso. ¿Ya le has llamado?'), button('Sí, cancelar la cita', act('resolve', { outcome: 'cancelled' })));
  const close = (outcome) => button(OUTCOMES[outcome], outcome === 'cancelled' ? () => { cancel.hidden = false; } : act('resolve', { outcome }));
  const open = one.state === 'open' && !one.waiting_for_database;
  const own = one.assigned_to === me.staff_id;
  return [
    h('h2', {}, REASONS[one.reason] ?? one.reason),
    facts([
      ['Paciente', one.name], ['Teléfono', phone(one.phone)], ['Idioma', LANGUAGES[one.language]],
      ['Identidad', one.verified ? 'Verificada' : 'No verificada'], ['Se intentó', list(one.tried, TRIED)], ['Falta', list(one.missing, MISSING)],
      ...(one.appointment_start ? [['Cita', when(one.appointment_start)]] : []), ['La lleva', one.assigned_name ?? 'Sin asignar'],
      ...(one.outcome ? [['Resultado', OUTCOMES[one.outcome]], ['La cerró', `${one.resolved_by}, ${when(one.resolved_at)}`]] : []),
    ]),
    one.waiting_for_database && h('p', { className: 'note' }, 'Recado en espera de la base de datos. Ya puedes llamar; podrás tomarlo y cerrarlo cuando la base vuelva.'),
    open && !one.assigned_to && button('Tomar', act('claim'), 'main'),
    open && own && h('h3', {}, '¿Cómo acabó?'),
    open && one.assigned_to && h('div', { className: 'row' }, own && outcomes(one).map(close), button('Soltar', act('release'))),
    cancel,
    open && own && outcomes(one).includes('no_contact') && h('p', { className: 'soft', style: 'margin-top: 10px' }, 'Si vas a volver a llamar, no la cierres.'),
    open && one.reason === 'possible_emergency' && one.phone && h('p', { className: 'soft', style: 'margin-top: 10px' }, 'Una posible emergencia con teléfono no se puede cerrar sin contacto.'),
    one.history?.length > 0 && [h('h3', {}, 'Historial'), h('ul', { className: 'log' }, one.history.map((event) => h('li', {},
      `${when(event.at)}. ${EVENTS[event.action]} ${event.by ?? 'por el asistente'}${event.outcome ? `: ${OUTCOMES[event.outcome]}` : ''}.`)))],
    one.patient_id && h('p', { style: 'margin-top: 14px' }, button('Abrir ficha del cliente', () => { patients.picked = one.patient_id; go('clientes'); }, 'link')),
  ].flat();
}

// Patients -------------------------------------------------------------------

async function drawPatients(mine) {
  const results = h('div');
  const record = h('section', { ariaLabel: 'Ficha' }, h('p', { className: 'soft' }, 'Elige un cliente para ver su ficha.'));
  let searches = 0;
  const search = async (cursor = 0) => {
    const turn = ++searches;
    const body = { cursor, ...(patients.query && { query_type: patients.type, query: patients.query }), ...(patients.filter && { filter: patients.filter }) };
    const answer = await call('patients/search', body);
    if (mine !== visit || turn !== searches) return;
    if (!cursor) results.replaceChildren();
    results.querySelector('.more')?.remove();
    if (answer.technical_status !== 'ok') return results.append(failure('No se pueden leer los clientes.', () => search()));
    if (answer.business_result === 'none') return results.append(h('p', {}, 'Ningún cliente coincide.'));
    for (const one of answer.data.patients) {
      const row = item(one.patient_id === patients.picked, () => {
        for (const other of results.querySelectorAll('.item')) other.setAttribute('aria-pressed', other === row);
        open(one.patient_id);
      },
      h('b', {}, `${one.first_name} ${one.last_name}`),
      h('span', { className: 'soft' }, [`Cobertura: ${COVERAGE[one.coverage]}`, one.next_appointment ? `Cita: ${when(one.next_appointment)}` : 'Sin cita próxima', one.open_cases && `${one.open_cases} abiertas`].filter(Boolean).join(' · ')));
      results.append(row);
    }
    if (answer.data.next_cursor) results.append(button('Ver más', () => search(answer.data.next_cursor), 'more'));
  };
  const open = async (id) => {
    patients.picked = id;
    const answer = await call(`patients/${id}`);
    if (mine !== visit || patients.picked !== id) return;
    if (answer.technical_status !== 'ok') return record.replaceChildren(failure('No se puede abrir la ficha ahora.', () => open(id)));
    if (answer.business_result !== 'found') return record.replaceChildren(h('p', {}, 'Esa ficha ya no existe.'));
    record.replaceChildren(...patientRecord(answer.data.patient));
  };

  const query = h('input', { id: 'query', value: patients.query, maxLength: 100, autocomplete: 'off', ariaLabel: 'Texto que buscas' });
  page.replaceChildren(
    h('h1', {}, 'Clientes'), h('p', { className: 'soft' }, 'Ficha de solo lectura. Cada consulta queda registrada.'),
    h('form', { className: 'row', style: 'margin-bottom: 16px', onsubmit: (event) => { event.preventDefault(); patients.query = query.value.trim(); search(); } },
      ...select('type', 'Buscar por', { last_name: 'Apellido', phone: 'Teléfono', confirmation_number: 'Número de reserva' }, patients.type, (value) => { patients.type = value; }),
      query, h('button', { className: 'main' }, 'Buscar'),
      ...select('filter', 'Mostrar', { '': 'Todos', open_cases: 'Con incidencias abiertas', provisional: 'Con cita provisional', coverage_problem: 'Con problema de cobertura' }, patients.filter, (value) => { patients.filter = value; search(); })),
    h('div', { className: 'split' }, h('section', { ariaLabel: 'Lista de clientes' }, results), record));
  await Promise.all([search(), patients.picked && open(patients.picked)]);
}

function patientRecord(one) {
  const section = (title, rows, empty) => [h('h3', {}, title), rows.length ? h('ul', { className: 'log' }, rows.map((row) => h('li', {}, row))) : h('p', {}, empty)];
  return [
    h('h2', {}, `${one.first_name} ${one.last_name}`),
    one.cases.some((each) => each.state === 'open' && each.priority === 'urgent') && h('p', { className: 'down', role: 'alert' }, 'Tiene una posible emergencia abierta.'),
    facts([['Teléfono', phone(one.phone)], ['Idioma', LANGUAGES[one.language]], ['Nacimiento', birth(one.dob)], ['Código postal', one.zip]]),
    ...section('Póliza', one.policies.map((each) => [
      `${each.payer}, ${each.member_id_last4 ? `acaba en ${each.member_id_last4}` : 'número oculto'}. ${COVERAGE[each.coverage]}`,
      each.checked_at && `, comprobada el ${when(each.checked_at)}`, !each.accepted && '. La clínica no trabaja con este seguro'].filter(Boolean).join('')), 'Sin póliza.'),
    ...section('Citas', one.appointments.map((each) => `${when(each.start)} con ${each.provider}. ${each.status === 'cancelled' ? 'Cancelada' : each.provisional ? 'Provisional' : 'Confirmada'}. Número ${each.confirmation_number}.`), 'Sin citas.'),
    ...section('Incidencias', one.cases.map((each) => [button(REASONS[each.reason] ?? each.reason, () => { Object.assign(cases, { state: each.state, show: 'all', picked: each.case_id, notice: '' }); go('incidencias'); }, 'link'),
      ` · ${when(each.created_at)} · ${each.outcome ? `${OUTCOMES[each.outcome]}, ${each.resolved_by}` : 'Abierta'}`]), 'Sin incidencias.'),
    ...section('Conversaciones', one.conversations.map((each) => `${when(each.started_at)} · ${each.channel === 'voice' ? 'Voz' : 'Texto'} · ${ENDINGS[each.outcome]}`), 'Sin conversaciones.'),
    ...section('Permisos', one.consents.map((each) => `${each.kind === 'sms' ? 'Mensajes SMS' : 'Uso de datos'}: ${each.granted ? 'sí' : 'no'} · ${when(each.recorded_at)}`), 'Sin permisos registrados.'),
  ].filter(Boolean);
}

// Use cases ------------------------------------------------------------------

async function drawUseCases(turn) {
  page.replaceChildren(h('p', { className: 'note' }, 'Cargando…'));
  try {
    const { mountUseCases } = await import('./use-cases.js');
    if (turn !== visit) return;
    if (!document.getElementById('use-cases-css')) {
      document.head.append(h('link', { id: 'use-cases-css', rel: 'stylesheet', href: 'use-cases.css' }));
    }
    const box = h('div');
    box.style.setProperty('--uc-accent', 'var(--brand)');
    page.replaceChildren(box);
    await mountUseCases(box, { user: demoUser });
  } catch {
    if (turn === visit) page.replaceChildren(failure('No se han podido abrir los casos de uso.', draw));
  }
}

// Frame ----------------------------------------------------------------------

function go(tab) {
  if (location.hash === `#${tab}`) draw();
  else location.hash = tab;
}

function draw() {
  const allowed = TABS.filter((tab) => me?.roles.includes(tab.role));
  const tab = allowed.find((each) => `#${each.id}` === location.hash) ?? allowed[0];
  document.getElementById('tabs').replaceChildren(...allowed.map((each) => {
    const link = h('a', { href: `#${each.id}` }, each.name);
    if (each === tab) link.setAttribute('aria-current', 'page');
    return link;
  }));
  visit += 1;
  if (tab) return tab.draw(visit);
  page.replaceChildren(h('p', {}, me ? 'Tus pestañas llegan en una entrega posterior.' : 'No has iniciado sesión.'));
}

async function start() {
  let users;
  try {
    const response = await fetch('api/console/demo-users');
    if (!response.ok) throw new Error('users');
    users = await response.json();
    if (!Object.keys(users).length) { // no demo access: whoever the sign-in says
      demoUser = null;
      const who = await fetch('api/console/me');
      me = who.ok ? await who.json() : null;
    }
  } catch {
    return page.replaceChildren(failure('El servicio no responde.', start));
  }
  if (Object.keys(users).length) {
    demoUser = users[demoUser] ? demoUser : Object.keys(users)[0];
    me = users[demoUser];
  }
  picker.replaceChildren(...Object.entries(users).map(([id, user]) => h('option', { value: id }, user.display_name)));
  picker.value = demoUser ?? '';
  picker.onchange = () => {
    demoUser = picker.value;
    sessionStorage.setItem('demo-user', demoUser);
    me = users[demoUser];
    // What one person was looking at must not reach the next one.
    Object.assign(cases, { state: 'open', show: 'all', picked: null, notice: '' });
    Object.assign(patients, { type: 'last_name', query: '', filter: '', picked: null });
    page.replaceChildren();
    draw();
  };
  draw();
}
addEventListener('hashchange', draw);
start();
