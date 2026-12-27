"""Går det att lita på värmepumpens värden?

Husdatas H66 kan tappa kontakten med värmepumpen utan att säga till: alla
värden blir då exakt 0, även varmvattnets temperatur, och elräknarna faller
till noll. Sådana värden får varken styra något eller hamna i bokföringen.

En tank med vatten är aldrig 0 °C, så varmvattnets givare och framledningens
börvärde används som livstecken.
"""

from __future__ import annotations

from typing import Any

from .config import Setup
from .store import Store

ALIVE_ABOVE = 1.0  # °C


def probes(setup: Setup) -> list[str]:
    hp = setup.heat_pump
    return [e for e in (hp.hot_water_temp_entity, hp.forward_setpoint_entity) if e]


def _source(entity: str) -> str:
    """Första ledet i entitetens namn, t.ex. ``h66`` i sensor.h66_hpoutdoor."""
    return entity.split(".", 1)[-1].split("_", 1)[0]


def from_gateway(setup: Setup, entity: str | None) -> bool:
    """Kommer entiteten från samma enhet som värmepumpens livstecken?"""
    return bool(entity) and _source(entity) in {_source(p) for p in probes(setup)}


def _number(state: dict[str, Any] | None) -> float | None:
    try:
        return float((state or {})["state"])
    except (KeyError, TypeError, ValueError):
        return None


def alive(setup: Setup, states: dict[str, dict[str, Any]]) -> bool | None:
    """Svarar värmepumpen? ``None`` när det inte finns något att döma efter."""
    ents = probes(setup)
    if not ents:
        return None
    return any((v := _number(states.get(e))) is not None and v > ALIVE_ABOVE for e in ents)


def dead_hours(store: Store, setup: Setup, since: int, until: int) -> set[int]:
    """Timmar (unix) då värmepumpens värden var nollor, helt eller delvis.
    En timme där kontakten bröts halvvägs ger också fel medelvärden."""
    ents = probes(setup)
    lows: dict[int, list[float]] = {}
    for e in ents:
        for r in store.query(
            "SELECT (ts/3600)*3600 AS h, MIN(value) AS v FROM samples WHERE entity_id = ?"
            " AND ts >= ? AND ts < ? GROUP BY h",
            (e, since - since % 3600, until),
        ):
            lows.setdefault(r["h"], []).append(r["v"])
    return {h for h, vals in lows.items() if all(v <= ALIVE_ABOVE for v in vals)}


def outdoor_series(
    setup: Setup, primary: dict[int, float], weather: dict[int, float], dead: set[int]
) -> dict:
    """Utetemperatur per tidssteg: husets givare när den går att lita på,
    annars väderprognosens värde för samma stund."""
    bad = dead if from_gateway(setup, setup.outdoor_entity) else set()
    good = {t: v for t, v in primary.items() if t // 3600 * 3600 not in bad}
    return {**weather, **good}


def plausible_hour(kwh: float | None, limit: float) -> float | None:
    """Räknare som nollställs eller rapporterar klumpvis ger orimliga timvärden."""
    return None if kwh is None or kwh < 0 or kwh > limit else kwh
