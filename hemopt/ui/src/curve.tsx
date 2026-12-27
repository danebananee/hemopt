import { Badge, RadioButtonGroup, useTheme2 } from '@grafana/ui';
import { useEffect, useState } from 'react';
import { api, deg, type History, num, type Overview } from './api';
import { palette, Panel, TimeChart } from './chart';
import { Box, Stat, useUi } from './ui';

const RANGES = [{ label: '3 dygn', value: 72 }, { label: '2 veckor', value: 336 }, { label: '2 månader', value: 1440 }];

export function Curve({ o }: { o: Overview }) {
  const s = useUi();
  const c = palette(useTheme2());
  const [hours, setHours] = useState(336);
  const [h, setH] = useState<History | null>(null);
  useEffect(() => {
    let live = true;
    api<History>(`history?hours=${hours}`).then((x) => live && setH(x), () => live && setH(null));
    return () => { live = false; };
  }, [hours]);
  const cv = o.curve, a = cv.advice;
  const target = a?.ok && cv.reference != null ? cv.reference + a.target : null;
  const range = <RadioButtonGroup size="sm" options={RANGES} value={hours} onChange={setHours} aria-label="Tidsperiod" />;
  const ts = h?.ts ?? [];
  return (
    <>
      <div className={s.stats}>
        <Stat title="Kurvan nu" value={num(cv.current, 1)} />
        <Stat title="Utgångsläge" value={num(cv.reference, 1)} />
        <Stat title="På väg mot" value={num(target, 1)} />
        <Stat title="Framledning, medel" value={deg(a?.supply)} />
      </div>
      <Box title={cv.enabled ? 'Så ställs kurvan' : 'Värmekurvan styrs inte'}>
        <p className={s.muted}>
          {cv.enabled ? cv.status : 'Välj värmekurva under Inställningar för att låta hemopt ställa den.'}
        </p>
        {cv.enabled && (
          <p className={s.muted} style={{ marginTop: 8 }}>
            Ett steg på kurvan ändrar framledningen {num(cv.coef, 2)}°. Varje grad lägre framledning räknas som {num(cv.save_per_degree * 100, 1)} %
            mindre el till värme. Kurvan hålls inom ±{num(cv.limit, 1)} från utgångsläget.
          </p>
        )}
      </Box>
      {a?.rooms && a.rooms.length > 0 && (
        <Box title="Rummen som avgör">
          <div className={s.scroll}>
            <table className={s.table}>
              <thead><tr><th>Rum</th><th>Värmer</th><th>Temperatur</th><th>Lägst</th><th>Kan sänkas</th><th /></tr></thead>
              <tbody>
                {[...a.rooms].sort((x, y) => y.duty - x.duty).map((r) => (
                  <tr key={r.key}>
                    <td>{r.name}</td><td>{num(r.duty * 100)} %</td><td>{deg(r.temp)}</td><td>{deg(r.floor)}</td>
                    <td>{r.margin == null ? '–' : deg(Math.max(0, r.margin))}</td>
                    <td>
                      {r.starved ? <Badge text="För lite värme" color="orange" /> : r.name === a.limiting ? <Badge text="Avgör" color="blue" /> : null}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className={s.small} style={{ marginTop: 8 }}>”Kan sänkas” är hur mycket framledningen kan sjunka innan rummet behöver värma mer än 80 % av tiden.</p>
        </Box>
      )}
      <Panel title="Framledning och utetemperatur" height={300} actions={range} description="Luckor är tid då värmepumpen inte svarade.">
        {(w, ht) => (
          <TimeChart width={w} height={ht} ts={ts} format={(v) => deg(v)} axis={(v) => deg(v, 0)} lines={[
            { label: 'Framledningens börvärde', values: h?.forward ?? [], color: c[0] },
            { label: 'Ute', values: h?.outdoor ?? [], color: c[1] },
          ]} />
        )}
      </Panel>
      <div className={s.two}>
        <Panel title="Värmekurvans läge" height={240} description="Det skuggade bandet är det område hemopt får använda.">
          {(w, ht) => (
            <TimeChart width={w} height={ht} ts={ts} format={(v) => num(v, 1)}
              band={cv.reference == null ? undefined : { lo: cv.reference - cv.limit, hi: cv.reference + cv.limit }}
              lines={[{ label: 'Kurva', values: h?.curve ?? [], color: c[0], step: true }]} />
          )}
        </Panel>
        <Panel title="Husets effekt" height={240}>
          {(w, ht) => (
            <TimeChart width={w} height={ht} ts={ts} zero format={(v) => `${num(v, 1)} kW`} lines={[{ label: 'Effekt', values: h?.kw ?? [], color: c[0] }]} />
          )}
        </Panel>
      </div>
    </>
  );
}
