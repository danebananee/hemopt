"""Hur rummen faktiskt svarar på sina börvärden.

En termostat kan bara ändra rummets temperatur om den ibland värmer och
ibland inte. Senaste veckans data visar vilket läge varje rum är i:

* **styrd** – termostaten slår av och på, rummet följer börvärdet.
* **full** – termostaten värmer (nästan) hela tiden men rummet når inte
  börvärdet. Slingan får för lite värme; ett högre börvärde gör ingen
  skillnad, ett lägre märks först när det hamnar under rummets temperatur.
* **av** – termostaten värmer (nästan) aldrig, rummet hålls varmt av
  grannrummen. Ett lägre börvärde gör ingen skillnad, ett högre märks först
  när termostaten börjar värma.

Husets temperatur vid en uppsättning börvärden blir det viktade medlet av vad
varje rum då håller. Det gör att besparingen bara räknas för rum där ett
ändrat börvärde verkligen ändrar något.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import numpy as np

from .config import Room, Setup
from .store import Store

DAYS = 7
STEP = 300  # sekunder mellan punkter när historik från Home Assistant fylls i


@dataclass
class RoomStat:
    duty: float | None = None  # andel av tiden termostaten värmer
    temp: float | None = None  # medeltemperatur
    target: float | None = None  # medelbörvärde
    hours: int = 0

    @property
    def mode(self) -> str:
        if self.duty is None or self.temp is None or self.target is None or self.hours < 48:
            return "okänd"
        gap = self.temp - self.target
        if self.duty >= 0.95 or (self.duty >= 0.6 and gap < -0.3):
            return "full"
        if self.duty <= 0.03 or (self.duty <= 0.15 and gap > 0.3):
            return "av"
        return "styrd"

    @property
    def bias(self) -> float:
        """Hur mycket över börvärdet ett styrt rum brukar ligga."""
        if self.mode != "styrd" or self.temp is None or self.target is None:
            return 0.0
        return float(np.clip(self.temp - self.target, -0.3, 0.5))

    def to_dict(self) -> dict[str, Any]:
        return {
            "duty": self.duty,
            "temp": self.temp,
            "target": self.target,
            "hours": self.hours,
            "mode": self.mode,
        }


def room_temp(stat: RoomStat | None, setpoint: float) -> float:
    """Temperaturen rummet håller vid ett visst börvärde. Vid rummets
    nuvarande börvärde blir det alltid den uppmätta temperaturen."""
    if stat is None or stat.mode == "okänd" or stat.temp is None or stat.target is None:
        return setpoint
    gap = stat.temp - stat.target
    if stat.mode == "full":
        return min(stat.temp, setpoint + max(0.0, gap))
    if stat.mode == "av":
        return max(stat.temp, setpoint + min(0.0, gap))
    return setpoint + stat.bias


def house_temp(rooms: list[Room], stats: dict[str, RoomStat], setpoints: dict[str, float]) -> float:
    w = np.array([r.weight for r in rooms], dtype=float)
    t = np.array([room_temp(stats.get(r.key), setpoints[r.key]) for r in rooms])
    return float((w * t).sum() / w.sum())


def room_stats(store: Store, setup: Setup, now: int, days: int = DAYS) -> dict[str, RoomStat]:
    since = now - days * 86400
    out: dict[str, RoomStat] = {}
    for r in setup.active_rooms:
        heat_e, cur_e, tgt_e = (f"{r.climate_entity}:{k}" for k in ("heating", "current", "target"))
        temp_e = r.temperature_entity or cur_e
        means = store.hourly_means([heat_e, temp_e, tgt_e], since, now)
        heat = list(means[heat_e].values())
        temp = list(means[temp_e].values())
        tgt = list(means[tgt_e].values())
        out[r.key] = RoomStat(
            duty=float(np.mean(heat)) if heat else None,
            temp=float(np.mean(temp)) if temp else None,
            target=float(np.mean(tgt)) if tgt else None,
            hours=len(heat),
        )
    return out


def history_to_samples(history: list[list[dict[str, Any]]], until: int) -> list[tuple[str, int, float]]:
    """Gör om Home Assistants historik för termostater till samma punkter som
    hemopt själv loggar (``:heating``, ``:current``, ``:target``), var femte
    minut fram till ``until``."""
    rows: list[tuple[str, int, float]] = []
    for series in history:
        if not series:
            continue
        eid = series[0]["entity_id"]
        points = []
        for s in series:
            a = s.get("attributes") or {}
            ts = s.get("last_updated") or s.get("last_changed")
            if not ts:
                continue
            t = int(datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp())
            points.append((t, a.get("hvac_action"), a.get("current_temperature"), a.get("temperature")))
        points.sort()
        for i, (t, act, cur, tgt) in enumerate(points):
            end = points[i + 1][0] if i + 1 < len(points) else until
            for ts in range(-(-t // STEP) * STEP, min(end, until), STEP):
                if act is not None:
                    rows.append((f"{eid}:heating", ts, 1.0 if act == "heating" else 0.0))
                if cur is not None:
                    rows.append((f"{eid}:current", ts, float(cur)))
                if tgt is not None:
                    rows.append((f"{eid}:target", ts, float(tgt)))
    return rows
