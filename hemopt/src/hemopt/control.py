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
from dataclasses import dataclass, field

import numpy as np

from .config import Level, Room, Setup
from .ext import DHW_MAX_RUN, HEAT_MAX_RUN, MIN_GAP, block_mask, heat_block_allowed, heat_block_mask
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
    # Senaste försök per entitet (värde, tid). Molnstyrda termostater (LK)
    # visar ibland det nya värdet först efter en stund; samma värde skrivs
    # då inte om förrän efter RETRY sekunder.
    _tried: dict[str, tuple[float, float]] = field(default_factory=dict)

    RETRY = 3600

    async def _write(self, entity: str, current: float | None, value: float, reason: str) -> bool:
        if current is not None and abs(current - value) < 0.05:
            self._tried.pop(entity, None)
            return False
        last = self._tried.get(entity)
        if last and abs(last[0] - value) < 0.05 and time.time() - last[1] < self.RETRY:
            return False
        self._tried[entity] = (value, time.time())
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

    async def restore_baseline(self, setup: Setup, only: set[str] | None = None) -> set[str]:
        """Ställ tillbaka termostaternas egna värden (och kurvan). Returnerar
        rummen som ännu inte visar sitt värde: molnstyrda termostater kan
        släpa eller misslyckas utan felmeddelande. ``only``: försök bara
        med dessa rum igen (kurvan rörs då inte)."""
        base = self.store.get("baseline", {}) or {}
        pending: set[str] = set()
        for r in setup.active_rooms:
            if r.key not in base or (only is not None and r.key not in only):
                continue
            s = await self.ha.state(r.climate_entity)
            cur = (s or {}).get("attributes", {}).get("temperature")
            if cur is not None and abs(float(cur) - base[r.key]) < 0.05:
                continue
            pending.add(r.key)
            try:
                await self._write(r.climate_entity, cur, base[r.key], "nivå 1: återställd")
            except Exception:  # noqa: BLE001 – försöks igen
                _LOGGER.exception("kunde inte återställa %s", r.name)
        if only is None:
            await self.restore_curve(setup, "nivå 1: kurvan återställd")
        return pending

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
            try:
                if await self._write(r.climate_entity, cur, target, why):
                    changes.append({"room": r.name, "from": cur, "to": target})
            except Exception:  # noqa: BLE001 – ett rum som inte svarar ska inte stoppa resten
                _LOGGER.exception("kunde inte ställa %s", r.name)
        return changes

    def _curve_state(self, ent: str) -> dict:
        """Kurvans utgångsläge och justering. Gäller alltid det reglage som
        används nu; byts reglaget börjar det om från dess eget värde."""
        curve = self.store.get("curve", {}) or {}
        return curve if curve.get("entity") == ent else {"entity": ent}

    async def restore_curve(self, setup: Setup, why: str) -> None:
        ent = setup.heat_pump.curve_entity
        if not ent:
            return
        curve = self._curve_state(ent)
        if "reference" in curve and curve.get("offset"):
            s = await self.ha.state(ent)
            cur = (s or {}).get("attributes", {}).get("temperature")
            await self._write(ent, cur, curve["reference"], why)
            curve["offset"] = 0.0
            self.store.put("curve", curve)

    async def adjust_curve(
        self,
        setup: Setup,
        level: Level,
        deficit: float,
        surplus_share: float,
        allow_lower: bool = True,
        urgent: bool = False,
    ) -> str | None:
        """Sänk kurvan när alla rum når sitt börvärde med marginal, höj när
        något rum inte når det. ``deficit``: största genomsnittliga underskott
        (°C) senaste dygnet. ``surplus_share``: andel av tiden termostaterna
        stod stängda. ``allow_lower``: falskt när något rum redan får för lite
        värme, så att det inte blir ännu kallare där. ``urgent``: rummen är
        kalla just nu; då höjs kurvan direkt (högst var fjärde timme) i
        stället för vid dygnets kontroll efter klockan 11."""
        ent, hp = setup.heat_pump.curve_entity, setup.heat_pump
        if level == Level.OFF or not ent:
            return None
        curve = self._curve_state(ent)
        today = time.strftime("%Y-%m-%d")
        now = time.time()
        due = curve.get("last_day") != today and time.localtime().tm_hour >= 11
        if not due and not (urgent and now - curve.get("last_ts", 0) > 4 * 3600):
            return None
        s = await self.ha.state(ent)
        cur = (s or {}).get("attributes", {}).get("temperature")
        if cur is None:
            return None
        cur = float(cur)
        curve.setdefault("reference", cur)
        ref = curve["reference"]
        step = hp.curve_max_step
        if deficit > 0.4 or urgent:
            # Höj snabbare än det sänks: ett steg, eller halva sänkningen om den är större.
            new = min(cur + max(step, (ref - cur) / 2), ref + hp.curve_max_total)
            why = "något rum når inte sin temperatur"
        elif deficit < 0.15 and surplus_share > 0.35 and allow_lower:
            new = max(cur - step, ref - hp.curve_max_total)
            why = "alla rum når sin temperatur med marginal"
        else:
            new = cur
            why = ""
        if due:
            curve["last_day"] = today
        curve["offset"] = round(new - ref, 2)
        if abs(new - cur) >= 0.05:
            curve["last_ts"] = now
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


AUX_WINDOW = 3600  # så länge efter en värmepaus som tillsatsen räknas till pausen
GUARD_RESET = 14 * 86400  # så länge utan tillsats innan pauserna förlängs igen


async def _aux_running(ha: HomeAssistant, entity: str | None) -> bool | None:
    if not entity:
        return None
    s = await ha.state(entity)
    try:
        return float((s or {}).get("state")) > 0
    except (TypeError, ValueError):
        return None


