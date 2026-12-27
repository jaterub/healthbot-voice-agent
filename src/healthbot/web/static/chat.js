// Fixed texts shown without the model. Same wording as the approved message list (e1-6).
const TEXTS = {
  es: {
    other: 'English', again: 'Empezar de nuevo', title: 'Pida su cita por escrito',
    hours: 'Atendemos de lunes a viernes, de 8 de la mañana a 5 de la tarde.', phone: '¿Prefiere llamar? (202) 555-0142',
    demo: 'Demostración. Solo datos ficticios: no escriba datos reales.', simulated: 'Modelo simulado: hace preguntas fijas y no entiende texto libre, tampoco una emergencia. Conteste a cada pregunta con una respuesta corta.',
    write: 'Escriba su mensaje', send: 'Enviar',
    person: 'Que me llame una persona', name: 'Nombre', tel: 'Teléfono de EE. UU., 10 cifras',
    allow: 'Permito guardar mi nombre, mi teléfono y el motivo para que me llamen.', ask: 'Pedir la llamada', back: 'Volver al chat',
    check: 'Escriba su nombre y un teléfono de EE. UU. con 10 cifras.', permission: 'Marque la casilla para que podamos guardar su recado.',
    greeting: 'Hola, está en contacto con Demo Clinic. Soy un asistente de inteligencia artificial, no una persona. Puedo ayudarle a pedir una cita. Esto es una demostración, así que use solo datos inventados. Si es una emergencia, llame al 911.',
    wait: 'Sigo aquí. Un momento, por favor.',
    modelDown: 'Ahora no puedo seguir con su solicitud. ¿Quiere que le llame alguien de la clínica? Si es una emergencia, llame al 911. Si está pensando en hacerse daño, llame o escriba al 988.',
    saved: 'Hecho. Alguien de la clínica le llamará al {phone}. El horario es de lunes a viernes, de 8 de la mañana a 5 de la tarde.',
    failed: 'No he podido guardar su recado. Llame a la clínica al (202) 555-0142, por favor.',
  },
  en: {
    other: 'Español', again: 'Start over', title: 'Book your visit by text',
    hours: 'We are open Monday to Friday, 8 AM to 5 PM.', phone: 'Prefer to call? (202) 555-0142',
    demo: 'Demo. Made-up data only: do not enter real information.', simulated: 'Simulated model: it asks fixed questions and does not understand free text, emergencies included. Give each question a short answer.',
    write: 'Type your message', send: 'Send',
    person: 'Have a person call me', name: 'Name', tel: 'US phone, 10 digits',
    allow: 'You may save my name, phone and reason so someone can call me.', ask: 'Request the call', back: 'Back to the chat',
    check: 'Enter your name and a 10-digit US phone number.', permission: 'Check the box so we can save your message.',
    greeting: 'Hello, this is Demo Clinic. I am an AI assistant, not a person. I can help you book a visit. This is a demo, so please use made-up details only. If this is an emergency, call 911.',
    wait: "I'm still here. One moment, please.",
    modelDown: "I can't continue with your request right now. Would you like someone from the clinic to call you? If this is an emergency, call 911. If you are thinking about harming yourself, call or text 988.",
    saved: 'Done. Someone from the clinic will call you at {phone}. The clinic is open Monday to Friday, 8 AM to 5 PM.',
    failed: "I couldn't save your message. Please call the clinic at (202) 555-0142.",
  },
};
const $ = (id) => document.getElementById(id);
let language = navigator.language.startsWith('en') ? 'en' : 'es';
let callRef = null;
let modelFailed = false;
let round = 0; // "start over" makes answers to the previous conversation arrive too late

function translate() {
  document.documentElement.lang = language;
  for (const node of document.querySelectorAll('[data-t]')) node.textContent = TEXTS[language][node.dataset.t];
  $('language').textContent = TEXTS[language].other;
}

function show(text, kind = '') {
  const line = document.createElement('p');
  line.className = kind;
  line.textContent = text;
  $('messages').append(line);
  line.scrollIntoView({ block: 'nearest' });
  return line;
}

