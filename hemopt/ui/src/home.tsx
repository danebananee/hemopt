import { Alert, Badge, useTheme2 } from '@grafana/ui';
import { useMemo, useState } from 'react';
import { api, deg, kr, num, type Overview, signed, type Summary } from './api';
import { palette, Panel, TimeChart } from './chart';
import { Box, Stat, useUi } from './ui';

const LEVEL_TEXT: Record<number, string> = {
  1: 'Termostaterna och värmekurvan står där du själv ställt dem.',
  2: 'Rummen hålls på den lägsta temperatur du godkänt. Värmekurvan ligger så lågt som rummen tål.',
  3: 'Som nivå 2, men värmer mer när elen är billig och mindre när den är dyr. Kräver tim- eller kvartspris.',
};
const midnight = (d: string) => new Date(`${d}T00:00:00`).getTime() / 1000;

export function Home({ o, reload }: { o: Overview; reload: () => void }) {
  const s = useUi();
  const c = palette(useTheme2());
  const [error, setError] = useState('');
  const sv = o.savings, t = sv.total;
  const days = sv.days;
  const dayTs = useMemo(() => days.map((d) => midnight(d.day)), [days]);
  const acc = useMemo(() => {
    let sum = 0;
    return days.filter((d) => sv.since && d.day >= sv.since).map((d) => {
      sum += d.save_temp + d.save_curve + d.save_shift;
      return { ts: midnight(d.day), v: Math.round(sum * 10) / 10 };
    });
  }, [days, sv.since]);
  const hours = o.plan?.hours ?? [];
  const L = o.summary.levels;
  const choose = async (level: number) => {
    if (level === o.level) return;
    setError('');
    await api('level', { level }).catch((e: Error) => setError(e.message));
    reload();
  };
  return (
    <>
      {error && <Alert title={error} severity="error" onRemove={() => setError('')} />}
      <div className={s.stats}>
        {t.days > 0 ? (
          <Stat title={t.saved >= 0 ? 'Sparat med styrning' : 'Styrningen har kostat'} value={kr(Math.abs(t.saved))}
            tone={t.low > 0 ? 'good' : t.high < 0 ? 'bad' : undefined} />
        ) : <Stat title="Sparat med styrning" value="–" />}
        <Stat title="El just nu" value={o.now.price == null ? '–' : `${num(o.now.price, 2)} kr/kWh`} />
        <Stat title="Inne" value={deg(o.now.indoor)} />
        <Stat title="Ute" value={deg(o.now.outdoor)} />
      </div>

      <div className={s.three} role="group" aria-label="Välj nivå">
        {[1, 2, 3].map((l) => {
          const d = L[l], diff = d.d30_cost - L[1].d30_cost;
          return (
            <button key={l} type="button" className={s.level} aria-pressed={o.level === l} disabled={!o.ready && l > 1} onClick={() => choose(l)}>
              <span className={s.row}><strong>{l}. {d.name}</strong>{o.level === l && <Badge text="Aktiv" color="blue" />}</span>
              <span className={s.muted}>{LEVEL_TEXT[l]}</span>
              {d.days > 0 && (
                <span>
                  <span className={s.figure}>{kr(d.d30_cost)}</span>{' '}
                  <span className={s.small}>senaste {d.days} dygnen{l > 1 && `, ${signed(diff)} mot nivå 1`}</span>
                </span>
              )}
            </button>
          );
        })}
      </div>

      <div className={s.two}>
        <Panel title="Elpris kommande dygn" height={240}>
          {(w, h) => (
            <TimeChart width={w} height={h} ts={hours.map((x) => x.ts)} zero format={(v) => `${num(v, 2)} kr/kWh`} axis={(v) => `${num(v, 1)} kr`}
              lines={[{ label: 'Elpris', values: hours.map((x) => x.price), color: c[0], bars: true }]} />
          )}
        </Panel>
        <Panel title="Planerad innetemperatur" height={240} description="Det skuggade bandet är vad du har godkänt.">
          {(w, h) => (
            <TimeChart width={w} height={h} ts={hours.map((x) => x.ts)} band={o.plan?.band} format={(v) => deg(v)}
              lines={[{ label: 'Inne', values: hours.map((x) => x.temp), color: c[0] }]} />
          )}
        </Panel>
      </div>

      <div className={s.two}>
        <Panel title="Besparing sedan start" height={300} description="Vad styrningen har sparat jämfört med dina egna inställningar. Under noll har den kostat.">
          {(w, h) => (
            <TimeChart width={w} height={h} ts={acc.map((x) => x.ts)} zero daily format={kr}
              lines={[{ label: 'Besparing', values: acc.map((x) => x.v), color: c[0], fill: true }]} />
          )}
        </Panel>
        <Causes o={o} />
      </div>

      <Panel title="Elkostnad per dygn" height={240} description="Uppmätt med elmätaren, hela huset, med ditt elavtal.">
        {(w, h) => (
          <TimeChart width={w} height={h} ts={dayTs} zero daily format={kr}
            lines={[{ label: 'Elkostnad', values: days.map((d) => d.cost), color: c[0], bars: true }]} />
        )}
      </Panel>

      <div className={s.two}>
        <Box title="Tips">
          {o.tips.length ? (
            <ul className={s.list}>{o.tips.map((x) => <li key={x.title}><strong>{x.title}</strong><p className={s.muted}>{x.text}</p></li>)}</ul>
          ) : <p className={s.muted}>Inget att åtgärda just nu.</p>}
        </Box>
        <Box title="Vad hemopt har gjort">
          {o.events.length ? (
            <ul className={s.list}>
              {o.events.map((e, i) => (
                <li key={i}>
                  <span className={s.small}>{new Date(e.ts * 1000).toLocaleString('sv-SE', { weekday: 'short', hour: '2-digit', minute: '2-digit' })}</span>{' '}
                  {e.text}
                </li>
              ))}
            </ul>
          ) : <p className={s.muted}>Inget sedan senaste omstarten.</p>}
        </Box>
      </div>
    </>
  );
}

