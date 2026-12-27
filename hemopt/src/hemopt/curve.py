"""Optimering av värmepumpens värmekurva.

Varje grad lägre framledning ger ungefär 2,5 % mindre el till samma värme.
Kurvan ska därför ligga så lågt som möjligt utan att något rum blir kallt.

**Hur lågt?** Ett golvvärmerum får värme i proportion till skillnaden mellan
framledning och rumstemperatur, gånger andelen av tiden termostaten är öppen.
Är termostaten öppen 40 % av tiden räcker halva temperaturskillnaden om den i
stället är öppen 80 %. Rummet som behöver mest avgör.

**Rum som inte svarar.** Ett rum som kallar på värme hela tiden medan de andra
klarar sig har för lite flöde. En högre kurva hjälper inte det rummet men gör
all värme dyrare. Kurvan höjs därför bara när en stor del av huset är kallt.
Så länge ett sådant rum är för kallt sänks kurvan inte heller under sitt
utgångsläge.

**Säkerhet.** Kurvan rörs aldrig när värmepumpens värden inte går att lita på,
aldrig utanför ramen kring utgångsläget, och varje ändring kontrolleras mot
vad värmepumpen sedan svarar.
"""

from __future__ import annotations

import logging
import time
from dataclasses import asdict, dataclass
from typing import Any

import numpy as np

from .config import Level, Setup
from .control import Controller, curve_effect_for
from .health import dead_hours

_LOGGER = logging.getLogger(__name__)

SAVE_PER_DEGREE = 0.025  # andel el per grad lägre framledning
DEFAULT_COEF = 0.45  # grader framledning per steg på kurvan, om den inte är uppmätt
MAX_DUTY = 0.8  # så stor del av tiden får det mest krävande rummet värma
STARVED_DUTY = 0.9
WIDESPREAD = 0.4  # andel av huset som ska vara kall innan kurvan höjs
STEP_UP = 1.0
WINDOW_H = 72
MIN_HOURS = 24
HOLD = 24 * 3600  # paus när värmepumpen inte tar emot en ändring


@dataclass
class RoomNeed:
    key: str
    name: str
    duty: float
    temp: float
    floor: float  # lägsta godkända temperatur, eller börvärdet om det är lägre
    weight: float
    margin: float | None  # grader framledningen kan sänkas för det här rummet

    @property
    def cold(self) -> bool:
        return self.temp < self.floor - 0.3

    @property
    def starved(self) -> bool:
        return self.duty >= STARVED_DUTY and self.cold


@dataclass
class Advice:
    ok: bool
    text: str
    offset: float = 0.0
    target: float = 0.0  # justering kurvan är på väg mot
    supply: float | None = None  # framledningens börvärde nu
    supply_target: float | None = None
    limiting: str | None = None
    starved: list[str] | None = None
    widespread: bool = False
    rooms: list[dict[str, Any]] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def coef(store, setup: Setup) -> float:
    eff = curve_effect_for(store, setup)
    return float(np.clip(eff["coef"], 0.2, 1.0)) if eff and eff.get("ok") else DEFAULT_COEF


def room_needs(store, setup: Setup, now: int) -> tuple[list[RoomNeed], float | None]:
    """Rummens behov och framledningens medelbörvärde de senaste dygnen."""
    since = now - WINDOW_H * 3600
    dead = dead_hours(store, setup, since, now)
    fwd_ent = setup.heat_pump.forward_setpoint_entity
    supply = None
    if fwd_ent:
        vals = [v for h, v in store.hourly_means([fwd_ent], since, now)[fwd_ent].items() if h not in dead]
        vals = [v for v in vals if v > 15]
        supply = float(np.mean(vals)) if len(vals) >= MIN_HOURS else None
    out = []
    for r in setup.active_rooms:
        if not r.curve:
            continue
        temp_e = r.temperature_entity or f"{r.climate_entity}:current"
        heat_e, tgt_e = f"{r.climate_entity}:heating", f"{r.climate_entity}:target"
        m = store.hourly_means([temp_e, heat_e, tgt_e], since, now)
        hours = [h for h in m[heat_e] if h in m[temp_e] and h in m[tgt_e]]
        if len(hours) < MIN_HOURS:
            continue
        duty = float(np.mean([m[heat_e][h] for h in hours]))
        temp = float(np.mean([m[temp_e][h] for h in hours]))
        floor = float(np.mean([min(m[tgt_e][h], r.band[0]) for h in hours]))
        margin = None
        if supply is not None and 0.03 < duty < STARVED_DUTY:
            margin = (supply - temp) * (1 - duty / MAX_DUTY)
        out.append(RoomNeed(r.key, r.name, duty, temp, floor, r.weight, margin))
    return out, supply


