import { StrictMode, useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { type Graph, type Issue, type User, actAs, plain, useLoad } from './api';
import { CallPage, Calls, ControlCenter, Engineering, Issues, Live } from './pages';
import './style.css';

const SECTIONS = [
  { id: 'home', name: 'Control center', group: 'Operations' }, { id: 'live', name: 'Live patient', group: 'Operations' },
  { id: 'calls', name: 'Calls', group: 'Operations' }, { id: 'issues', name: 'Issues', group: 'Operations' },
  { id: 'engineering', name: 'Engineering', group: 'Teams', role: 'engineering' },
];
const read = () => location.hash.replace(/^#\//, '').split('/');

function Console({ user, graph }: { user: User; graph: Graph }) {
  const [route, setRoute] = useState(read), [menu, setMenu] = useState(false);
  const { answer } = useLoad<{ issues: Issue[] }>('issues', 15_000);
  useEffect(() => {
    const move = () => { setRoute(read()); setMenu(false); scrollTo(0, 0); };
    addEventListener('hashchange', move);
    return () => removeEventListener('hashchange', move);
  }, []);
  const allowed = SECTIONS.filter((section) => !section.role || user.roles.includes(section.role));
  const section = allowed.find((each) => each.id === route[0])?.id ?? 'home', open = answer?.data.issues?.length;
  return <div className={menu ? 'frame menu' : 'frame'}>
    <div className="side"><p className="brand">HealthBot<span>Demo Clinic</span></p>
      <nav aria-label="Sections">{['Operations', 'Teams'].map((group) => allowed.some((each) => each.group === group) && <div key={group}><h2>{group}</h2>{allowed.filter((each) => each.group === group).map((each) => (
        <a key={each.id} href={`#/${each.id}`} aria-current={each.id === section ? 'page' : undefined}>{each.name}{each.id === 'issues' && !!open && <b aria-label={`${open} open`}>{open}</b>}</a>))}</div>)}
        {user.roles.includes('support') && <div><h2>Previous console</h2><a href="../console.html#clientes">Patient records</a></div>}</nav></div>
    <div className="body"><button className="menu-button" aria-expanded={menu} onClick={() => setMenu(!menu)}>Menu</button>
      <main>{section === 'live' ? <Live graph={graph} /> : section === 'calls' ? (route[1] ? <CallPage key={route[1]} graph={graph} callRef={route[1]} /> : <Calls />)
        : section === 'issues' ? <Issues user={user} tab={route[1] ?? 'team'} id={route[2]} /> : section === 'engineering' ? <Engineering graph={graph} /> : <ControlCenter graph={graph} />}</main></div>
  </div>;
}

function App() {
  const [users, setUsers] = useState<Record<string, User>>({}), [id, setId] = useState(''), [graph, setGraph] = useState<Graph | null>(null), [failed, setFailed] = useState(false);
  useEffect(() => {
    (async () => {
      const found = await plain<Record<string, User>>('demo-users');
      const saved = sessionStorage.getItem('demo-user') ?? '', first = found[saved] ? saved : 'demo-lead';
      actAs(first);
      setGraph(await plain<Graph>('graph'));
      setUsers(found); setId(first);
    })().catch(() => setFailed(true));
  }, []);
  if (failed) return <main><p className="note bad" role="alert">The service does not answer, or you are not signed in. <button onClick={() => location.reload()}>Try again</button></p></main>;
  if (!graph || !users[id]) return <main><p className="soft">Loading…</p></main>;
  return <>
    <div className="top"><span className="soft">Local demo. Invented data only.</span><span className="row"><label htmlFor="user">View as</label>
      <select id="user" value={id} onChange={(event) => { actAs(event.target.value); setId(event.target.value); }}>{Object.entries(users).map(([key, user]) => <option key={key} value={key}>{user.display_name}</option>)}</select></span></div>
    {/* A new key forgets everything that the previous person was looking at. */}
    <Console key={id} user={users[id]} graph={graph} />
  </>;
}

createRoot(document.getElementById('root')!).render(<StrictMode><App /></StrictMode>);
