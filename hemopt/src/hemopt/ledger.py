"""Bokföring per dygn: vad varje nivå drog och kostade."""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta

import numpy as np

from .config import Level, Setup
from .control import curve_effect_for
from .model import HouseModel, indoor_entities
from .rooms import RoomStat, room_stats
from .simulate import DT, house_band, simulate_day
from .store import Store

_LOGGER = logging.getLogger(__name__)
Q = 900


def level_at(log: list[list[int]], ts: int) -> Level:
    """Vilken nivå som var aktiv vid en tidpunkt (logg: [[ts, nivå], ...])."""
    lvl = Level.OFF
    for t, v in log:
        if t <= ts:
            lvl = Level(v)
    return lvl


def quarter_means(store: Store, entity: str, start: int, end: int) -> dict[int, float]:
    return {
        r["q"]: r["v"]
        for r in store.query(
            "SELECT (ts/900)*900 AS q, AVG(value) AS v FROM samples WHERE entity_id = ?"
            " AND ts >= ? AND ts < ? GROUP BY q",
            (entity, start, end),
        )
    }


def spread_hourly(
    times: np.ndarray, total: np.ndarray, base_q: float, *series: np.ndarray
) -> list[np.ndarray]:
    """Värmepumpens räknare ger kWh per timme. Fördela varje timme på
    kvartarna efter elmätarens profil (det som går över hushållets basnivå),
    så att värmen hamnar i de kvartar då kompressorn faktiskt gick. Summan
    per timme behålls, men aldrig mer än elmätaren visar för kvarten."""
    hours = times // 3600
    excess = np.maximum(total - base_q, 0.0)
    out = [np.array(s, dtype=float) for s in series]
    for h in np.unique(hours):
        sel = hours == h
        e = excess[sel]
        w = e / e.sum() if e.sum() > 1e-6 else np.full(int(sel.sum()), 1.0 / sel.sum())
        for o in out:
            o[sel] = o[sel].sum() * w
    s = np.sum(out, axis=0)
    f = np.where(s > total, total / np.maximum(s, 1e-9), 1.0)
    return [o * f for o in out]


def day_bounds(day: date) -> tuple[int, int]:
    start = int(datetime(day.year, day.month, day.day).astimezone().timestamp())
    end = int(datetime.combine(day + timedelta(days=1), datetime.min.time()).astimezone().timestamp())
    return start, end


