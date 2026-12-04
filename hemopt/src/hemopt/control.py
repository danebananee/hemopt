"""Översätter vald nivå och plan till börvärden i Home Assistant.

* Nivå 1 rör ingenting. Vid byte till nivå 1 återställs termostaterna till
  de värden de hade innan hemopt började styra.
* Nivå 2 håller varje rum på den lägsta temperatur användaren godkänt.
* Nivå 3 följer planen: varmare inom bandet när elen är billig, svalare
  när den är dyr. Rum utan flexibilitet hålls på önskad temperatur.

Värmekurvan justeras högst en gång per dygn, i små steg och inom en ram
kring utgångsläget, och bara på nivå 2 och 3.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

import numpy as np

from .config import Level, Room, Setup
from .ext import DHW_MAX_RUN, HEAT_MAX_RUN, MIN_GAP, block_mask, heat_block_ok
from .ha import HomeAssistant
from .simulate import Band
from .store import Store

_LOGGER = logging.getLogger(__name__)


def snap(value: float, step: float = 0.5) -> float:
    return round(value / step) * step


def room_setpoint(room: Room, level: Level, fraction: float | None) -> float:
    lo, hi = room.band
    if level == Level.ENERGY or fraction is None:
        return snap(lo)
    return snap(lo + max(0.0, min(1.0, fraction)) * (hi - lo))


@dataclass
class Controller:
    ha: HomeAssistant
    store: Store

    async def _write(self, entity: str, current: float | None, value: float, reason: str) -> bool:
        if current is not None and abs(current - value) < 0.05:
            return False
        await self.ha.set_temperature(entity, value)
        self.store.log_write(int(time.time()), entity, current, value, reason)
        _LOGGER.info("%s: %s -> %s (%s)", entity, current, value, reason)
        return True

    async def capture_baseline(self, setup: Setup) -> dict[str, float]:
        """Spara termostaternas egna värden innan hemopt tar över."""
        base = self.store.get("baseline", {}) or {}
        for r in setup.active_rooms:
            if r.key in base:
                continue
            s = await self.ha.state(r.climate_entity)
            t = (s or {}).get("attributes", {}).get("temperature")
            if t is not None:
                base[r.key] = float(t)
        self.store.put("baseline", base)
        return base

    async def restore_baseline(self, setup: Setup) -> None:
        base = self.store.get("baseline", {}) or {}
        for r in setup.active_rooms:
            if r.key in base:
                s = await self.ha.state(r.climate_entity)
                cur = (s or {}).get("attributes", {}).get("temperature")
                await self._write(r.climate_entity, cur, base[r.key], "nivå 1: återställd")
        curve = self.store.get("curve", {}) or {}
        ent = setup.heat_pump.curve_entity
        if ent and "reference" in curve:
            s = await self.ha.state(ent)
            cur = (s or {}).get("attributes", {}).get("temperature")
            await self._write(ent, cur, curve["reference"], "nivå 1: kurvan återställd")
            curve["offset"] = 0.0
            self.store.put("curve", curve)

    async def apply(self, setup: Setup, level: Level, fraction: float | None) -> list[dict]:
        if level == Level.OFF:
            return []
        changes = []
        for r in setup.active_rooms:
            target = room_setpoint(r, level, fraction)
            s = await self.ha.state(r.climate_entity)
            if not s or s.get("state") in ("unavailable", "unknown"):
                continue
            cur = s.get("attributes", {}).get("temperature")
            why = "spara energi" if level == Level.ENERGY else "spara pengar"
            if await self._write(r.climate_entity, cur, target, why):
                changes.append({"room": r.name, "from": cur, "to": target})
        return changes

    async def adjust_curve(
        self, setup: Setup, level: Level, deficit: float, surplus_share: float
    ) -> str | None:
        """Sänk kurvan när alla rum når sitt börvärde med marginal, höj när
        något rum inte når det. ``deficit``: största genomsnittliga underskott
        (°C) senaste dygnet. ``surplus_share``: andel av tiden termostaterna
        stod stängda."""
        ent, hp = setup.heat_pump.curve_entity, setup.heat_pump
        if level == Level.OFF or not ent:
            return None
        curve = self.store.get("curve", {}) or {}
        today = time.strftime("%Y-%m-%d")
        if curve.get("last_day") == today:
            return None
        s = await self.ha.state(ent)
        cur = (s or {}).get("attributes", {}).get("temperature")
        if cur is None:
            return None
        curve.setdefault("reference", float(cur))
        ref = curve["reference"]
        step = hp.curve_max_step
        if deficit > 0.4:
            new = min(cur + step, ref + hp.curve_max_total)
            why = "något rum når inte sin temperatur"
        elif deficit < 0.15 and surplus_share > 0.35:
            new = max(cur - step, ref - hp.curve_max_total)
            why = "alla rum når sin temperatur med marginal"
        else:
            new = cur
            why = ""
        curve["last_day"] = today
        self.store.put("curve", curve)
        if abs(new - cur) >= 0.05:
            await self._write(ent, cur, round(new, 1), f"värmekurva: {why}")
            return f"{'Höjde' if new > cur else 'Sänkte'} värmekurvan {abs(new - cur):.1f} grader: {why}."
        return None


async def _flag_state(ha: HomeAssistant, entity: str) -> bool | None:
    s = await ha.state(entity)
    if not s or s.get("state") in ("unavailable", "unknown"):
        return None
    if entity.startswith(("switch.", "input_boolean.")):
        return s.get("state") == "on"
    t = s.get("attributes", {}).get("temperature")
    return bool(t and float(t) >= 0.5)


async def apply_ext(
    ctl: Controller,
    setup: Setup,
    level: Level,
    day_prices: np.ndarray,
    qi: int,
    planned_kw: float,
    t_in: float | None,
    band: Band,
    release: bool = False,
) -> list[str]:
    """Sätt EXT-ingångarna. ``day_prices``: dygnets kvartspriser (kr/kWh),
    ``qi``: aktuell kvart i dygnet. Returnerar händelser att visa."""
    now = int(time.time())
    state = ctl.store.get("ext", {}) or {}
    events = []
    mask = block_mask(day_prices) if len(day_prices) else np.zeros(0, dtype=bool)
    for p in setup.heat_pump.ext_ports:
        if p.function not in ("dhw", "heat"):
            continue
        st = state.setdefault(p.entity, {"on_since": None, "off_since": 0})
        cur = await _flag_state(ctl.ha, p.entity)
        if cur and not st["on_since"]:
            st["on_since"] = now  # var redan på (t.ex. efter omstart)
        want = False
        if level == Level.COST and not release and 0 <= qi < len(day_prices):
            if p.function == "dhw":
                want = bool(mask[qi])
                max_run = DHW_MAX_RUN
            else:
                want = t_in is not None and heat_block_ok(
                    planned_kw, setup.heat_pump.max_kw, float(day_prices[qi]), day_prices, t_in, band.lo
                )
                max_run = HEAT_MAX_RUN
            # Säkerhet: aldrig längre block än tillåtet, och vila emellan.
            if want and st["on_since"] and now - st["on_since"] > max_run * 900 + 300:
                want = False
            if want and not st["on_since"] and now - (st["off_since"] or 0) < MIN_GAP * 900 - 300:
                want = False
        if cur is None or cur == want:
            if cur is not None and not want and st["on_since"]:
                st["on_since"], st["off_since"] = None, now
            continue
        await ctl.ha.set_flag(p.entity, want)
        ctl.store.log_write(now, p.entity, float(cur), float(want), f"EXT {p.function}")
        what = "varmvattnet" if p.function == "dhw" else "värmen"
        if want:
            st["on_since"] = now
            events.append(f"Pausade {what} under dyr el.")
        else:
            st["on_since"], st["off_since"] = None, now
            events.append(f"Släppte pausen för {what}.")
        _LOGGER.info("EXT %s (%s) -> %s", p.entity, p.function, want)
    ctl.store.put("ext", state)
    return events


def plan_fraction(temps: list[float], band: Band, ahead: int = 4) -> float | None:
    """Var i bandet planen vill ha huset om en timme (0 = nedre, 1 = övre)."""
    if not temps or band.hi - band.lo < 0.05:
        return None
    t = temps[min(ahead, len(temps) - 1)]
    return (t - band.lo) / (band.hi - band.lo)