def heat_guard(store: Store, now: int) -> dict:
    """Hur långa värmepauser som är tillåtna just nu (kvartar)."""
    g = store.get("ext_guard") or {"max_run": HEAT_MAX_RUN, "since": now, "last_strike": 0}
    if g["max_run"] < HEAT_MAX_RUN and now - g["since"] > GUARD_RESET:
        g["max_run"] = min(HEAT_MAX_RUN, max(2, g["max_run"] * 2))
        g["since"] = now
    return g


async def apply_ext(
    ctl: Controller,
    setup: Setup,
    level: Level,
    day_prices: np.ndarray,
    qi: int,
    t_in: float | None,
    band: Band,
    release: bool = False,
) -> list[str]:
    """Sätt EXT-ingångarna. ``day_prices``: dygnets kvartspriser med det
    elavtal hushållet har (kr/kWh); med dygnspris blir de platta och då
    blockeras inget. ``qi``: aktuell kvart i dygnet. Returnerar händelser."""
    now = int(time.time())
    state = ctl.store.get("ext", {}) or {}
    events = []
    mask = block_mask(day_prices) if len(day_prices) else np.zeros(0, dtype=bool)
    guard = heat_guard(ctl.store, now)
    aux = await _aux_running(ctl.ha, setup.heat_pump.aux_entity) if setup.heat_pump.ext("heat") else None
    for p in setup.heat_pump.ext_ports:
        if p.function not in ("dhw", "heat"):
            continue
        st = state.setdefault(p.entity, {"on_since": None, "off_since": 0})
        cur = await _flag_state(ctl.ha, p.entity)
        if cur and not st["on_since"]:
            st["on_since"] = now  # var redan på (t.ex. efter omstart)
        if p.function == "heat" and aux:
            # Tillsatsen under eller strax efter en värmepaus: pausen var för
            # lång för värmepumpen. Halvera pauserna (eller stäng av dem).
            recent = cur or (st["off_since"] and now - st["off_since"] < AUX_WINDOW)
            if recent and now - guard["last_strike"] > 2 * 3600:
                guard["max_run"] = guard["max_run"] // 2 if guard["max_run"] >= 4 else 0
                guard["since"] = guard["last_strike"] = now
                minutes = guard["max_run"] * 15
                events.append(
                    f"Tillsatsen gick in vid en värmepaus. Pauserna kortas till {minutes} minuter."
                    if minutes
                    else "Tillsatsen gick in vid en värmepaus. Värmepauserna vilar i två veckor."
                )
        heat_mask = heat_block_mask(day_prices, guard["max_run"]) if len(day_prices) else np.zeros(0, bool)
        want = False
        if level == Level.COST and not release and 0 <= qi < len(day_prices):
            if p.function == "dhw":
                want = bool(mask[qi])
                max_run = DHW_MAX_RUN
            else:
                want = (
                    t_in is not None
                    and not (aux and cur)
                    and bool(heat_mask[qi])
                    and heat_block_allowed(bool(cur), t_in, band.lo)
                )
                max_run = guard["max_run"]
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
    ctl.store.put("ext_guard", guard)
    return events


def curve_effect(store: Store, setup: Setup, now: int, days: int = 60) -> dict | None:
    """Hur mycket framledningens börvärde ändras per grad kurvjustering,
    skattat ur historiken (timmedel, med utetemperaturen hållen fast).
    ``None`` om kurvan inte har varierat tillräckligt för att avgöra."""
    hp = setup.heat_pump
    if not (hp.curve_entity and hp.forward_setpoint_entity and setup.outdoor_entity):
        return None
    keys = [hp.curve_entity, f"{hp.curve_entity}:target", hp.forward_setpoint_entity, setup.outdoor_entity]
    m = store.hourly_means(keys, now - days * 86400, now)
    curve = {**m[hp.curve_entity], **m[f"{hp.curve_entity}:target"]}
    fwd, out = m[hp.forward_setpoint_entity], m[setup.outdoor_entity]
    hours = [h for h in fwd if h in curve and h in out and fwd[h] > 20]  # bara när det värms
    if len(hours) < 200:
        return None
    c = np.array([curve[h] for h in hours])
    if c.std() < 0.5:
        return None
    X = np.column_stack([np.ones(len(hours)), [out[h] for h in hours], c])
    beta, *_ = np.linalg.lstsq(X, np.array([fwd[h] for h in hours]), rcond=None)
    return {
        "entity": hp.curve_entity,
        "coef": round(float(beta[2]), 3),
        "hours": len(hours),
        "ok": bool(beta[2] >= 0.15),
    }


def room_deficit(temp: dict, target: dict, floor: float, since: int = 0) -> float | None:
    """Hur mycket kallare än termostatens börvärde rummet varit i snitt
    (timmedel). Börvärdet räknas högst till rummets nedre gräns: när hemopt
    förvärmer är väntan på värmen inget underskott."""
    gaps = [min(target[h], floor) - temp[h] for h in temp if h in target and h >= since]
    return float(np.mean(np.maximum(gaps, 0))) if gaps else None


def curve_effect_for(store: Store, setup: Setup) -> dict | None:
    """Sparad kurveffekt, men bara om den gäller reglaget som används nu."""
    eff = store.get("curve_effect") or {}
    return eff if eff and eff.get("entity") == setup.heat_pump.curve_entity else None


def plan_fraction(temps: list[float], band: Band, ahead: int = 4) -> float | None:
    """Var i bandet planen vill ha huset om en timme (0 = nedre, 1 = övre)."""
    if not temps or band.hi - band.lo < 0.05:
        return None
    t = temps[min(ahead, len(temps) - 1)]
    return (t - band.lo) / (band.hi - band.lo)
