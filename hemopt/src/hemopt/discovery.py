"""Hittar lämpliga entiteter i Home Assistant så att användaren bara behöver
bekräfta. Inga entitets-id behöver skrivas för hand."""

from __future__ import annotations

import re
from typing import Any

from .config import ExtPort, HeatPump, Room, Setup


def _name(s: dict[str, Any]) -> str:
    return (s.get("attributes", {}).get("friendly_name") or s["entity_id"]).strip()


def _num(s: dict[str, Any]) -> bool:
    try:
        float(s["state"])
        return True
    except (TypeError, ValueError):
        return False


def _slug(text: str) -> str:
    text = text.lower()
    for a, b in (("å", "a"), ("ä", "a"), ("ö", "o"), ("é", "e")):
        text = text.replace(a, b)
    return re.sub(r"[^a-z0-9]+", "_", text).strip("_") or "rum"


def discover(states: list[dict[str, Any]]) -> dict[str, Any]:
    power, outdoor, weather, thermostats, energy, curve, ext = [], [], [], [], [], [], []
    temps = {}
    dhw_setpoint = dhw_top = forward_sp = aux = None
    for s in states:
        eid, attrs = s["entity_id"], s.get("attributes", {})
        dom = eid.split(".", 1)[0]
        name = _name(s)
        low = f"{eid} {name}".lower()
        aux_re = r"add.?heat.?status|aux.?heat.?status|tillsats.*(status|effekt)"
        if aux is None and dom == "sensor" and re.search(aux_re, low) and _num(s):
            aux = eid
        dc, unit = attrs.get("device_class"), attrs.get("unit_of_measurement")
        if dom == "sensor" and dc == "power" and unit in ("W", "kW") and _num(s):
            if not re.search(r"phase|fas|l1|l2|l3", low):
                score = 2 if re.search(r"p1|homewizard|total|huvud|main|elmätare|meter", low) else 0
                power.append({"entity_id": eid, "name": name, "score": score})
        elif dom == "sensor" and dc == "temperature" and _num(s):
            temps[eid] = name
            pattern = r"(warm|hot).?water.?setpoint|varmvatten.*(börvärde|setpoint)"
            if dhw_setpoint is None and re.search(pattern, low):
                dhw_setpoint = eid
            if dhw_top is None and re.search(r"(warm|hot).?water.*top|varmvatten.*topp", low):
                dhw_top = eid
            fwd = r"heating.?setpoint(?!.?2)|framledning.*(börvärde|setpoint)"
            if forward_sp is None and re.search(fwd, low) and not eid.endswith("_2"):
                forward_sp = eid
            if re.search(r"outdoor|ute|outside|utomhus", low):
                outdoor.append({"entity_id": eid, "name": name})
        elif dom == "weather":
            weather.append({"entity_id": eid, "name": name})
        elif dom == "sensor" and dc == "energy" and attrs.get("state_class") in ("total", "total_increasing"):
            energy.append({"entity_id": eid, "name": name})
        elif dom in ("climate", "switch") and re.search(r"ext.?control.?port|ext.?port|extern.?ingång", low):
            ext.append({"entity_id": eid, "name": name})
        elif dom == "climate":
            modes = attrs.get("hvac_modes") or []
            if "heat" in modes and attrs.get("current_temperature") is not None:
                thermostats.append(
                    {
                        "entity_id": eid,
                        "name": name,
                        "current": attrs.get("current_temperature"),
                        "target": attrs.get("temperature"),
                    }
                )
            elif re.search(r"room.?temp.?setpoint|kurv|curve|parallel", low):
                curve.append({"entity_id": eid, "name": name, "value": attrs.get("temperature")})
        elif dom in ("number", "input_number") and re.search(r"kurv|curve|parallel|offset", low):
            curve.append({"entity_id": eid, "name": name, "value": s.get("state")})

    power.sort(key=lambda x: -x["score"])
    # Kurvans lutning/slutpunkt styr framledningen direkt; rumsbörvärdet gör
    # det bara med rumsgivarpåverkan. Krets 2 (_2) väljs aldrig först.
    for c in curve:
        low = f"{c['entity_id']} {c['name']}".lower()
        c["score"] = (
            -1
            if c["entity_id"].endswith("_2")
            else 3
            if re.search(r"curver|heat_set_2|kurvlutning|slope", low)
            else 2
            if re.search(r"parallel|offset", low)
            else 0
            if re.search(r"room.?temp.?setpoint", low)
            else 1
        )
    curve.sort(key=lambda x: -x["score"])

    def pick(pattern: str) -> list[str]:
        return [e["entity_id"] for e in energy if re.search(pattern, e["entity_id"] + e["name"], re.I)]

    hp = HeatPump(
        heating_kwh_entities=pick(r"compr.*(heat|värme)|aux.*cons.*heat|heat.*consum"),
        hot_water_kwh_entities=pick(r"compr.*(hot|warm|wat)|aux.*cons.*(hot|wat)"),
        heat_out_kwh_entities=pick(r"supp.*energy.*heat(?!.*water)|delivered.*heat"),
        hot_water_out_kwh_entities=pick(r"supp.*energy.*(hot|wat)"),
        curve_entity=curve[0]["entity_id"] if curve and curve[0]["score"] >= 0 else None,
        forward_setpoint_entity=forward_sp,
        hot_water_temp_entity=dhw_top or dhw_setpoint,
        aux_entity=aux,
        ext_ports=[ExtPort(entity=e["entity_id"], name=e["name"]) for e in ext],
    )
    rooms = []
    for t in thermostats:
        rooms.append(
            Room(
                key=_slug(t["name"]),
                name=t["name"],
                climate_entity=t["entity_id"],
                target=float(t["target"] or 21.0),
            )
        )
    suggestion = Setup(
        total_power_entity=power[0]["entity_id"] if power else None,
        outdoor_entity=outdoor[0]["entity_id"] if outdoor else None,
        weather_entity=weather[0]["entity_id"] if weather else None,
        heat_pump=hp,
        rooms=rooms,
    )
    return {
        "suggestion": suggestion.model_dump(),
        "power": power,
        "outdoor": outdoor,
        "weather": weather,
        "thermostats": thermostats,
        "energy": energy,
        "curve": curve,
        "ext": ext,
        "temperatures": [{"entity_id": k, "name": v} for k, v in temps.items()],
    }
