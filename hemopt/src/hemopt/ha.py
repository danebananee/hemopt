"""Minimal klient mot Home Assistant: läsa tillstånd, styra och hämta statistik."""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any

import httpx
import websockets

_LOGGER = logging.getLogger(__name__)


class HomeAssistant:
    def __init__(self, url: str, token: str) -> None:
        self.url = url.rstrip("/")
        self._token = token
        self._http = httpx.AsyncClient(
            base_url=self.url,
            headers={"Authorization": f"Bearer {token}"},
            timeout=20.0,
        )

    async def close(self) -> None:
        await self._http.aclose()

    async def ping(self) -> bool:
        try:
            r = await self._http.get("/api/config")
            return r.status_code == 200
        except httpx.HTTPError:
            return False

    async def config(self) -> dict[str, Any]:
        r = await self._http.get("/api/config")
        r.raise_for_status()
        return r.json()

    async def states(self) -> list[dict[str, Any]]:
        r = await self._http.get("/api/states")
        r.raise_for_status()
        return r.json()

    async def state(self, entity_id: str) -> dict[str, Any] | None:
        r = await self._http.get(f"/api/states/{entity_id}")
        return r.json() if r.status_code == 200 else None

    async def call(self, domain: str, service: str, data: dict[str, Any]) -> None:
        r = await self._http.post(f"/api/services/{domain}/{service}", json=data)
        r.raise_for_status()

    async def set_temperature(self, entity_id: str, value: float) -> None:
        domain = entity_id.split(".", 1)[0]
        if domain == "climate":
            await self.call("climate", "set_temperature", {"entity_id": entity_id, "temperature": value})
        elif domain in ("number", "input_number"):
            await self.call(domain, "set_value", {"entity_id": entity_id, "value": value})
        else:
            raise ValueError(f"kan inte styra {entity_id}")

    async def history(
        self, entity_ids: list[str], start: datetime, end: datetime
    ) -> list[list[dict[str, Any]]]:
        r = await self._http.get(
            f"/api/history/period/{start.isoformat()}",
            params={"filter_entity_id": ",".join(entity_ids), "end_time": end.isoformat()},
            timeout=120,
        )
        r.raise_for_status()
        return r.json()

    async def set_flag(self, entity_id: str, on: bool) -> None:
        """Slå på/av en EXT-ingång: H66 visar dem som climate med 0/1."""
        domain = entity_id.split(".", 1)[0]
        if domain in ("switch", "input_boolean"):
            await self.call(domain, "turn_on" if on else "turn_off", {"entity_id": entity_id})
        else:
            await self.set_temperature(entity_id, 1.0 if on else 0.0)

    async def hourly_forecast(self, weather_entity: str) -> list[dict[str, Any]]:
        try:
            r = await self._http.post(
                "/api/services/weather/get_forecasts?return_response",
                json={"entity_id": weather_entity, "type": "hourly"},
            )
            if r.status_code != 200:
                return []
            body = r.json().get("service_response", {})
            return body.get(weather_entity, {}).get("forecast", [])
        except (httpx.HTTPError, ValueError):
            return []

    async def statistics(
        self, statistic_ids: list[str], start: datetime, types: list[str]
    ) -> dict[str, list[dict[str, Any]]]:
        """Timstatistik via websocket (recorder/statistics_during_period)."""
        if not statistic_ids:
            return {}
        ws_url = self.url.replace("http", "ws", 1) + "/api/websocket"
        if self.url.endswith("/core"):  # inne i ett tillägg
            ws_url = self.url.replace("http", "ws", 1) + "/websocket"
        async with websockets.connect(ws_url, max_size=2**27) as ws:
            await ws.recv()
            await ws.send(json.dumps({"type": "auth", "access_token": self._token}))
            if json.loads(await ws.recv()).get("type") != "auth_ok":
                raise RuntimeError("Home Assistant godkände inte token")
            await ws.send(
                json.dumps(
                    {
                        "id": 1,
                        "type": "recorder/statistics_during_period",
                        "start_time": start.isoformat(),
                        "statistic_ids": statistic_ids,
                        "period": "hour",
                        "types": types,
                    }
                )
            )
            res = json.loads(await ws.recv())
        if not res.get("success"):
            raise RuntimeError(str(res.get("error")))
        return res["result"]


def as_float(state: dict[str, Any] | None) -> float | None:
    if not state:
        return None
    try:
        return float(state["state"])
    except (KeyError, TypeError, ValueError):
        return None


def power_kw(state: dict[str, Any] | None) -> float | None:
    """Effekt i kW oavsett om givaren rapporterar W eller kW."""
    value = as_float(state)
    if value is None:
        return None
    unit = (state or {}).get("attributes", {}).get("unit_of_measurement", "W")
    return value if unit == "kW" else value / 1000.0
