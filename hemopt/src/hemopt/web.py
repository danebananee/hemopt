"""Webbpanel och API. Körs bakom Home Assistants ingress, så alla länkar är
relativa."""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import __version__
from .config import FLEX_NAMES, LEVEL_NAMES, Level, Runtime, Setup
from .control import curve_effect_for
from .engine import Engine
from .model import MODEL_VERSION

_LOGGER = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"


# Anropens innehåll. De måste ligga på modulnivå: med uppskjutna annoteringar
# hittar FastAPI inte klasser som definieras inne i en funktion, och läser då
# parametern som en frågesträng i stället för som JSON (fel 422).
class LevelIn(BaseModel):
    level: int


class RoomIn(BaseModel):
    target: float | None = None
    flex: int | None = None
    enabled: bool | None = None
    curve: bool | None = None


def price_word(now: float, upcoming: list[float]) -> str:
    if not upcoming:
        return "normal"
    s = sorted(upcoming)
    if now <= s[len(s) // 4]:
        return "billig"
    if now >= s[(len(s) * 3) // 4]:
        return "dyr"
    return "normal"


def create_app(runtime: Runtime | None = None) -> FastAPI:
    rt = runtime or Runtime.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine = Engine(rt)
        app.state.engine = engine
        hp = engine.setup.heat_pump
        if (engine.setup.done or engine.store.get("migrated_from_0x")) and (
            not hp.heating_kwh_entities or not engine.store.get("v12_discovered")
        ):
            try:
                engine.ensure_hp_from_discovery(await engine.discover())
                engine.store.put("v12_discovered", True)
            except Exception:  # noqa: BLE001
                _LOGGER.exception("kunde inte söka värmepumpens mätare")
        if engine.store.get("model_version") != MODEL_VERSION:
            # Ny beräkningsmodell: träna om och bokför om all historik.
            engine.store.clear_books()
            engine.model.fitted_at = 0
            engine.store.put("ledger_rebuild", True)
            engine.store.put("ledger_day", None)
            engine.store.put("model_version", MODEL_VERSION)
        await engine.start()
        yield
        await engine.stop()

    app = FastAPI(title="hemopt", version=__version__, lifespan=lifespan)

    def eng() -> Engine:
        return app.state.engine

    @app.get("/")
    async def index() -> HTMLResponse:
        # Versionsstämpel på filerna så att webbläsaren aldrig visar en gammal panel.
        stamp = int(max((STATIC / f).stat().st_mtime for f in ("app.js", "app.css")))
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        html = html.replace("static/app.js", f"static/app.js?v={stamp}")
        html = html.replace("static/app.css", f"static/app.css?v={stamp}")
        return HTMLResponse(html, headers={"Cache-Control": "no-cache"})

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        return {"ok": True, "version": __version__}

    @app.get("/api/overview")
    async def overview() -> dict[str, Any]:
        e = eng()
        s = e.setup
        plan = e.plan
        now_price = None
        word = "normal"
        upcoming: list[float] = []
        if plan:
            upcoming = plan["price"][:96]
            now_price = upcoming[0] if upcoming else None
            word = price_word(now_price or 0, upcoming)
        return {
            "version": __version__,
            "ready": not s.missing(),
            "setup_done": s.done,
            "missing": s.missing(),
            "level": int(e.level),
            "levels": {int(k): v for k, v in LEVEL_NAMES.items()},
            "contract": s.price.contract,
            "ha_online": e.status.get("ha_online", False),
            "errors": e.status.get("errors", []),
            "now": {
                "indoor": e.current_indoor(),
                "outdoor": e.outdoor_now(),
                "price": now_price,
                "price_word": word,
            },
            "warnings": e.warnings(),
            "hp_alive": e.hp_alive,
            "summary": e.summary(),
            "savings": e.savings(),
            "curve": e.curve.view(s),
            "tips": e.tips(),
            "events": e.events[:8],
            "plan": plan_view(plan),
            "model": {
                "trained": not e.model.default,
                "days": e.model.days,
                "tau_h": round(e.model.tau_h),
                "per_degree": round(e.model.per_degree * 100),
                "cop": e.model.cop_heat and round(e.model.cop_heat, 2),
                # False när kurvjusteringen bevisligen inte påverkar framledningen
                "curve_ok": (curve_effect_for(e.store, s) or {}).get("ok"),
                "r2": round(e.model.r2, 2),
                "k_rel": round(e.model.k_rel, 2),
                "dhw_kwh_day": round(e.model.dhw_kwh_day, 1),
            },
        }

    @app.get("/api/history")
    async def history(hours: int = 168) -> dict[str, Any]:
        return await asyncio.to_thread(eng().history, max(24, min(24 * 90, hours)))

    @app.post("/api/level")
    async def set_level(body: LevelIn) -> dict[str, Any]:
        e = eng()
        if body.level not in (1, 2, 3):
            raise HTTPException(400, "nivå 1–3")
        if body.level > 1 and e.setup.missing():
            raise HTTPException(409, "Gör klart inställningarna först.")
        await e.set_level(Level(body.level))
        return {"level": int(e.level)}

    @app.get("/api/rooms")
    async def rooms() -> dict[str, Any]:
        e = eng()
        out = []
        for r in e.setup.rooms:
            ent = r.temperature_entity or f"{r.climate_entity}:current"
            cur = e.store.latest(ent)
            sp = e.store.latest(f"{r.climate_entity}:target")
            heat = e.store.latest(f"{r.climate_entity}:heating")
            out.append(
                {
                    "key": r.key,
                    "name": r.name,
                    "enabled": r.enabled,
                    "curve": r.curve,
                    "stat": st.to_dict() if (st := e.stats.get(r.key)) else None,
                    "target": r.target,
                    "flex": r.flex,
                    "band": r.band,
                    "current": cur[1] if cur and time.time() - cur[0] < 3600 else None,
                    "setpoint": sp[1] if sp else None,
                    "heating": bool(heat and heat[1] > 0.5),
                }
            )
        return {"rooms": out, "flex_names": FLEX_NAMES}

    @app.post("/api/rooms/{key}")
    async def update_room(key: str, body: RoomIn) -> dict[str, Any]:
        e = eng()
        room = e.setup.room(key)
        if not room:
            raise HTTPException(404, "okänt rum")
        if body.target is not None:
            room.target = max(15.0, min(26.0, round(body.target * 2) / 2))
        if body.flex is not None:
            room.flex = max(0, min(2, body.flex))
        if body.enabled is not None:
            room.enabled = body.enabled
        if body.curve is not None:
            room.curve = body.curve
        e.save_setup(e.setup)
        e.store.put("ledger_rebuild", True)
        e.store.put("ledger_day", None)
        await e.replan()
        return room.model_dump()

    @app.get("/api/setup")
    async def get_setup() -> dict[str, Any]:
        return eng().setup.model_dump()

    @app.get("/api/discover")
    async def get_discover() -> dict[str, Any]:
        return await eng().discover()

    @app.post("/api/setup")
    async def post_setup(body: dict[str, Any]) -> dict[str, Any]:
        e = eng()
        try:
            setup = Setup.model_validate(body)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(400, f"ogiltiga inställningar: {exc}") from exc
        setup.done = not setup.missing()
        e.save_setup(setup)
        e.store.put("ledger_rebuild", True)
        e.store.put("ledger_day", None)
        e.model.fitted_at = 0
        e.event("Inställningarna sparades.")
        return {"ok": True, "missing": setup.missing()}

    @app.post("/api/recompute")
    async def recompute() -> dict[str, Any]:
        e = eng()
        e.store.put("ledger_rebuild", True)
        e.store.put("ledger_day", None)
        e.model.fitted_at = 0
        await e.hourly()
        return {"ok": True}

    @app.get("/api/writes")
    async def writes() -> list[dict[str, Any]]:
        return [dict(r) for r in eng().store.recent_writes(30)]

    return app


def plan_view(plan: dict[str, Any]) -> dict[str, Any] | None:
    """Nästa dygn i timmar, för grafen."""
    if not plan:
        return None
    hours = []
    for i in range(0, min(96, len(plan["price"])), 4):
        t = plan["start"] + i * 900
        hours.append(
            {
                "ts": t,
                "t": datetime.fromtimestamp(t).strftime("%H"),
                "out": plan["t_out"][i],
                "price": round(sum(plan["price"][i : i + 4]) / 4, 2),
                "power": round(sum(plan["power"][i : i + 4]) / 4, 2),
                "temp": plan["temps"][i + 4] if i + 4 < len(plan["temps"]) else None,
                "forecast": i >= plan["forecast_from"],
            }
        )
    return {"hours": hours, "band": plan["band"]}