def book_day(
    store: Store,
    setup: Setup,
    model: HouseModel,
    baseline: dict[str, float],
    level_log: list[list[int]],
    day: date,
    stats: dict[str, RoomStat] | None = None,
) -> bool:
    start, end = day_bounds(day)
    times = np.arange(start, end, Q)
    n = len(times)
    rooms = indoor_entities(setup)
    temps = []
    for ent, w in rooms.values():
        q = quarter_means(store, ent, start, end)
        temps.append(([q.get(int(t), np.nan) for t in times], w))
    if not temps:
        return False
    arr = np.array([t for t, _ in temps], dtype=float)
    wts = np.array([w for _, w in temps])[:, None] * ~np.isnan(arr)
    with np.errstate(invalid="ignore"):
        t_in = np.nansum(np.nan_to_num(arr) * wts, axis=0) / wts.sum(axis=0)
    outdoor = setup.outdoor_entity or f"{setup.weather_entity}:temperature"
    oq = quarter_means(store, outdoor, start, end)
    t_out = np.array([oq.get(int(t), np.nan) for t in times])
    pq = quarter_means(store, setup.total_power_entity or "", start, end)
    total = np.array([pq.get(int(t), np.nan) for t in times])
    total = np.where(total > 50, total / 1000, total) * DT  # kWh per kvart
    prices = store.prices(start, end)
    spot = np.array([prices.get(int(t), np.nan) for t in times])

    valid = ~np.isnan(t_in) & ~np.isnan(t_out) & ~np.isnan(total) & ~np.isnan(spot)
    if valid.sum() < n * 0.85:
        return False
    # Små luckor fylls med närmaste värde.
    idx = np.arange(n)
    for a in (t_in, t_out, total, spot):
        bad = np.isnan(a)
        if bad.any():
            a[bad] = np.interp(idx[bad], idx[~bad], a[~bad])

    hp = store.hp_hours(start, end)
    hp_ok = len(hp) >= 22
    if hp_ok:
        heat = (
            np.array(
                [(hp.get((int(t) // 3600) * 3600) or {"heat_kwh": 0})["heat_kwh"] or 0 for t in times],
                dtype=float,
            )
            / 4
        )
        dhw = (
            np.array(
                [(hp.get((int(t) // 3600) * 3600) or {"dhw_kwh": 0})["dhw_kwh"] or 0 for t in times],
                dtype=float,
            )
            / 4
        )
        # Värmepumpens räknare kan stå still ett dygn och sedan komma ikapp.
        # Stämmer de inte med elmätaren används elmätaren i stället.
        rest = total.sum() - heat.sum() - dhw.sum()
        base_day = model.base_kw * 24
        hp_ok = 0.4 * base_day <= rest <= 2.5 * base_day
        if hp_ok:
            heat, dhw = spread_hourly(times, total, model.base_kw * DT, heat, dhw)
    if not hp_ok:
        dhw = np.full(n, model.dhw_kwh_day / 96)
        heat = np.maximum(total - model.base_kw * DT - dhw, 0)
    other = np.maximum(total - heat, 0)

    active = level_at(level_log, start + 43200)
    band = house_band(setup, baseline, stats)
    gain = 1.0
    cop_base = store.get("cop_baseline")
    # Bättre verkningsgrad räknas bara in när kurvan bevisligen påverkar
    # framledningen och hemopt faktiskt har sänkt den.
    eff = curve_effect_for(store, setup)
    cv = store.get("curve") or {}
    curve_works = bool(
        eff and eff.get("ok") and cv.get("entity") == setup.heat_pump.curve_entity and cv.get("offset")
    )
    if active != Level.OFF and cop_base and hp_ok and curve_works:
        out_sum = sum((r["heat_out"] or 0) for r in hp.values())
        in_sum = sum((r["heat_kwh"] or 0) for r in hp.values())
        if in_sum > 2 and out_sum > 0:
            gain = float(np.clip((out_sum / in_sum) / cop_base, 0.85, 1.5))
    results = simulate_day(
        model,
        setup,
        band,
        times,
        t_out,
        spot,
        t_in,
        heat,
        other,
        active,
        cop_gain=gain,
        dhw_actual=np.minimum(dhw, other) if hp_ok else None,
        heat_max_run=(store.get("ext_guard") or {}).get("max_run"),
    )
    key = day.isoformat()
    for r in results:
        store.put_level_day(key, int(r.level), r.kwh, r.cost, r.cold_dh, r.measured)
    return True


def rebuild(
    store: Store,
    setup: Setup,
    model: HouseModel,
    baseline: dict[str, float],
    level_log: list[list[int]],
    days: int = 120,
) -> int:
    first = store.first_sample_ts()
    if not first:
        return 0
    today = date.today()
    update_cop_baseline(store, level_log)
    day = max(date.fromtimestamp(first), today - timedelta(days=days))
    stats = room_stats(store, setup, int(datetime.now().timestamp()))
    booked = 0
    while day < today:
        try:
            booked += book_day(store, setup, model, baseline, level_log, day, stats)
        except Exception:  # noqa: BLE001 – ett trasigt dygn ska inte stoppa resten
            _LOGGER.exception("kunde inte bokföra %s", day)
        day += timedelta(days=1)
    return booked


def dhw_shift_saving(store: Store, setup: Setup, days: int = 30) -> tuple[float, int]:
    """Vad en EXT-ingång som blockerar varmvattnet hade sparat med kvartspris
    de senaste dygnen (kr, antal dygn)."""
    from .ext import block_mask, shift_dhw
    from .prices import unit_price

    total, n = 0.0, 0
    today = date.today()
    for k in range(days, 0, -1):
        start, end = day_bounds(today - timedelta(days=k))
        hp = store.hp_hours(start, end)
        pr = store.prices(start, end)
        if len(hp) < 22 or len(pr) < 90:
            continue
        times = range(start, end, Q)
        rows = [hp.get(t // 3600 * 3600) for t in times]
        dhw = np.array([((r["dhw_kwh"] if r else 0) or 0) / 4 for r in rows])
        q = np.array([unit_price(pr.get(t, np.nan), setup.price) for t in times])
        if np.isnan(q).any():
            q = np.where(np.isnan(q), np.nanmean(q), q)
        total += float((dhw * q).sum() - (shift_dhw(dhw, block_mask(q)) * q).sum())
        n += 1
    return total, n


def update_cop_baseline(store: Store, level_log: list[list[int]]) -> None:
    """COP under dygn utan styrning: referensen för hur bra värmepumpen gick
    innan hemopt började sänka kurvan. Låses när styrningen väl börjat."""
    if store.get("cop_baseline") and any(v != int(Level.OFF) for _, v in level_log):
        return
    first_control = next((t for t, v in level_log if v != int(Level.OFF)), None)
    until = first_control or int(datetime.now().timestamp())
    rows = store.query(
        "SELECT SUM(heat_out) AS o, SUM(heat_kwh) AS i FROM hp_hours WHERE ts >= ? AND ts < ?"
        " AND heat_out IS NOT NULL AND heat_kwh IS NOT NULL",
        (until - 30 * 86400, until),
    )
    if rows and rows[0]["i"] and rows[0]["i"] > 20:
        store.put("cop_baseline", rows[0]["o"] / rows[0]["i"])
