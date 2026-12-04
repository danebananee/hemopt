"""Spotpriser (elprisetjustnu.se) och vad en kWh faktiskt kostar.

Priserna sparas per kvart i databasen. Före oktober 2025 publicerades bara
timpriser; de delas då upp i fyra lika kvartar.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta

import httpx

from .config import Price
from .store import Store

_LOGGER = logging.getLogger(__name__)
URL = "https://www.elprisetjustnu.se/api/v1/prices/{d:%Y}/{d:%m-%d}_{area}.json"
Q = 900  # sekunder per kvart


async def fetch_day(client: httpx.AsyncClient, store: Store, area: str, day: date) -> bool:
    start = int(datetime(day.year, day.month, day.day).astimezone().timestamp())
    have = store.prices(start, start + 86400)
    if len(have) >= 92:
        return True
    try:
        r = await client.get(URL.format(d=day, area=area))
    except httpx.HTTPError as exc:
        _LOGGER.warning("spotpris %s: %s", day, exc)
        return False
    if r.status_code != 200:
        return False
    rows = []
    for p in r.json():
        t0 = int(datetime.fromisoformat(p["time_start"]).timestamp())
        t1 = int(datetime.fromisoformat(p["time_end"]).timestamp())
        for t in range(t0, t1, Q):
            rows.append((t, float(p["SEK_per_kWh"])))
    store.add_prices(rows)
    return bool(rows)


async def refresh(store: Store, area: str, days_back: int = 2) -> None:
    today = date.today()
    async with httpx.AsyncClient(timeout=20) as client:
        for offset in range(-days_back, 2):
            await fetch_day(client, store, area, today + timedelta(days=offset))


def unit_price(spot: float, price: Price) -> float:
    """Kr per kWh inklusive moms, påslag, skatt och överföring."""
    return spot * (1 + price.vat) + price.adders_ore / 100


def quarter_series(store: Store, start: int, steps: int) -> tuple[list[float], int]:
    """Spotpris per kvart från ``start``. Saknade kvartar fylls med samma tid
    dygnet innan. Returnerar priser och index där prognosen börjar."""
    known = store.prices(start - 86400, start + steps * Q)
    out, forecast_from = [], steps
    for i in range(steps):
        t = start + i * Q
        v = known.get(t)
        if v is None:
            if forecast_from == steps:
                forecast_from = i
            v = known.get(t - 86400, out[-1] if out else 1.0)
            known[t] = v
        out.append(v)
    return out, forecast_from


def contract_prices(spot: list[float], times: list[int], contract: str) -> list[float]:
    """Det spotpris kunden faktiskt betalar per kvart med ett visst avtal."""
    if contract == "quarterly":
        return list(spot)
    if contract == "hourly":
        key = [t // 3600 for t in times]
    else:  # daily: dygnsmedel i lokal tid
        key = [datetime.fromtimestamp(t).date().toordinal() for t in times]
    sums: dict[int, list[float]] = {}
    for k, v in zip(key, spot, strict=True):
        sums.setdefault(k, []).append(v)
    means = {k: sum(v) / len(v) for k, v in sums.items()}
    return [means[k] for k in key]
