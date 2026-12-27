"""Husmodellen: hur mycket el värmen kräver och hur snabbt huset svalnar.

Två saker lärs ur historiken:

* **Energisignaturen** – värmens el per timme som funktion av skillnaden
  mellan inne- och utetemperatur: ``el = k·(inne − ute) + m``. Den avgör vad
  en grad mer eller mindre kostar och vad huset drar utan styrning.
* **Tidskonstanten** – hur många timmar det tar för huset att tappa en stor
  del av temperaturskillnaden mot ute. Den avgör hur länge värme kan lagras,
  alltså hur mycket som går att flytta till billiga timmar.

Modellen anpassas robust (Huber), så kvällar med brasa eller öppna fönster
inte drar iväg den.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass

import numpy as np

from .config import Setup
from .health import dead_hours, outdoor_series
from .store import Store

# Höjs när beräkningsmodellen ändras så att historiken bokförs om.
MODEL_VERSION = 3


@dataclass
class HouseModel:
    k: float = 0.09  # kWh el per timme och grad
    m: float = -0.4  # kWh el per timme (internvärme, sol)
    tau_h: float = 60.0  # husets tidskonstant i timmar
    lag_h: int = 3  # hur länge värmen dröjer i golv och element
    cop_heat: float | None = None
    cop_dhw: float | None = None
    dhw_kwh_day: float = 0.0
    base_kw: float = 0.5  # hushållsel utöver värmepumpen
    r2: float = 0.0
    k_rel: float = 0.3  # relativ osäkerhet i k
    days: int = 0
    hours: int = 0
    fitted_at: int = 0
    default: bool = True

    def heat_kw(self, t_in: float, t_out: float) -> float:
        """El till värme i jämvikt (kW)."""
        return max(0.0, self.k * (t_in - t_out) + self.m)

    @property
    def per_degree(self) -> float:
        """Andel av värmeelen som en grad lägre inne sparar vid 5 °C ute."""
        ref = self.heat_kw(21, 5)
        return self.k / ref if ref > 0 else 0.0

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict | None) -> HouseModel:
        if not data:
            return cls()
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**known)


def huber_fit(X: np.ndarray, y: np.ndarray, delta: float = 1.5, iters: int = 20) -> np.ndarray:
    w = np.ones(len(y))
    beta = np.zeros(X.shape[1])
    for _ in range(iters):
        sw = np.sqrt(w)
        beta, *_ = np.linalg.lstsq(X * sw[:, None], y * sw, rcond=None)
        r = y - X @ beta
        s = 1.4826 * np.median(np.abs(r - np.median(r))) or 1e-6
        u = np.abs(r) / (delta * s)
        w = np.where(u <= 1, 1.0, 1.0 / np.maximum(u, 1e-9))
    return beta


@dataclass
class Hourly:
    ts: np.ndarray
    t_in: np.ndarray
    t_out: np.ndarray
    heat: np.ndarray  # kWh el till värme
    dhw: np.ndarray
    total: np.ndarray  # kWh hela huset
    heat_out: np.ndarray
    dhw_out: np.ndarray


def indoor_entities(setup: Setup) -> dict[str, tuple[str, float]]:
    """Rumsgivare och vikt. Utan separat givare används termostatens."""
    out = {}
    for r in setup.active_rooms:
        ent = r.temperature_entity or f"{r.climate_entity}:current"
        out[r.key] = (ent, r.weight)
    return out


def build_hourly(store: Store, setup: Setup, since: int, until: int) -> Hourly:
    rooms = indoor_entities(setup)
    ents = [e for e, _ in rooms.values()]
    outdoor, weather = setup.outdoor_entity or "", f"{setup.weather_entity}:temperature"
    total = setup.total_power_entity or ""
    means = store.hourly_means([*ents, outdoor, weather, total], since, until)
    dead = dead_hours(store, setup, since, until)
    t_outs = outdoor_series(setup, means[outdoor], means[weather], dead)
    hp = store.hp_hours(since, until)
    hours = range((since // 3600) * 3600, until, 3600)
    rows = []
    for h in hours:
        temps = [(means[e].get(h), w) for e, w in rooms.values()]
        temps = [(t, w) for t, w in temps if t is not None]
        t_out = t_outs.get(h)
        tot = means[total].get(h)
        if len(temps) < max(1, len(rooms) // 2) or t_out is None or tot is None:
            continue
        tot_kwh = tot / 1000 if tot > 50 else tot  # W eller kW
        row = hp.get(h) if h not in dead else None
        if row is not None and row["heat_kwh"] is not None:
            heat, dhw = row["heat_kwh"], row["dhw_kwh"] or 0.0
            ho, do = row["heat_out"], row["dhw_out"]
        else:
            heat, dhw, ho, do = math.nan, math.nan, math.nan, math.nan
        t_in = sum(t * w for t, w in temps) / sum(w for _, w in temps)
        rows.append(
            (
                h,
                t_in,
                t_out,
                heat,
                dhw,
                tot_kwh,
                math.nan if ho is None else ho,
                math.nan if do is None else do,
            )
        )
    a = np.array(rows, dtype=float) if rows else np.zeros((0, 8))
    return Hourly(*(a[:, i] for i in range(8)))


def fill_heat(d: Hourly, base_kw: float) -> np.ndarray:
    """Värmens el per timme. Utan värmepumpsmätare: total minus hushållsel."""
    heat = d.heat.copy()
    missing = np.isnan(heat)
    if missing.any():
        heat[missing] = np.maximum(0.0, d.total[missing] - base_kw - np.nan_to_num(d.dhw[missing]))
    return heat


def fit(store: Store, setup: Setup, since: int, until: int, now: int) -> HouseModel:
    d = build_hourly(store, setup, since, until)
    model = HouseModel(fitted_at=now)
    if len(d.ts) < 72:
        return model

    # Hushållsel: totalen minus värmepumpen där den är känd, annars en låg percentil.
    known = ~np.isnan(d.heat)
    if known.sum() > 48:
        base = d.total[known] - d.heat[known] - np.nan_to_num(d.dhw[known])
        model.base_kw = float(np.clip(np.median(base), 0.1, 3.0))
    else:
        model.base_kw = float(np.clip(np.percentile(d.total, 10), 0.1, 3.0))
    heat = fill_heat(d, model.base_kw)

    # Energisignatur på dygnsnivå, räknad på elmätaren: dygnets el minus
    # hushållsel och varmvatten. Elmätaren är exakt, medan värmepumpens egna
    # räknare rapporterar klumpvis och ibland står still i ett dygn.
    dhw_day = float(np.nanmean(d.dhw)) if (~np.isnan(d.dhw)).sum() > 48 else 0.0
    day = (d.ts // 86400).astype(int)
    uniq = np.unique(day)
    rows = []
    for u in uniq:
        sel = day == u
        if sel.sum() >= 20:
            dhw = np.where(np.isnan(d.dhw[sel]), dhw_day, d.dhw[sel])
            p1_heat = np.mean(d.total[sel]) - model.base_kw - np.mean(dhw)
            rows.append((np.mean(d.t_in[sel] - d.t_out[sel]), max(0.0, p1_heat)))
    if len(rows) >= 7:
        X = np.array([[x, 1.0] for x, _ in rows])
        y = np.array([v for _, v in rows])
        k, m = huber_fit(X, y)
        if k > 0.005:
            model.k, model.m = float(k), float(m)
            pred = X @ [k, m]
            model.r2 = float(1 - ((y - pred) ** 2).sum() / max(((y - y.mean()) ** 2).sum(), 1e-9))
            model.default = False
            sxx = float(((X[:, 0] - X[:, 0].mean()) ** 2).sum())
            se = float(np.sqrt(((y - pred) ** 2).sum() / max(len(y) - 2, 1) / max(sxx, 1e-9)))
            model.k_rel = float(np.clip(se / k, 0.15, 1.0))
        model.days = len(rows)

    # Tidskonstant: ΔT_inne = a·(ute − inne) + b·värme(fördröjd) + c. Golv
    # och element lämnar ifrån sig värmen med olika fördröjning; den som
    # förklarar temperaturen bäst väljs.
    best = None
    for lag_h in (2, 3, 4, 6, 8):
        ok = np.where(np.diff(d.ts) == 3600)[0]
        ok = ok[ok >= lag_h]
        if len(ok) <= 72:
            continue
        lag = np.array([heat[i - lag_h + 1 : i + 1].mean() for i in ok])
        X = np.column_stack([d.t_out[ok] - d.t_in[ok], lag, np.ones(len(ok))])
        y = d.t_in[ok + 1] - d.t_in[ok]
        beta = huber_fit(X, y, delta=1.0)
        r = y - X @ beta
        score = float(np.median(np.abs(r)))
        if beta[0] > 0 and beta[1] > 0 and (best is None or score < best[0]):
            best = (score, beta[0], lag_h)
    if best:
        model.tau_h = float(np.clip(1.0 / best[1], 15.0, 250.0))
        model.lag_h = best[2]
    model.hours = int(len(d.ts))

    # Verkningsgrad och varmvatten där mätare finns.
    hk = ~np.isnan(d.heat_out) & ~np.isnan(d.heat)
    if hk.sum() > 48 and d.heat[hk].sum() > 10:
        model.cop_heat = float(d.heat_out[hk].sum() / d.heat[hk].sum())
    dk = ~np.isnan(d.dhw_out) & ~np.isnan(d.dhw)
    if dk.sum() > 48 and d.dhw[dk].sum() > 5:
        model.cop_dhw = float(d.dhw_out[dk].sum() / d.dhw[dk].sum())
    if (~np.isnan(d.dhw)).sum() > 48:
        model.dhw_kwh_day = float(np.nanmean(d.dhw) * 24)
    return model