function restart() {
  round += 1;
  if (callRef) fetch(`api/chat/sessions/${callRef}/end`, { method: 'POST' }).catch(() => {}); // it also closes on its own
  callRef = null;
  modelFailed = false;
  $('messages').replaceChildren();
  $('text').value = '';
  $('call').reset();
  busy(false);
  openForm(false);
  show(TEXTS[language].greeting);
}

function busy(on) {
  $('send').disabled = on;
}

function openForm(on) {
  $('call').hidden = !on;
  $('write').hidden = on;
  $('problem').hidden = true;
  $(on ? 'name' : 'text').focus({ preventScroll: true });
}

async function session() {
  if (!callRef) {
    const response = await fetch('api/chat/sessions', { method: 'POST' });
    if (!response.ok) throw new Error('session');
    callRef = (await response.json()).call_ref;
  }
  return callRef;
}

// Paints each line as it arrives, so the 911 notice never waits for the rest of the answer.
async function ask(text, onEvent) {
  const response = await fetch(`api/chat/sessions/${await session()}/messages`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ text }),
  });
  if (!response.ok) throw new Error('message');
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let rest = '';
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    const lines = (rest + value).split('\n');
    rest = lines.pop();
    lines.filter(Boolean).forEach((line) => onEvent(JSON.parse(line)));
  }
}

$('write').addEventListener('submit', async (event) => {
  event.preventDefault();
  const text = $('text').value.trim();
  if (!text || $('send').disabled) return;
  const mine = round;
  $('text').value = '';
  show(text, 'mine');
  busy(true);
  let waiting = null;
  let last = ''; // last thing the service said
  const timer = setTimeout(() => { if (mine === round) waiting = show(TEXTS[language].wait); }, 5000);
  const settle = () => { clearTimeout(timer); waiting?.remove(); waiting = null; };
  let failed = false;
  try {
    await ask(text, (item) => {
      if (mine !== round) return;
      settle();
      if (item.message) { last = item.message; show(last); }
      if (item.error) failed = true;
    });
  } catch {
    failed = true;
  }
  settle();
  if (mine !== round) return;
  busy(false);
  if (failed || !last) {
    modelFailed = true;
    // The service may have given this notice itself. Any other text before the failure does not replace it.
    if (last !== TEXTS.es.modelDown && last !== TEXTS.en.modelDown) show(TEXTS[language].modelDown, 'fixed');
    openForm(true);
  }
});

$('call').addEventListener('submit', async (event) => {
  event.preventDefault();
  const problem = (key) => { $('problem').textContent = TEXTS[language][key]; $('problem').hidden = false; };
  const name = $('name').value.trim();
  const phone = $('tel').value.trim();
  const digits = phone.replace(/\D/g, '');
  const readable = digits.replace(/^1?(\d{3})(\d{3})(\d{4})$/, '($1) $2-$3');
  if (!name || !/^1?\d{10}$/.test(digits)) return problem('check');
  if (!$('allow').checked) return problem('permission');
  const mine = round;
  $('ask').disabled = true;
  let outcome = 'failed';
  try {
    const response = await fetch(`api/chat/sessions/${await session()}/callback`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ permission: true, reason: modelFailed ? 'tool_down' : 'person_requested', language, name, phone }),
    });
    if (response.status === 422) outcome = 'check';
    else if (response.ok && (await response.json()).business_result === 'saved') outcome = 'saved';
  } catch { /* the patient gets the clinic's phone number below */ }
  $('ask').disabled = false;
  if (mine !== round) return;
  if (outcome === 'check') return problem('check');
  show(TEXTS[language][outcome].replace('{phone}', readable), 'fixed');
  if (outcome === 'saved') $('call').reset();
  openForm(false);
});

$('person').addEventListener('click', () => openForm(true));
$('back').addEventListener('click', () => openForm(false));
$('again').addEventListener('click', restart);
$('language').addEventListener('click', () => {
  language = language === 'es' ? 'en' : 'es';
  translate();
  if (!callRef) restart(); // nothing said yet: greet in the new language
});
translate();
restart();
fetch('api/chat/info').then((response) => response.json())
  .then((info) => { $('simulated').hidden = info.simulated === false; }).catch(() => {}); // unknown: keep the notice
