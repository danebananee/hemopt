"""Besparingsmodellen: vad hemopts styrning ändrade, orsak för orsak.

Utgångspunkten är alltid det elmätaren visade. Utifrån det räknas vad samma
dygn hade kostat utan styrning, genom att ta bort just de saker hemopt gjorde:

1. **Svalare rum** – hur mycket lägre huset hölls än med dina egna börvärden,
   räknat bara på rum som faktiskt följer sitt börvärde.
2. **Värmekurvan** – lägre framledning ger bättre verkningsgrad. En höjd kurva
   räknas som en kostnad, inte som noll.
3. **Billigare timmar** – samma värme men vid andra klockslag. Med dygnspris
   är den alltid noll.

Summan är besparingen. Den kan vara negativ, och den kan aldrig bli stor bara
för att en mätare krånglar: utan åtgärd ingen besparing.

Som oberoende kontroll jämförs hela husets förbrukning med vad huset brukade
dra vid samma utetemperatur innan styrningen började (``meter_check``).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .config import Level, Setup
from .curve import SAVE_PER_DEGREE
from .ext import block_mask, heat_block_mask, run_with_heat_blocks, shift_dhw
from .model import HouseModel, huber_fit
from .prices import contract_prices, unit_price
from .simulate import DT, Band, plan_heat

CURVE_SIGMA = 0.4  # relativ osäkerhet i besparingen per grad framledning
CONTRACTS = ("daily", "hourly", "quarterly")


@dataclass
class LevelDay:
    level: Level
    kwh: float  # värmens el
    cost: float  # husets elkostnad med hushållets avtal
    cold_dh: float
    measured: bool


@dataclass
class DayBook:
    levels: list[LevelDay]
    kwh_total: float
    kwh_heat: float
    cost: float  # uppmätt
    cost_without: float  # samma dygn utan styrning
    save_temp: float
    save_curve: float
    save_shift: float
    kwh_saved: float
    contracts: dict[str, float]  # dygnets kostnad per elavtal, samma förbrukning
    quarter_l3: float  # nivå 3 med kvartspris

    @property
    def saved(self) -> float:
        return self.save_temp + self.save_curve + self.save_shift


def _shape(profile: np.ndarray) -> np.ndarray:
    s = float(profile.sum())
    return profile / s if s > 1e-6 else np.full(len(profile), 1.0 / len(profile))


def split_day(
    model: HouseModel,
    setup: Setup,
    band: Band,
    times: np.ndarray,
    t_out: np.ndarray,
    spot: np.ndarray,
    t_in: np.ndarray,
    heat: np.ndarray,  # värmens el per kvart (kWh)
    other: np.ndarray,  # all övrig el per kvart (kWh)
    active: Level,
    curve_deg: float = 0.0,  # framledningens ändring av hemopt (minus = sänkt)
    dhw: np.ndarray | None = None,  # varmvattnets del av ``other``
    heat_max_run: int | None = None,
) -> DayBook:
    tl, sl = times.tolist(), spot.tolist()

    def priced(contract: str) -> np.ndarray:
        return np.array([unit_price(p, setup.price) for p in contract_prices(sl, tl, contract)])

    own, quarter = priced(setup.price.contract), priced("quarterly")

    # Lägg bandet så att den aktiva nivån hamnar på dygnets uppmätta
    # temperatur. Då räknas bara skillnaderna mellan nivåerna.
    expected = {Level.OFF: band.baseline, Level.ENERGY: band.lo, Level.COST: (band.lo + band.hi) / 2}
    shift = float(np.mean(t_in)) - expected[active]
    band = Band(band.lo + shift, band.hi + shift, band.target + shift, band.baseline + shift)

    def need(temp: float | np.ndarray) -> np.ndarray:
        return np.maximum(0.0, model.k * (temp - t_out) + model.m) * DT

    base_need = float(need(band.baseline).sum())

    def ratio(temp: float) -> float:
        """Värmebehov vid en annan innetemperatur, relativt utan styrning."""
        if base_need < 1.0:
            return 1.0
        return float(np.clip(need(temp).sum() / base_need, 0.5, 1.5))

    def level3(prices: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        start = float(np.clip(t_in[0], band.lo, band.hi))
        kw = setup.heat_pump.max_kw
        power, temps = plan_heat(model, t_out, prices, start, band, kw)
        if setup.heat_pump.ext("heat"):
            mask = heat_block_mask(prices, heat_max_run)
            power, temps = run_with_heat_blocks(model, t_out, power, start, mask, kw, band.lo)
        return power, temps[1:]

    curve = float(np.clip(1 + SAVE_PER_DEGREE * curve_deg, 0.75, 1.25)) if active != Level.OFF else 1.0
    measured = float(heat.sum())
    r_active = 1.0 if active == Level.OFF else ratio(expected[active] + shift)
    without = measured / (r_active * curve)  # värmens el utan styrning
    # Utan styrning går värmen när huset behöver den. Nivå 1 och 2 flyttar inget.
    flat = _shape(need(band.baseline)) if active == Level.COST else _shape(heat)

    def total(kwh: float, shape: np.ndarray, rest: np.ndarray, prices: np.ndarray) -> float:
        return float(((kwh * shape + rest) * prices).sum())

    def rest3(prices: np.ndarray) -> np.ndarray:
        if dhw is None or not setup.heat_pump.ext("dhw") or active == Level.COST:
            return other
        return other - dhw + shift_dhw(dhw, block_mask(prices))

    def plan3(prices: np.ndarray) -> tuple[float, float, np.ndarray]:
        power, temps = level3(prices)
        kwh = without * ratio(float(temps.mean())) * curve
        return kwh, total(kwh, _shape(power), rest3(prices), prices), temps

    cost = float(((heat + other) * own).sum())
    cost_without = total(without, flat, other, own)
    levels = []
    kwh3, cost3, temps3 = plan3(own)
    for lvl in Level:
        if lvl == active:
            kwh, c, temps = measured, cost, t_in
        elif lvl == Level.OFF:
            kwh, c, temps = without, cost_without, np.full(len(t_out), band.baseline)
        elif lvl == Level.ENERGY:
            kwh = without * ratio(band.lo) * curve
            c, temps = total(kwh, flat, other, own), np.full(len(t_out), band.lo)
        else:
            kwh, c, temps = kwh3, cost3, temps3
        cold = float(np.maximum(band.lo - 0.25 - temps, 0).sum() * DT)
        levels.append(LevelDay(lvl, kwh, c, cold, lvl == active))

    pw = float((flat * own).sum())  # värmens snittpris utan flytt
    save_temp = without * (1 - r_active) * pw
    save_curve = without * r_active * (1 - curve) * pw
    return DayBook(
        levels=levels,
        kwh_total=float((heat + other).sum()),
        kwh_heat=measured,
        cost=cost,
        cost_without=cost_without,
        save_temp=save_temp,
        save_curve=save_curve,
        save_shift=cost_without - cost - save_temp - save_curve,
        kwh_saved=without - measured,
        contracts={c: float(((heat + other) * priced(c)).sum()) for c in CONTRACTS},
        quarter_l3=plan3(quarter)[1],
    )


def summarize(rows: list[dict], k_rel: float) -> dict[str, float]:
    """Summera dygn och ange ett rimligt intervall. Felen i husmodellen och i
    kurvans verkan är samma varje dygn, så de läggs ihop rakt av."""
    keys = (
        "cost",
        "cost_without",
        "save_temp",
        "save_curve",
        "save_shift",
        "kwh_saved",
        "kwh_total",
        "kwh_heat",
    )
    out = {k: float(sum(r[k] for r in rows)) for k in keys}
    out["saved"] = out["save_temp"] + out["save_curve"] + out["save_shift"]
    sigma = float(
        np.sqrt(
            (out["save_temp"] * k_rel) ** 2
            + (out["save_curve"] * CURVE_SIGMA) ** 2
            + (out["save_shift"] * 0.2) ** 2
        )
    )
    out["low"], out["high"] = out["saved"] - 1.64 * sigma, out["saved"] + 1.64 * sigma
    out["days"] = len(rows)
    return out


def meter_check(
    before: list[tuple[float, float]], after: list[tuple[float, float]]
) -> dict[str, float | int | str] | None:
    """Elmätaren före och efter: ``(utetemperatur, kWh)`` per dygn.

    Husets normala förbrukning som funktion av utetemperaturen räknas på
    dygnen före styrningen och jämförs med dygnen efter. Fångar allt som
    ändrats i huset, även brasa och gäster, så intervallet är brett."""
    before = [b for b in before if b[0] < 14]
    after = [a for a in after if a[0] < 14]
    if len(before) < 21 or len(after) < 7:
        return None
    X = np.array([[1.0, 14 - t] for t, _ in before])
    y = np.array([v for _, v in before])
    beta = huber_fit(X, y)
    res = y - X @ beta
    sd = float(res.std(ddof=2))
    # Närliggande dygn liknar varandra, så de är inte helt oberoende.
    rho = float(np.clip(np.corrcoef(res[1:], res[:-1])[0, 1], 0.0, 0.8))
    x = np.array([[1.0, 14 - t] for t, _ in after])
    expected = float((x @ beta).sum())
    actual = float(sum(v for _, v in after))
    n = len(after)
    s = x.sum(axis=0)
    inflate = (1 + rho) / (1 - rho)
    var = sd**2 * inflate * (n + float(s @ np.linalg.pinv(X.T @ X) @ s))
    half = 1.64 * float(np.sqrt(var))
    pct, pm = (actual / expected - 1) * 100, half / expected * 100
    verdict = "lägre" if pct + pm < 0 else "högre" if pct - pm > 0 else "ingen säker skillnad"
    return {
        "expected_kwh": expected,
        "actual_kwh": actual,
        "pct": pct,
        "pm_pct": pm,
        "days_before": len(before),
        "days_after": n,
        "verdict": verdict,
    }
