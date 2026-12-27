"""Husets temperaturband och den billigaste värmeplanen inom det."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .config import Setup
from .model import HouseModel
from .rooms import RoomStat, house_temp

DT = 0.25  # timmar per kvart
PENALTY = 25.0  # kr per grad·timme utanför komfortbandet i planeringen


@dataclass
class Band:
    lo: float
    hi: float
    target: float
    baseline: float  # där termostaterna står utan styrning


def house_band(
    setup: Setup, baseline: dict[str, float] | None = None, stats: dict[str, RoomStat] | None = None
) -> Band:
    """Husets temperaturband, räknat på vad rummen faktiskt håller vid
    respektive börvärde (se ``rooms``). Utan rumsdata följer varje rum sitt
    börvärde."""
    rooms = setup.active_rooms
    if not rooms:
        return Band(20.5, 21.5, 21.0, 21.0)
    st = stats or {}
    base = baseline or {}
    return Band(
        lo=house_temp(rooms, st, {r.key: r.band[0] for r in rooms}),
        hi=house_temp(rooms, st, {r.key: r.band[1] for r in rooms}),
        target=house_temp(rooms, st, {r.key: r.target for r in rooms}),
        baseline=house_temp(rooms, st, {r.key: base.get(r.key, r.target) for r in rooms}),
    )


def plan_heat(
    model: HouseModel,
    t_out: np.ndarray,
    cost_per_kwh: np.ndarray,
    t0: float,
    band: Band,
    max_kw: float,
) -> tuple[np.ndarray, np.ndarray]:
    """Billigaste värmeplan som håller huset i bandet (dynamisk programmering).

    Huset beskrivs med en tröghet: dT/dt = (P − k·(T − ute) − m) / (τ·k).
    Värme som finns kvar vid horisontens slut värderas till snittpriset, så
    planen varken tömmer eller överladdar huset bara för att horisonten tar slut.
    """
    n = len(t_out)
    grid = np.arange(min(band.lo, t0) - 0.4, max(band.hi, t0) + 0.4 + 1e-9, 0.05)
    acts = np.linspace(0.0, max_kw, 17)
    cap = model.tau_h * model.k  # kWh el per grad lagrad i huset
    avg = float(np.mean(cost_per_kwh))
    value = (t0 - grid) * cap * avg  # slutvärde: lagrad värme
    policy = np.zeros((n, len(grid)), dtype=np.int16)
    out_of_band = np.maximum(band.lo - grid, 0) + np.maximum(grid - band.hi, 0)
    for i in range(n - 1, -1, -1):
        drift = (acts[None, :] - model.k * (grid[:, None] - t_out[i]) - model.m) / cap
        nxt = grid[:, None] + DT * drift
        cost = (
            cost_per_kwh[i] * acts[None, :] * DT
            + PENALTY * DT * out_of_band[:, None]
            + np.interp(nxt, grid, value)
        )
        # utanför gridet: straffa extra så planen inte driver iväg
        cost += np.where((nxt < grid[0]) | (nxt > grid[-1]), PENALTY, 0.0)
        best = np.argmin(cost, axis=1)
        policy[i] = best
        value = cost[np.arange(len(grid)), best]
    power = np.zeros(n)
    temps = np.zeros(n + 1)
    temps[0] = t0
    for i in range(n):
        j = int(np.clip(np.searchsorted(grid, temps[i]), 0, len(grid) - 1))
        p = acts[policy[i, j]]
        power[i] = p
        drift = (p - model.k * (temps[i] - t_out[i]) - model.m) / cap
        temps[i + 1] = temps[i] + DT * drift
    return power, temps