function Causes({ o }: { o: Overview }) {
  const s = useUi();
  const { total: t, month: m, check, since, contracts: k } = o.savings;
  const rows: Array<[string, keyof Summary]> = [
    ['Svalare rum', 'save_temp'], ['Värmekurvan', 'save_curve'], ['Billigare timmar', 'save_shift'], ['Summa', 'saved'],
  ];
  if (!since) return <Box title="Var besparingen kommer ifrån"><p className={s.muted}>Välj nivå 2 eller 3. Efter ett dygn visas resultatet här.</p></Box>;
  return (
    <Box title="Var besparingen kommer ifrån">
      <table className={s.table}>
        <thead><tr><th /><th>Denna månad</th><th>Sedan {since}</th></tr></thead>
        <tbody>
          {rows.map(([label, key]) => (
            <tr key={key}><td>{key === 'saved' ? <strong>{label}</strong> : label}</td><td>{signed(m[key])}</td><td>{signed(t[key])}</td></tr>
          ))}
        </tbody>
      </table>
      <p className={s.muted} style={{ marginTop: 8 }}>Troligt intervall sedan start: {signed(t.low)} till {signed(t.high)}.</p>
      {check && (
        <p className={s.muted} style={{ marginTop: 8 }}>
          Kontroll mot elmätaren: huset drog {num(Math.abs(check.pct))} % {check.pct >= 0 ? 'mer' : 'mindre'} el än före styrningen vid samma
          utetemperatur (±{num(check.pm_pct)} %). Här syns allt i huset, inte bara styrningen.
        </p>
      )}
      {k.days > 0 && (
        <p className={s.muted} style={{ marginTop: 8 }}>
          Samma el senaste {k.days} dygnen: {kr(k.daily)} med dygnspris, {kr(k.quarterly)} med kvartspris, {kr(k.quarter_l3)} med kvartspris och nivå 3.
        </p>
      )}
    </Box>
  );
}
