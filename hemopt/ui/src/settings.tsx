import { Alert, Button, Checkbox, Combobox, Field, Input, MultiCombobox, RadioButtonGroup } from '@grafana/ui';
import { useEffect, useState } from 'react';
import { api, deg, type Ent, type Found, num, type Setup } from './api';
import { Box, useUi } from './ui';

const CONTRACTS = [{ label: 'Dygnspris', value: 'daily' }, { label: 'Timpris', value: 'hourly' }, { label: 'Kvartspris', value: 'quarterly' }];
const EXT = [{ label: 'Används inte', value: 'none' }, { label: 'Blockerar varmvatten', value: 'dhw' }, { label: 'Blockerar värme', value: 'heat' }];
const AREAS = ['SE1', 'SE2', 'SE3', 'SE4'].map((v) => ({ label: v, value: v }));

/** Listan från Home Assistant plus det som redan är valt, så att en enhet som
 *  tillfälligt är borta inte tappas när man sparar. */
const options = (list: Ent[], chosen: Array<string | null>) => {
  const out = list.map((e) => ({ label: e.name, value: e.entity_id, description: e.entity_id }));
  for (const v of chosen) if (v && !out.some((o) => o.value === v)) out.push({ label: v, value: v, description: 'Svarar inte just nu' });
  return out;
};

export function Settings({ saved }: { saved: () => void }) {
  const s = useUi();
  const [cfg, setCfg] = useState<Setup | null>(null);
  const [found, setFound] = useState<Found | null>(null);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    Promise.all([api<Setup>('setup'), api<Found>('discover')]).then(
      ([a, f]) => { setFound(f); setCfg(a.done ? a : { ...f.suggestion, price: a.price }); },
      (e: Error) => setMsg({ ok: false, text: e.message }),
    );
  }, []);
  if (!cfg || !found) return msg ? <Alert title={msg.text} severity="error" /> : <p className={s.muted}>Hämtar enheter från Home Assistant …</p>;

  const set = (patch: Partial<Setup>) => setCfg({ ...cfg, ...patch });
  const price = (patch: Partial<Setup['price']>) => set({ price: { ...cfg.price, ...patch } });
  const hp = cfg.heat_pump;
  const pump = (patch: Partial<Setup['heat_pump']>) => set({ heat_pump: { ...hp, ...patch } });
  const ports = [...hp.ext_ports];
  for (const e of found.ext) if (!ports.some((p) => p.entity === e.entity_id)) ports.push({ entity: e.entity_id, name: e.name, function: 'none' });
  const thermostats = options(found.thermostats, cfg.rooms.map((r) => r.climate_entity));
  const toggle = (entity: string, enabled: boolean) => {
    if (cfg.rooms.some((r) => r.climate_entity === entity)) {
      set({ rooms: cfg.rooms.map((r) => (r.climate_entity === entity ? { ...r, enabled } : r)) });
    } else {
      const fresh = found.suggestion.rooms.find((r) => r.climate_entity === entity);
      if (fresh) set({ rooms: [...cfg.rooms, { ...fresh, enabled }] });
    }
  };
  const save = async () => {
    setBusy(true);
    try {
      const r = await api<{ missing: string[] }>('setup', cfg);
      setMsg(r.missing.length ? { ok: false, text: `Sparat, men det saknas: ${r.missing.join(', ')}` } : { ok: true, text: 'Sparat' });
      setCfg(await api<Setup>('setup'));
      saved();
    } catch (e) {
      setMsg({ ok: false, text: `Kunde inte spara: ${(e as Error).message}` });
    }
    setBusy(false);
  };
  return (
    <div className={s.form}>
      <Box title="Elavtal">
        <Field label="Elområde"><RadioButtonGroup options={AREAS} value={cfg.price.area} onChange={(area) => price({ area })} /></Field>
        <Field label="Så betalar du elen"><RadioButtonGroup options={CONTRACTS} value={cfg.price.contract} onChange={(contract) => price({ contract })} /></Field>
        <Field label="Avgifter och skatt" description="Allt utöver spotpriset, med moms: påslag, energiskatt och överföring." noMargin>
          <Input id="adders" type="number" width={20} suffix="öre/kWh" min={0} value={cfg.price.adders_ore} onChange={(e) => price({ adders_ore: Number(e.currentTarget.value) })} />
        </Field>
      </Box>
      <Box title="Mätning">
        <Field label="Husets elmätare"><Combobox options={options(found.power, [cfg.total_power_entity])} value={cfg.total_power_entity} onChange={(o) => set({ total_power_entity: o.value })} placeholder="Välj" /></Field>
        <Field label="Utetemperatur" description="Lämna tomt för att använda väderprognosen.">
          <Combobox isClearable options={options(found.outdoor.length ? found.outdoor : found.temperatures, [cfg.outdoor_entity])} value={cfg.outdoor_entity} onChange={(o) => set({ outdoor_entity: o?.value ?? null })} />
        </Field>
        <Field label="Väderprognos" noMargin>
          <Combobox isClearable options={options(found.weather, [cfg.weather_entity])} value={cfg.weather_entity} onChange={(o) => set({ weather_entity: o?.value ?? null })} />
        </Field>
      </Box>
      <Box title="Rum som hemopt styr">
        <div className={s.list}>
          {thermostats.map((t) => {
            const r = cfg.rooms.find((x) => x.climate_entity === t.value);
            const e = found.thermostats.find((x) => x.entity_id === t.value);
            return (
              <Checkbox key={t.value} label={r?.name ?? t.label} value={!!r?.enabled} onChange={(ev) => toggle(t.value, ev.currentTarget.checked)}
                description={e ? `Nu ${deg(e.current)}, inställd på ${deg(e.target)}` : 'Svarar inte just nu'} />
            );
          })}
          {!thermostats.length && <p className={s.muted}>Hittade inga termostater i Home Assistant.</p>}
        </div>
      </Box>
      <Box title="Värmepump">
        <Field label="Värmekurva" description={`Ändras högst ${num(hp.curve_max_step, 1)} steg nedåt per dygn och högst ${num(hp.curve_max_total, 1)} från utgångsläget. Lämna tomt för att inte styra den.`}>
          <Combobox isClearable options={options(found.curve, [hp.curve_entity])} value={hp.curve_entity} onChange={(o) => pump({ curve_entity: o?.value ?? null })} />
        </Field>
        <Field label="Elmätare för uppvärmning"><MultiCombobox options={options(found.energy, hp.heating_kwh_entities)} value={hp.heating_kwh_entities} onChange={(v) => pump({ heating_kwh_entities: v.map((x) => x.value) })} /></Field>
        <Field label="Elmätare för varmvatten"><MultiCombobox options={options(found.energy, hp.hot_water_kwh_entities)} value={hp.hot_water_kwh_entities} onChange={(v) => pump({ hot_water_kwh_entities: v.map((x) => x.value) })} /></Field>
        {ports.map((p, i) => (
          <Field key={p.entity} label={p.name || p.entity} description="Välj samma som i värmepumpen. Används bara på nivå 3.">
            <RadioButtonGroup options={EXT} value={p.function} onChange={(f) => pump({ ext_ports: ports.map((q, j) => (i === j ? { ...q, function: f } : q)) })} />
          </Field>
        ))}
      </Box>
      {msg && <Alert title={msg.text} severity={msg.ok ? 'success' : 'error'} onRemove={() => setMsg(null)} />}
      <div><Button onClick={save} disabled={busy} icon="save">{busy ? 'Sparar …' : 'Spara'}</Button></div>
    </div>
  );
}
