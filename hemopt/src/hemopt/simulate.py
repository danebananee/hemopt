"""De tre nivåerna, räknade sida vid sida.

För varje dygn räknas vad värmen hade dragit och kostat på varje nivå:

1. **Ingen styrning** – termostaterna står där du själv ställt dem.
2. **Spara energi** – rummen hålls på den lägsta temperatur du godkänt.
   Ingen hänsyn till när elen är billig.
3. **Spara pengar** – huset laddas med värme när elen är billig och får
   svalna inom ditt komfortband när den är dyr. Prissätts med kvartspris.
   Kan dra fler kWh än nivå 2, men ska bli billigare.

Den nivå som faktiskt körts mäts; de andra räknas fram med husmodellen. Varje
dygn kalibreras modellen mot den uppmätta förbrukningen, så skillnaden mellan
nivåerna bygger på samma väder, samma brasa och samma vanor.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .config import Level, Price, Setup
from .ext import block_mask, heat_block_mask, run_with_heat_blocks, shift_dhw
from .model import HouseModel
from .prices import contract_prices, unit_price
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


@dataclass
class DayResult:
    level: Level
    kwh: float  # värmens el
    cost: float  # husets totala elkostnad för dygnet (kr)
    cold_dh: float  # gradtimmar under komfortbandet
    measured: bool


def simulate_day(
    model: HouseModel,
    setup: Setup,
    band: Band,
    times: np.ndarray,  # kvartar (unix)
    t_out: np.ndarray,
    spot: np.ndarray,
    t_in_actual: np.ndarray,
    heat_actual: np.ndarray,  # uppmätt värmeel per kvart (kWh)
    other_actual: np.ndarray,  # all övrig el per kvart (kWh)
    active: Level,
    cop_gain: float = 1.0,
    dhw_actual: np.ndarray | None = None,  # varmvattnets el per kvart, ingår i other_actual
    heat_max_run: int | None = None,  # längsta värmepaus (kvartar) som tillåts just nu
) -> list[DayResult]:
    """``cop_gain``: hur mycket bättre värmepumpen gick idag än utan styrning
    (lägre kurva ger högre COP). Utan styrning hade samma värme krävt så
    mycket mer el, så nivå 1 räknas upp med faktorn."""
    price: Price = setup.price
    tl = times.tolist()
    own = np.array([unit_price(p, price) for p in contract_prices(spot.tolist(), tl, price.contract)])
    quarter = np.array([unit_price(p, price) for p in spot])

    def steady(t_in: np.ndarray) -> np.ndarray:
        return np.maximum(0.0, model.k * (t_in - t_out) + model.m) * DT

    # Bandet bygger på senaste veckans rum. Flytta det så att den nivå som
    # kördes hamnar på dygnets uppmätta temperatur; då jämförs nivåerna med
    # samma utgångsläge och bara skillnaderna mellan dem räknas.
    if len(t_in_actual):
        expected = {Level.OFF: band.baseline, Level.ENERGY: band.lo, Level.COST: (band.lo + band.hi) / 2}
        shift = float(np.mean(t_in_actual)) - expected[active]
        band = Band(band.lo + shift, band.hi + shift, band.target + shift, band.baseline + shift)

    pred = {
        Level.OFF: steady(t_in_actual if active == Level.OFF else np.full_like(t_out, band.baseline)),
        Level.ENERGY: steady(np.full_like(t_out, band.lo)),
    }
    t0 = float(t_in_actual[0]) if len(t_in_actual) else band.target
    start3 = max(min(t0, band.hi), band.lo)
    p3, temps3 = plan_heat(model, t_out, quarter, start3, band, setup.heat_pump.max_kw)
    if setup.heat_pump.ext("heat"):
        # EXT-ingång som blockerar värmen: pausa under dyra toppar, värm ikapp efteråt.
        p3, temps3 = run_with_heat_blocks(
            model, t_out, p3, start3, heat_block_mask(quarter, heat_max_run), setup.heat_pump.max_kw, band.lo
        )
    pred[Level.COST] = p3 * DT

    # Kalibrering: modellen ska träffa dygnets uppmätta värme vid de
    # temperaturer huset faktiskt hade. Samma faktor används för alla nivåer.
    measured_kwh = float(heat_actual.sum())
    ref = steady(t_in_actual).sum()
    cal = measured_kwh / ref if ref > 0.5 else 1.0
    cal = float(np.clip(cal, 0.5, 1.6))

    # Nivå 3 med EXT-ingång för varmvatten: varmvattnet flyttas bort från
    # dygnets dyraste kvartar. När nivå 3 körs syns det redan i mätningen.
    other3 = other_actual
    if dhw_actual is not None and setup.heat_pump.ext("dhw") and active != Level.COST:
        other3 = other_actual - dhw_actual + shift_dhw(dhw_actual, block_mask(quarter))

    out = []
    for lvl in Level:
        heat = heat_actual if lvl == active else pred[lvl] * cal
        if lvl == Level.OFF and active != Level.OFF:
            heat = heat * cop_gain
        # Uppmätta dygn kostar det elavtalet faktiskt kostar. Nivå 3 räknas
        # annars med kvartspris: vad den hade kostat med ett sådant avtal.
        prices = quarter if lvl == Level.COST and lvl != active else own
        other = other3 if lvl == Level.COST else other_actual
        cost = float(((heat + other) * prices).sum())
        if lvl == active:
            temps = t_in_actual
        elif lvl == Level.OFF:
            temps = np.full_like(t_out, band.baseline)
        elif lvl == Level.ENERGY:
            temps = np.full_like(t_out, band.lo)
        else:
            temps = temps3[1:]
        cold = float(np.maximum(band.lo - 0.25 - temps, 0).sum() * DT)
        out.append(DayResult(lvl, float(heat.sum()), cost, cold, lvl == active))
    return out