def advise(store, setup: Setup, offset: float, now: int) -> Advice:
    """Vart kurvan bör: justeringen räknat från utgångsläget."""
    needs, supply = room_needs(store, setup, now)
    limit = setup.heat_pump.curve_max_total
    if supply is None or not needs:
        return Advice(False, "Väntar på mätvärden från värmepumpen och rummen.", offset, offset)
    k = coef(store, setup)
    starved = [n for n in needs if n.starved]
    share = sum(n.weight for n in needs if n.starved) / sum(n.weight for n in needs)
    controlled = [n for n in needs if n.margin is not None]
    limiting = min(controlled, key=lambda n: n.margin) if controlled else None
    if share >= WIDESPREAD:
        target = offset + STEP_UP
        text = "En stor del av huset är för kallt. Kurvan höjs."
    else:
        # Utan rum som reglerar finns inget mått på marginalen: ta små steg.
        drop = limiting.margin if limiting else (0.0 if any(n.cold for n in needs) else 1.0)
        target = offset - drop / k
        if limiting and limiting.margin < 0:
            text = f"{limiting.name} behöver värme nästan hela tiden. Kurvan höjs."
        elif limiting:
            text = f"{limiting.name} behöver mest värme och avgör hur lågt kurvan kan ligga."
        else:
            text = "Inget rum behöver värme just nu. Kurvan sänks försiktigt."
        if starved and target < 0:
            target = 0.0
            text = (
                f"{', '.join(n.name for n in starved)} får för lite värme trots öppen termostat. "
                "Kurvan sänks inte under utgångsläget förrän det är löst eller rummet räknas bort."
            )
    target = float(np.clip(target, -limit, limit))
    return Advice(
        True,
        text,
        offset=round(offset, 1),
        target=round(target, 1),
        supply=round(supply, 1),
        supply_target=round(supply + (target - offset) * k, 1),
        limiting=limiting.name if limiting else None,
        starved=[n.name for n in starved],
        widespread=share >= WIDESPREAD,
        rooms=[{**asdict(n), "starved": n.starved, "cold": n.cold} for n in needs],
    )


def day_offset(store, day_start: int, day_end: int) -> float:
    """Kurvans medelavvikelse från utgångsläget under ett dygn. Saknas värden
    (värmepumpen svarade inte) gäller det senast kända läget."""
    c = store.get("curve", {}) or {}
    ent, ref = c.get("entity"), c.get("reference")
    if not ent or ref is None:
        return 0.0
    for ts, v in c.get("refs", []):
        if ts <= day_start:
            ref = v
    ids = (ent, f"{ent}:target")
    rows = store.query(
        "SELECT AVG(value) AS v FROM samples WHERE entity_id IN (?, ?) AND ts >= ? AND ts < ? AND value > 1",
        (*ids, day_start, day_end),
    )
    val = rows[0]["v"] if rows else None
    if val is None:
        rows = store.query(
            "SELECT value AS v FROM samples WHERE entity_id IN (?, ?) AND ts < ? AND value > 1"
            " ORDER BY ts DESC LIMIT 1",
            (*ids, day_start),
        )
        val = rows[0]["v"] if rows else None
    return 0.0 if val is None else float(val - ref)


