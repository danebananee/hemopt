import { createTheme, ThemeContext } from '@grafana/data';
import { Alert, GlobalStyles, Tab, TabsBar } from '@grafana/ui';
import { StrictMode, useCallback, useEffect, useMemo, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { api, type Overview } from './api';
import { Curve } from './curve';
import { Home } from './home';
import { Rooms } from './rooms';
import { Settings } from './settings';
import { useUi } from './ui';

const TABS = [
  { id: 'home', label: 'Översikt', icon: 'home-alt' }, { id: 'curve', label: 'Värmekurva', icon: 'chart-line' },
  { id: 'rooms', label: 'Rum', icon: 'apps' }, { id: 'settings', label: 'Inställningar', icon: 'cog' },
] as const;
const fromHash = () => TABS.find((t) => t.id === location.hash.slice(1))?.id ?? 'home';

function App() {
  const s = useUi();
  const [tab, setTab] = useState<string>(fromHash);
  const [o, setO] = useState<Overview | null>(null);
  const [error, setError] = useState('');
  const load = useCallback(() => api<Overview>('overview').then((x) => { setO(x); setError(''); }, (e: Error) => setError(e.message)), []);
  useEffect(() => {
    load();
    const timer = setInterval(load, 60_000);
    const onHash = () => setTab(fromHash());
    addEventListener('hashchange', onHash);
    return () => { clearInterval(timer); removeEventListener('hashchange', onHash); };
  }, [load]);
  const go = (id: string) => { history.replaceState(null, '', `#${id}`); setTab(id); load(); };
  return (
    <>
      <nav className={s.tabs}>
        <TabsBar>{TABS.map((t) => <Tab key={t.id} label={t.label} icon={t.icon} active={tab === t.id} onChangeTab={() => go(t.id)} />)}</TabsBar>
      </nav>
      <main className={s.page}>
        {error && <Alert title="Får inte kontakt med hemopt" severity="error">{error}</Alert>}
        {o && !o.ha_online && <Alert title="Får inte kontakt med Home Assistant" severity="error" />}
        {o && !o.ready && tab !== 'settings' && (
          <Alert title="Inställningarna är inte klara" severity="info" buttonContent="Gör klart" onRemove={() => go('settings')}>Det saknas: {o.missing.join(', ')}.</Alert>
        )}
        {o?.warnings.map((w) => <Alert key={w.title} title={w.title} severity="warning">{w.text}</Alert>)}
        {tab === 'settings' ? <Settings saved={load} /> : tab === 'rooms' ? <Rooms /> : !o ? !error && <p className={s.muted}>Läser in …</p>
          : tab === 'curve' ? <Curve o={o} /> : <Home o={o} reload={load} />}
      </main>
    </>
  );
}

function Root() {
  const query = useMemo(() => matchMedia('(prefers-color-scheme: dark)'), []);
  const [dark, setDark] = useState(query.matches);
  useEffect(() => {
    const on = () => setDark(query.matches);
    query.addEventListener('change', on);
    return () => query.removeEventListener('change', on);
  }, [query]);
  const theme = useMemo(() => createTheme({ colors: { mode: dark ? 'dark' : 'light' } }), [dark]);
  return <ThemeContext.Provider value={theme}><GlobalStyles /><App /></ThemeContext.Provider>;
}

createRoot(document.getElementById('root')!).render(<StrictMode><Root /></StrictMode>);
