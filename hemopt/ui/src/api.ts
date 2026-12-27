export type Num = number | null;

export interface Summary {
  cost: number; cost_without: number; save_temp: number; save_curve: number; save_shift: number;
  kwh_saved: number; kwh_total: number; kwh_heat: number; saved: number; low: number; high: number; days: number;
}
export interface Day {
  day: string; level: number; t_out: number; t_in: number; kwh_total: number; kwh_heat: number;
  cost: number; cost_without: number; save_temp: number; save_curve: number; save_shift: number; hp_ok: boolean;
}
export interface RoomNeed {
  key: string; name: string; duty: number; temp: number; floor: number; margin: Num; starved: boolean; cold: boolean;
}
export interface Overview {
  version: string; ready: boolean; setup_done: boolean; missing: string[]; level: number; contract: string;
  ha_online: boolean; hp_alive: boolean | null; errors: string[];
  now: { indoor: Num; outdoor: Num; price: Num; price_word: string };
  warnings: Array<{ title: string; text: string }>;
  tips: Array<{ title: string; text: string }>;
  events: Array<{ ts: number; text: string }>;
  summary: { levels: Record<string, { name: string; d30_cost: number; d30_kwh: number; days: number }> };
  savings: {
    since: string | null; total: Summary; month: Summary; d30: Summary; days: Day[];
    check: null | {
      expected_kwh: number; actual_kwh: number; pct: number; pm_pct: number;
      days_before: number; days_after: number; verdict: string;
    };
    contracts: { days: number; daily: number; hourly: number; quarterly: number; quarter_l3: number };
  };
  curve: {
    enabled: boolean; status: string; reference: Num; current: Num; limit: number; coef: number;
    save_per_degree: number;
    advice: null | {
      ok: boolean; text: string; offset: number; target: number; supply: Num; supply_target: Num;
      limiting: string | null; starved: string[] | null; rooms: RoomNeed[] | null;
    };
  };
  plan: null | {
    hours: Array<{ ts: number; price: number; power: number; temp: Num; out: number; forecast: boolean }>;
    band: { lo: number; hi: number };
  };
  model: { trained: boolean; days: number; tau_h: number; per_degree: number; cop: Num; r2: number; dhw_kwh_day: number };
}
export interface Room {
  key: string; name: string; enabled: boolean; curve: boolean; target: number; flex: number; band: [number, number];
  current: Num; setpoint: Num; heating: boolean; stat: null | { duty: Num; mode: string };
}
export interface History {
  ts: number[]; kw: Num[]; outdoor: Num[]; forward: Num[]; hot_water: Num[]; curve: Num[]; indoor: Num[];
  rooms: Record<string, Num[]>;
}
export interface Setup {
  done: boolean; total_power_entity: string | null; outdoor_entity: string | null; weather_entity: string | null;
  price: { area: string; contract: string; adders_ore: number; vat: number };
  heat_pump: {
    heating_kwh_entities: string[]; hot_water_kwh_entities: string[]; curve_entity: string | null;
    curve_max_step: number; curve_max_total: number;
    ext_ports: Array<{ entity: string; name: string; function: string }>;
    [k: string]: unknown;
  };
  rooms: Array<{ key: string; name: string; climate_entity: string; enabled: boolean; [k: string]: unknown }>;
  [k: string]: unknown;
}
export interface Ent { entity_id: string; name: string; current?: Num; target?: Num }
export interface Found {
  suggestion: Setup; power: Ent[]; outdoor: Ent[]; weather: Ent[]; thermostats: Ent[]; energy: Ent[];
  curve: Ent[]; ext: Ent[]; temperatures: Ent[];
}

export async function api<T>(path: string, body?: unknown): Promise<T> {
  const r = await fetch(
    `api/${path}`,
    body === undefined
      ? {}
      : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) },
  );
  if (!r.ok) {
    const detail = await r.json().then((j) => j.detail, () => null);
    throw new Error(typeof detail === 'string' ? detail : r.statusText || `fel ${r.status}`);
  }
  return r.json();
}

const nf = (d: number) => new Intl.NumberFormat('sv-SE', { minimumFractionDigits: d, maximumFractionDigits: d });
const f0 = nf(0), f1 = nf(1), f2 = nf(2);
export const num = (v: Num | undefined, d = 0) => (v == null ? '–' : (d === 0 ? f0 : d === 1 ? f1 : f2).format(v));
export const kr = (v: Num | undefined) => (v == null ? '–' : `${num(Math.round(v) || 0)} kr`);
export const signed = (v: number) => `${Math.round(v) > 0 ? '+' : ''}${kr(v)}`;
export const deg = (v: Num | undefined, d = 1) => (v == null ? '–' : `${num(v, d)}°`);