class CurveController:
    def __init__(self, ctl: Controller) -> None:
        self.ctl = ctl
        self.store = ctl.store
        self.advice: Advice | None = None
        self.status = "Läser in värmepumpens värden."
        self.current: float | None = None

    def state(self, entity: str) -> dict[str, Any]:
        c = self.store.get("curve", {}) or {}
        return c if c.get("entity") == entity else {"entity": entity}

    async def read(self, entity: str) -> float | None:
        """Kurvans värde, men bara om det ligger inom reglagets egna gränser."""
        s = await self.ctl.ha.state(entity)
        a = (s or {}).get("attributes", {})
        raw = a.get("temperature") if entity.startswith("climate.") else (s or {}).get("state")
        try:
            v = float(raw)
        except (TypeError, ValueError):
            return None
        lo = float(a.get("min_temp", a.get("min", 5.0)))
        hi = float(a.get("max_temp", a.get("max", 90.0)))
        return v if v > 0 and lo <= v <= hi else None

    def _own(self, entity: str, value: float) -> bool:
        """Har hemopt själv skrivit det här värdet?"""
        rows = self.store.query("SELECT DISTINCT new FROM writes WHERE entity = ?", (entity,))
        return any(abs(r["new"] - value) < 0.06 for r in rows)

    async def _set(self, c: dict, cur: float, value: float, why: str) -> None:
        value = round(value, 1)
        if await self.ctl._write(c["entity"], cur, value, f"värmekurva: {why}"):
            c["pending"] = {"value": value, "ts": int(time.time())}

    async def step(self, setup: Setup, level: Level, alive: bool | None) -> str | None:
        """Körs varje timme. Returnerar en händelse om något hände."""
        hp = setup.heat_pump
        ent = hp.curve_entity
        if not ent:
            self.status = "Värmekurvan styrs inte."
            return None
        now = int(time.time())
        c = self.state(ent)
        self.advice = None
        cur = self.current = await self.read(ent) if alive else None
        if cur is None:
            self.status = "Värmepumpen svarar inte. Kurvan rörs inte."
            return None
        try:
            return await self._step(setup, level, c, cur, now)
        finally:
            self.store.put("curve", c)

    async def _step(self, setup: Setup, level: Level, c: dict, cur: float, now: int) -> str | None:
        hp = setup.heat_pump
        limit = hp.curve_max_total
        msg = None
        pend = c.get("pending")
        if pend and abs(cur - pend["value"]) < 0.06:
            c.pop("pending")
        elif pend:
            if now - pend["ts"] < 1800:
                self.status = "Väntar på att värmepumpen ska ta emot ändringen."
                return None
            c.pop("pending")
            c["hold_until"] = now + HOLD
            msg = "Värmepumpen tog inte emot kurvändringen. Nytt försök om ett dygn."
        ref = c.setdefault("reference", cur)
        c.setdefault("refs", [[0, ref]])
        offset = cur - ref
        known = abs(offset) < 0.06 or self._own(c["entity"], cur)
        if not known:
            # Ändrat i värmepumpen eller i Home Assistant: det nya värdet gäller.
            c["reference"], c["offset"] = cur, 0.0
            c["refs"].append([now, cur])
            self.status = "Du ändrade kurvan själv. Det är det nya utgångsläget."
            return f"Kurvan är ändrad för hand till {cur:.1f}. Det blir nytt utgångsläge."
        c["offset"] = round(offset, 2)
        if now < c.get("hold_until", 0):
            self.status = "Pausad ett dygn: värmepumpen tog inte emot senaste ändringen."
            return msg
        if abs(offset) > limit + 0.05:
            await self._set(c, cur, ref, "tillbaka till utgångsläget")
            self.status = "Kurvan låg utanför ramen och återställs."
            return f"Kurvan stod på {cur:.1f}, utanför ramen. Återställde den till {ref:.1f}."
        if level == Level.OFF:
            self.status = "Nivå 1: kurvan står på sitt utgångsläge."
            if abs(offset) >= 0.06:
                await self._set(c, cur, ref, "nivå 1, återställd")
            return msg
        eff = curve_effect_for(self.store, setup)
        if eff and not eff.get("ok"):
            self.status = "Reglaget påverkar inte framledningen i din värmepump."
            if abs(offset) >= 0.06:
                await self._set(c, cur, ref, "reglaget saknar effekt")
            return msg
        adv = self.advice = advise(self.store, setup, offset, now)
        self.status = adv.text
        if not adv.ok:
            return msg
        today = time.strftime("%Y-%m-%d")
        due = c.get("last_day") != today and time.localtime().tm_hour >= 11
        urgent = adv.widespread and now - c.get("last_ts", 0) > 4 * 3600
        if not (due or urgent):
            return msg
        if due:
            c["last_day"] = today
        move = float(np.clip(adv.target - offset, -hp.curve_max_step, STEP_UP))
        if abs(move) < 0.1:
            return msg
        new = float(np.clip(cur + move, ref - limit, ref + limit))
        await self._set(c, cur, new, adv.text)
        c["last_ts"] = now
        return f"{'Höjde' if new > cur else 'Sänkte'} värmekurvan till {new:.1f}. {adv.text}"

    def view(self, setup: Setup) -> dict[str, Any]:
        ent = setup.heat_pump.curve_entity
        c = self.state(ent) if ent else {}
        return {
            "enabled": bool(ent),
            "status": self.status,
            "reference": c.get("reference"),
            "current": self.current,
            "limit": setup.heat_pump.curve_max_total,
            "coef": coef(self.store, setup),
            "save_per_degree": SAVE_PER_DEGREE,
            "advice": self.advice.to_dict() if self.advice else None,
        }
