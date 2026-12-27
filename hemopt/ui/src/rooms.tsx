import { Alert, Badge, Button, InlineSwitch, RadioButtonGroup, useTheme2 } from '@grafana/ui';
import { useCallback, useEffect, useState } from 'react';
import { api, deg, type History, num, type Room } from './api';
import { palette, Panel, TimeChart } from './chart';
import { useUi } from './ui';

const FLEX = [{ label: 'Inget', value: 0 }, { label: '±0,5°', value: 1 }, { label: '±1°', value: 2 }];

export function Rooms() {
  const s = useUi();
  const c = palette(useTheme2());
  const [rooms, setRooms] = useState<Room[] | null>(null);
  const [h, setH] = useState<History | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => api<{ rooms: Room[] }>('rooms').then((r) => setRooms(r.rooms), (e: Error) => setError(e.message)), []);
  useEffect(() => {
    load();
    api<History>('history?hours=168').then(setH, () => setH(null));
  }, [load]);
  const save = async (key: string, body: Partial<Room>) => {
    setBusy(true);
    setError('');
    await api(`rooms/${key}`, body).catch((e: Error) => setError(e.message));
    await load();
    setBusy(false);
  };
  return (
    <>
      {error && <Alert title={`Det gick inte: ${error}`} severity="error" onRemove={() => setError('')} />}
      {rooms?.length === 0 && <p className={s.muted}>Inga rum ännu. Lägg till dem under Inställningar.</p>}
      <div className={s.two}>
        {rooms?.map((r) => (
          <Panel key={r.key} title={r.name} height={300}
            actions={r.stat?.mode === 'full' ? <Badge text="För lite värme" color="orange" /> : r.heating ? <Badge text="Värmer" color="blue" /> : undefined}>
            {(w, ht) => (
              <div style={{ display: 'grid', gap: 8 }}>
                <div className={s.row}>
                  <span><span className={s.figure}>{deg(r.current)}</span>{' '}
                    <span className={s.small}>{r.stat?.duty != null && `värmer ${num(r.stat.duty * 100)} % av tiden`}</span></span>
                  <span className={s.row}>
                    <Button size="sm" variant="secondary" icon="minus" aria-label={`Sänk ${r.name}`} disabled={busy} onClick={() => save(r.key, { target: r.target - 0.5 })} />
                    <strong>{deg(r.target)}</strong>
                    <Button size="sm" variant="secondary" icon="plus" aria-label={`Höj ${r.name}`} disabled={busy} onClick={() => save(r.key, { target: r.target + 0.5 })} />
                  </span>
                </div>
                <div className={s.row}>
                  <span className={s.row}><span className={s.small}>Får variera</span>
                    <RadioButtonGroup size="sm" options={FLEX} value={r.flex} disabled={busy} onChange={(flex) => save(r.key, { flex })} aria-label={`Hur mycket ${r.name} får variera`} /></span>
                  <InlineSwitch label="Påverkar värmekurvan" showLabel transparent value={r.curve} disabled={busy}
                    onChange={(e) => save(r.key, { curve: e.currentTarget.checked })} />
                </div>
                <TimeChart width={w} height={ht - 76} ts={h?.ts ?? []} format={(v) => deg(v)} band={{ lo: r.band[0], hi: r.band[1] }}
                  lines={[{ label: r.name, values: h?.rooms[r.key] ?? [], color: c[0] }]} />
              </div>
            )}
          </Panel>
        ))}
      </div>
    </>
  );
}
