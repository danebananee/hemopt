"""Huvudloopen: mäter, lär sig, planerar och styr."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import date, datetime, timedelta
from typing import Any

import numpy as np

from . import health, ledger, prices, savings
from .config import LEVEL_NAMES, ExtPort, Level, Runtime, Setup, migrate_profile
from .control import Controller, apply_ext, curve_effect, curve_effect_for, plan_fraction
from .curve import CurveController
from .discovery import discover
from .ha import HomeAssistant, as_float, power_kw
from .model import HouseModel, fit
from .rooms import RoomStat, history_to_samples, room_stats
from .simulate import house_band, plan_heat
from .store import Store

_LOGGER = logging.getLogger(__name__)
Q = 900


def _dec(x: float) -> str:
    return f"{x:.1f}".replace(".", ",")


def _kr(x: float) -> str:
    return f"{x:,.0f} kr".replace(",", " ")


HORIZON = 36 * 4
DEAD_AFTER = 600  # sekunder utan livstecken innan värmepumpen räknas som borta


class Engine:
    def __init__(self, runtime: Runtime) -> None:
        self.rt = runtime
        runtime.data_dir.mkdir(parents=True, exist_ok=True)
        self.store = Store(runtime.data_dir / "hemopt.db")
        self.ha = HomeAssistant(runtime.ha_url, runtime.ha_token)
        self.control = Controller(self.ha, self.store)
        self.curve = CurveController(self.control)
        self.setup = self._load_setup()
        self.model = HouseModel.from_dict(self.store.get("model"))
        self.plan: dict[str, Any] = {}
        self.status: dict[str, Any] = {"ha_online": False, "started": int(time.time()), "errors": []}
        self.events: list[dict[str, Any]] = []
        self._tasks: list[asyncio.Task] = []
        self._ext_tip: tuple[float, float, int] = (0.0, 0.0, 0)
        self.stats: dict[str, RoomStat] = {}
        self.hp_alive: bool | None = None  # None: ingen värmepump att döma efter
        self._dead_since: int | None = None

    # --- inställningar -------------------------------------------------------
    def _load_setup(self) -> Setup:
        raw = self.store.get("setup")
        if raw:
            return Setup.model_validate(raw)
        migrated = migrate_profile(self.rt.data_dir / "profile.json", self.store.get("manual_setpoints"))
        if migrated:
            _LOGGER.info("tog över inställningar från hemopt 0.x (%d rum)", len(migrated.rooms))
            self.store.put("setup", migrated.model_dump())
            self.store.put("migrated_from_0x", True)
            return migrated
        return Setup()

    def save_setup(self, setup: Setup) -> None:
        self.setup = setup
        self.store.put("setup", setup.model_dump())

    @property
    def level(self) -> Level:
        return Level(int(self.store.get("level", 1)))

    @property
    def level_log(self) -> list[list[int]]:
        return self.store.get("level_log", []) or []

    async def set_level(self, level: Level) -> None:
        old = self.level
        if level == old:
            return
        if old == Level.OFF:
            await self.control.capture_baseline(self.setup)
        self.store.put("level", int(level))
        log = self.level_log
        log.append([int(time.time()), int(level)])
        self.store.put("level_log", log)
        self.event(f"Nivå ändrad till {LEVEL_NAMES[level]}.")
        if level == Level.OFF:
            await self.release_ext()
            await self.step_curve()
            left = await self.control.restore_baseline(self.setup)
            self.store.put("restore_pending", {"rooms": sorted(left), "until": int(time.time()) + 3 * 3600})
        else:
            await self.replan()

    async def release_ext(self) -> None:
        """Släpp alla EXT-block (nivå 1, avstängning)."""
        try:
            await apply_ext(
                self.control,
                self.setup,
                Level.OFF,
                np.zeros(0),
                -1,
                None,
                house_band(self.setup),
                release=True,
            )
        except Exception:  # noqa: BLE001
            _LOGGER.exception("kunde inte släppa EXT-ingångarna")

    def event(self, text: str) -> None:
        self.events.insert(0, {"ts": int(time.time()), "text": text})
        del self.events[30:]

    # --- livscykel ------------------------------------------------------------
    async def start(self) -> None:
        self._tasks = [
            asyncio.create_task(self._loop(self.sample, 60, "mätning")),
            asyncio.create_task(self._loop(self.replan, 900, "planering", delay=20, align=True)),
            asyncio.create_task(self._loop(self.hourly, 3600, "timjobb", delay=5)),
        ]

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        await self.release_ext()
        await self.ha.close()
        self.store.close()

    async def _loop(self, fn, every: int, name: str, delay: int = 0, align: bool = False) -> None:
        await asyncio.sleep(delay)
        while True:
            try:
                await fn()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                _LOGGER.exception("%s misslyckades", name)
                self.status["errors"] = ([f"{time.strftime('%H:%M')} {name}: {exc}"] + self.status["errors"])[
                    :5
                ]
            # align: kör strax efter varje kvartsskifte, så EXT-block följer priset
            await asyncio.sleep(every - time.time() % every + 15 if align else every)

    # --- mätning ----------------------------------------------------------------
    def tracked(self) -> list[str]:
        s = self.setup
        ents = [
            s.total_power_entity,
            s.outdoor_entity,
            s.heat_pump.curve_entity,
            s.heat_pump.hot_water_temp_entity,
            s.heat_pump.forward_setpoint_entity,
            s.heat_pump.aux_entity,
        ]
        for r in s.active_rooms:
            ents += [r.temperature_entity, r.climate_entity]
        return [e for e in ents if e]

    def check_heat_pump(self, states: dict[str, dict], now: int) -> list[tuple[str, int, float]]:
        """Håll reda på om värmepumpen svarar. Efter tio minuters tystnad
        sparas nollor för livstecknen, så att timmarna känns igen som döda."""
        was, self.hp_alive = self.hp_alive, health.alive(self.setup, states)
        if self.hp_alive is not False:
            if was is False and now - (self._dead_since or now) > DEAD_AFTER:
                self.event("Värmepumpen svarar igen.")
            self._dead_since = None
            return []
        if self._dead_since is None:
            self._dead_since = now
        if now - self._dead_since < DEAD_AFTER:
            return []
        return [(e, now, 0.0) for e in health.probes(self.setup)]

    def warnings(self) -> list[dict[str, str]]:
        """Det som gör att hemopt inte kan mäta eller styra som det ska."""
        out, now = [], int(time.time())
        if self._dead_since and now - self._dead_since >= DEAD_AFTER:
            out.append(
                {
                    "title": "Värmepumpen svarar inte",
                    "text": "Alla värden från gatewayen är noll eller saknas. Kontrollera att den har ström "
                    "och att kabeln till värmepumpen sitter i. Kurvan och pauserna rörs inte så länge.",
                }
            )
        silent = []
        for r in self.setup.active_rooms:
            last = self.store.latest(f"{r.climate_entity}:target")
            cur = self.store.latest(r.temperature_entity or f"{r.climate_entity}:current")
            if last and cur and now - cur[0] < 2 * 3600 and cur[1] < last[1] - 3:
                out.append(
                    {
                        "title": f"{r.name} är {_dec(cur[1])}°",
                        "text": f"Termostaten är inställd på {_dec(last[1])}°. Kontrollera att slingan får "
                        "värme: ställdonet, ventilen i golvvärmefördelaren och termostatens batteri.",
                    }
                )
            if not last or now - last[0] > 2 * 3600:
                silent.append(r.name)
        if silent and now - self.status["started"] > 900:
            who = "Ingen termostat" if len(silent) == len(self.setup.active_rooms) else ", ".join(silent)
            verb = "svarar" if who == "Ingen termostat" else "svarar inte"
            out.append(
                {
                    "title": "Termostater utan kontakt",
                    "text": f"{who} {verb}. Prova att ladda om termostaternas integration i Home Assistant.",
                }
            )
        return out

    async def sample(self) -> None:
        if not self.setup.rooms and not self.setup.total_power_entity:
            self.status["ha_online"] = await self.ha.ping()
            return
        wanted = set(self.tracked())
        if self.setup.weather_entity:
            wanted.add(self.setup.weather_entity)
        states = {s["entity_id"]: s for s in await self.ha.states() if s["entity_id"] in wanted}
        self.status["ha_online"] = True
        now = int(time.time())
        rows: list[tuple[str, int, float]] = self.check_heat_pump(states, now)
        for eid, s in states.items():
            if self.hp_alive is False and health.from_gateway(self.setup, eid):
                continue  # nollor från en gateway utan kontakt är inga mätvärden
            attrs = s.get("attributes", {})
            if eid.startswith("climate."):
                for key, attr in (("current", "current_temperature"), ("target", "temperature")):
                    v = attrs.get(attr)
                    if isinstance(v, (int, float)):
                        rows.append((f"{eid}:{key}", now, float(v)))
                if "hvac_action" in attrs:
                    rows.append((f"{eid}:heating", now, 1.0 if attrs["hvac_action"] == "heating" else 0.0))
                # hemopt 0.x sparade börvärdet under själva entitets-id:t
                if isinstance(attrs.get("temperature"), (int, float)):
                    rows.append((eid, now, float(attrs["temperature"])))
            elif eid.startswith("weather."):
                for key in ("temperature", "cloud_coverage", "wind_speed"):
                    v = attrs.get(key)
                    if isinstance(v, (int, float)):
                        rows.append((f"{eid}:{key}", now, float(v)))
            elif eid == self.setup.total_power_entity:
                v = power_kw(s)
                if v is not None:
                    rows.append((eid, now, v * 1000))  # lagras i W som tidigare
            else:
                v = as_float(s)
                if v is not None:
                    rows.append((eid, now, v))
        self.store.add_samples(rows)
        self.status["last_sample"] = now

    # --- timjobb: priser, värmepumpsstatistik, modell och bokföring ------------
    async def hourly(self) -> None:
        if not self.setup.total_power_entity:
            return
        if not self.store.get("legacy_prices_imported"):
            n = self.store.import_legacy_prices()
            self.store.put("legacy_prices_imported", True)
            _LOGGER.info("importerade %d spotpriser från hemopt 0.x", n)
        await prices.refresh(self.store, self.setup.price.area, days_back=3)
        await self._backfill_safe()
        self.stats = room_stats(self.store, self.setup, int(time.time()))
        if self.store.get("curve_effect_day") != date.today().isoformat():
            eff = curve_effect(self.store, self.setup, int(time.time()))
            # Ett tidigare resultat för samma reglage behålls tills det finns nog data för ett nytt.
            if eff is not None or curve_effect_for(self.store, self.setup) is None:
                self.store.put("curve_effect", eff)
            self.store.put("curve_effect_day", date.today().isoformat())
        try:
            fresh = await self.sync_heat_pump()
        except Exception as exc:  # noqa: BLE001 – hämtas nästa timme, resten av jobbet ska köras
            _LOGGER.warning("kunde inte hämta värmepumpens statistik: %s", exc)
            fresh = 0
        if fresh > 48:
            # Mycket ny värmepumpsdata (första hämtningen): räkna om allt.
            self.model.fitted_at = 0
            self.store.put("ledger_rebuild", True)
            self.store.put("ledger_day", None)
        now = int(time.time())
        if now - self.model.fitted_at > 6 * 3600:
            self.model = await asyncio.to_thread(fit, self.store, self.setup, now - 90 * 86400, now, now)
            self.store.put("model", self.model.to_dict())
            _LOGGER.info("modell tränad: %s", self.model.to_dict())
        last = self.store.get("ledger_day")
        today = date.today().isoformat()
        if last != today:
            baseline = self.store.get("baseline", {}) or {}
            days = 120 if last is None or self.store.get("ledger_rebuild") else 3
            n = await asyncio.to_thread(
                ledger.rebuild, self.store, self.setup, self.model, baseline, self.level_log, days
            )
            self.store.put("ledger_day", today)
            self.store.put("ledger_rebuild", False)
            _LOGGER.info("bokförde %d dygn", n)
        await self.step_curve()

    async def backfill_rooms(self) -> None:
        """Första gången: hämta termostaternas senaste vecka från Home
        Assistant, så att rumsmodellen fungerar direkt."""
        rooms = self.setup.active_rooms
        if not rooms or self.store.get("rooms_backfilled"):
            return
        row = self.store.query("SELECT MIN(ts) AS t FROM samples WHERE entity_id LIKE '%:heating'")
        until = (row[0]["t"] if row and row[0]["t"] else None) or int(time.time())
        hist = await self.ha.history(
            [r.climate_entity for r in rooms],
            datetime.fromtimestamp(until - 8 * 86400).astimezone(),
            datetime.fromtimestamp(until).astimezone(),
        )
        rows = history_to_samples(hist, until)
        self.store.add_samples(rows)
        self.store.put("rooms_backfilled", True)
        _LOGGER.info("hämtade termostathistorik: %d punkter", len(rows))

    async def _backfill_safe(self) -> None:
        try:
            await self.backfill_rooms()
        except Exception as exc:  # noqa: BLE001 – försöks igen nästa timme
            _LOGGER.warning("kunde inte hämta termostathistorik: %s", exc)

    async def sync_heat_pump(self) -> int:
        hp = self.setup.heat_pump
        groups = {
            "heat": hp.heating_kwh_entities,
            "dhw": hp.hot_water_kwh_entities,
            "hout": hp.heat_out_kwh_entities,
            "dout": hp.hot_water_out_kwh_entities,
        }
        ids = sorted({e for g in groups.values() for e in g})
        if not ids:
            return 0
        last = self.store.last_hp_hour()
        first = self.store.first_sample_ts() or int(time.time()) - 30 * 86400
        start = datetime.fromtimestamp((last or first) - 3 * 3600).astimezone()
        stats = await self.ha.statistics(ids, start, ["change"])
        per: dict[int, dict[str, float]] = {}
        for sid, items in stats.items():
            for it in items:
                ts = int(it["start"] / 1000) if it["start"] > 1e11 else int(it["start"])
                if it.get("change") is not None:
                    per.setdefault(ts, {})[sid] = float(it["change"])
        rows = []
        dead = health.dead_hours(self.store, self.setup, int(start.timestamp()), int(time.time()) + 3600)
        for ts, vals in sorted(per.items()):

            def total(key: str, vals=vals) -> float | None:
                have = [vals[e] for e in groups[key] if e in vals]
                return sum(have) if have else None

            limit = hp.max_kw * 2 + 6
            limits = (limit, limit, limit * 5, limit * 5)
            if ts in dead:
                rows.append((ts, None, None, None, None))
            else:
                vals_ok = [
                    health.plausible_hour(total(k), lim) for k, lim in zip(groups, limits, strict=True)
                ]
                rows.append((ts, *vals_ok))
        self.store.add_hp_hours(rows)
        return len(rows) if last is None else 0

    async def step_curve(self) -> None:
        try:
            msg = await self.curve.step(self.setup, self.level, self.hp_alive)
        except Exception:  # noqa: BLE001 – kurvan får inte stoppa resten
            _LOGGER.exception("kurvsteget misslyckades")
            return
        if msg:
            self.event(msg)

    # --- planering och styrning ---------------------------------------------------
    async def forecast_out(self, start: int) -> np.ndarray:
        now_out = None
        if self.setup.outdoor_entity:
            now_out = self.outdoor_now()
        fc = []
        if self.setup.weather_entity:
            fc = await self.ha.hourly_forecast(self.setup.weather_entity)
        pts = []
        for f in fc:
            try:
                pts.append((int(datetime.fromisoformat(f["datetime"]).timestamp()), float(f["temperature"])))
            except (KeyError, TypeError, ValueError):
                continue
        times = start + Q * np.arange(HORIZON)
        if pts:
            xs, ys = zip(*pts, strict=True)
            out = np.interp(times, xs, ys)
            if now_out is not None:  # väderprognosen och husets egen givare skiljer sig ofta
                bias = now_out - float(np.interp(start, xs, ys))
                out = out + bias * np.exp(-(times - start) / (12 * 3600))
            return out
        return np.full(HORIZON, now_out if now_out is not None else 5.0)

    def outdoor_now(self) -> float | None:
        s = self.setup
        ents = [s.outdoor_entity]
        if self.hp_alive is False and health.from_gateway(s, s.outdoor_entity):
            ents = []
        for ent in [*ents, f"{s.weather_entity}:temperature"]:
            last = self.store.latest(ent) if ent else None
            if last and time.time() - last[0] < 3600:
                return last[1]
        return None

    def current_indoor(self) -> float | None:
        vals, ws = [], []
        for r in self.setup.active_rooms:
            ent = r.temperature_entity or f"{r.climate_entity}:current"
            last = self.store.latest(ent)
            if last and time.time() - last[0] < 1800:
                vals.append(last[1])
                ws.append(r.weight)
        return float(np.average(vals, weights=ws)) if vals else None

    async def replan(self) -> None:
        if self.setup.missing():
            return
        start = (int(time.time()) // Q) * Q
        spot, forecast_from = prices.quarter_series(self.store, start, HORIZON)
        if not spot:
            return
        t_out = await self.forecast_out(start)
        baseline = self.store.get("baseline", {}) or {}
        band = house_band(self.setup, baseline, self.stats)
        t_in = self.current_indoor() or band.target
        cost = np.array([prices.unit_price(p, self.setup.price) for p in spot])
        times = [start + i * Q for i in range(len(spot))]
        # Planen följer det pris hushållet faktiskt betalar. Med dygnspris
        # flyttas värme bara mellan dygn med olika pris.
        own = np.array(
            [
                prices.unit_price(p, self.setup.price)
                for p in prices.contract_prices(spot, times, self.setup.price.contract)
            ]
        )
        power, temps = await asyncio.to_thread(
            plan_heat,
            self.model,
            t_out,
            own,
            min(max(t_in, band.lo), band.hi),
            band,
            self.setup.heat_pump.max_kw,
        )
        self.plan = {
            "start": start,
            "spot": spot,
            "price": cost.round(3).tolist(),
            "power": power.round(3).tolist(),
            "temps": temps.round(2).tolist(),
            "t_out": t_out.round(1).tolist(),
            "forecast_from": forecast_from,
            "band": {"lo": band.lo, "hi": band.hi, "target": band.target},
            "t_in": t_in,
        }
        level = self.level
        day_start, _ = ledger.day_bounds(date.today())
        day_spot, _ = prices.quarter_series(self.store, day_start, 96)
        day_times = [day_start + i * Q for i in range(96)]
        day_prices = np.array(
            [
                prices.unit_price(p, self.setup.price)
                for p in prices.contract_prices(day_spot, day_times, self.setup.price.contract)
            ]
        )
        ext_events = []
        if self.hp_alive is not False:  # utan kontakt går inget att ställa
            ext_events = await apply_ext(
                self.control,
                self.setup,
                level,
                day_prices,
                (start - day_start) // Q,
                self.current_indoor(),
                band,
            )
        for text in ext_events:
            self.event(text)
        if level == Level.OFF:
            # Termostater som inte tog emot sitt gamla värde vid bytet till nivå 1
            # försöks igen (högst en gång i timmen) under tre timmar. Rum som
            # väl visat sitt värde rörs inte, så egna ändringar får vara kvar.
            rp = self.store.get("restore_pending") or {}
            if rp.get("rooms") and time.time() < rp.get("until", 0):
                left = await self.control.restore_baseline(self.setup, only=set(rp["rooms"]))
                self.store.put("restore_pending", {**rp, "rooms": sorted(left)})
            return
        frac = plan_fraction(temps.tolist(), band) if level == Level.COST else None
        changes = await self.control.apply(self.setup, level, frac)
        if changes:
            self.event(
                "Ändrade "
                + ", ".join(f"{c['room']} till {c['to']:g}°" for c in changes[:4])
                + (" m.fl." if len(changes) > 4 else "")
                + "."
            )

    # --- sammanställningar för gränssnittet ------------------------------------
    def summary(self) -> dict[str, Any]:
        today = date.today()
        month_start = today.replace(day=1).isoformat()
        since30 = (today - timedelta(days=30)).isoformat()
        rows = self.store.level_days(min(month_start, since30))
        levels = {}
        for lvl in Level:
            month = [r for r in rows if r["level"] == lvl and r["day"] >= month_start]
            last30 = [r for r in rows if r["level"] == lvl and r["day"] >= since30]
            levels[int(lvl)] = {
                "name": LEVEL_NAMES[lvl],
                "month_cost": sum(r["cost"] for r in month),
                "month_kwh": sum(r["kwh"] for r in month),
                "d30_cost": sum(r["cost"] for r in last30),
                "d30_kwh": sum(r["kwh"] for r in last30),
                "d30_cold": sum(r["cold_dh"] for r in last30),
                "days": len(last30),
                "measured_days": sum(r["measured"] for r in last30),
            }
        days = sorted({r["day"] for r in rows if r["day"] >= since30})
        daily = [
            {"day": d, **{str(r["level"]): round(r["cost"], 1) for r in rows if r["day"] == d}} for d in days
        ]
        return {"levels": levels, "daily": daily}

    def savings(self) -> dict[str, Any]:
        """Besparingen sedan styrningen började, per månad och senaste 30 dygnen."""
        rows = self.store.days((date.today() - timedelta(days=400)).isoformat())
        ctl = [r for r in rows if r["level"] != Level.OFF]
        today = date.today()
        since30 = (today - timedelta(days=30)).isoformat()
        month = today.replace(day=1).isoformat()
        k_rel = self.model.k_rel
        start = ctl[0]["day"] if ctl else None
        check = None
        if start:
            before = [(r["t_out"], r["kwh_total"]) for r in rows if r["day"] < start]
            check = savings.meter_check(before, [(r["t_out"], r["kwh_total"]) for r in ctl])
        last30 = [r for r in rows if r["day"] >= since30]
        return {
            "since": start,
            "total": savings.summarize(ctl, k_rel),
            "month": savings.summarize([r for r in ctl if r["day"] >= month], k_rel),
            "d30": savings.summarize([r for r in ctl if r["day"] >= since30], k_rel),
            "check": check,
            "contracts": {
                "days": len(last30),
                **{c: sum(r["contracts"][c] for r in last30) for c in savings.CONTRACTS},
                "quarter_l3": sum(r["quarter_l3"] for r in last30),
            },
            "days": [
                {
                    k: (round(r[k], 3) if isinstance(r[k], float) else r[k])
                    for k in (
                        "day",
                        "level",
                        "t_out",
                        "t_in",
                        "kwh_total",
                        "kwh_heat",
                        "cost",
                        "cost_without",
                        "save_temp",
                        "save_curve",
                        "save_shift",
                        "hp_ok",
                    )
                }
                for r in rows[-120:]
            ],
        }

    def history(self, hours: int) -> dict[str, Any]:
        """Timserier till graferna. Döda timmar blir luckor, inte nollor."""
        s, hp = self.setup, self.setup.heat_pump
        now = int(time.time())
        since = now // 3600 * 3600 - hours * 3600
        dead = health.dead_hours(self.store, s, since, now)
        curve = f"{hp.curve_entity}:target"
        weather = f"{s.weather_entity}:temperature"
        rooms = {r.key: r.temperature_entity or f"{r.climate_entity}:current" for r in s.active_rooms}
        keys = [s.total_power_entity, s.outdoor_entity, hp.forward_setpoint_entity, hp.hot_water_temp_entity]
        ents = [e for e in [*keys, curve, weather, *rooms.values()] if e]
        m = self.store.hourly_means(ents, since, now)
        ts = list(range(since, now, 3600))

        def col(ent: str | None, scale: float = 1.0) -> list[float | None]:
            src = m.get(ent or "", {})
            bad = dead if health.from_gateway(s, ent) else set()
            return [None if t in bad or t not in src else round(src[t] * scale, 2) for t in ts]

        out = health.outdoor_series(s, m.get(s.outdoor_entity or "", {}), m[weather], dead)
        w = {r.key: r.weight for r in s.active_rooms}
        temps = {k: col(e) for k, e in rooms.items()}
        house = []
        for i in range(len(ts)):
            have = [(temps[k][i], w[k]) for k in temps if temps[k][i] is not None]
            total = sum(x for _, x in have)
            house.append(round(sum(v * x for v, x in have) / total, 2) if total else None)
        return {
            "ts": ts,
            "kw": col(s.total_power_entity, 0.001),
            "outdoor": [round(out[t], 1) if t in out else None for t in ts],
            "forward": col(hp.forward_setpoint_entity),
            "hot_water": col(hp.hot_water_temp_entity),
            "curve": col(curve),
            "indoor": house,
            "rooms": temps,
        }

    def avg_price(self, days: int = 30) -> float:
        """Snittpris per kWh med avgifter, senaste dygnen."""
        now = int(time.time())
        spot = list(self.store.prices(now - days * 86400, now).values())
        if not spot:
            return 2.0
        return prices.unit_price(float(np.mean(spot)), self.setup.price)

    def hot_water_max(self, entity: str, days: int = 7) -> float | None:
        """Hur varmt varmvattnet brukar bli: median av dygnens högsta värde."""
        now = int(time.time())
        rows = self.store.query(
            "SELECT ts/86400 AS d, MAX(value) AS v FROM samples WHERE entity_id = ? AND ts >= ?"
            " AND value > 1 GROUP BY d",
            (entity, now - days * 86400),
        )
        vals = [r["v"] for r in rows if r["v"] is not None]
        return float(np.median(vals)) if len(vals) >= 3 else None

    def tips(self) -> list[dict[str, str]]:
        """Råd med störst värde först. Rum med för lite värme går före allt
        annat, sedan efter hur många kronor om året de är värda."""
        m, s, stats = self.model, self.setup, self.stats
        price = self.avg_price()
        out: list[tuple[float, str, str]] = []

        def dev(r) -> float:
            return stats[r.key].temp - stats[r.key].target

        cold = [
            r for r in s.active_rooms if (st := stats.get(r.key)) and st.mode == "full" and dev(r) <= -0.5
        ]
        warm = [r for r in s.active_rooms if (st := stats.get(r.key)) and st.mode == "av" and dev(r) >= 1.0]
        if cold:
            c = min(cold, key=dev)
            cs = stats[c.key]
            text = f"Den värmer hela tiden men håller bara {_dec(cs.temp)}° mot önskade {_dec(cs.target)}°."
            if warm:
                w = max(warm, key=dev)
                text += (
                    f" {w.name} är samtidigt {_dec(dev(w))}° för varmt utan att värma."
                    " Kontrollera att termostaterna styr rätt slingor i golvvärmefördelaren."
                )
            else:
                text += " Slingan får för lite flöde. Kontrollera injusteringen i golvvärmefördelaren."
            out.append((1e9, f"{c.name} får för lite värme", text))

        hw = s.heat_pump.hot_water_temp_entity
        if hw and m.dhw_kwh_day > 1 and (tmax := self.hot_water_max(hw)) and tmax >= 56:
            # Ungefär 1,5 % mindre el per grad lägre varmvatten.
            save = m.dhw_kwh_day * min((tmax - 55) * 0.015, 0.25) * 365 * price
            if save >= 100:
                text = (
                    f"Varmvattnet värms till {tmax:.0f} °C. 55 °C räcker i de flesta hem "
                    f"och sparar runt {_kr(save)} om året."
                )
                out.append((save, "Sänk varmvattnet", text))

        styrda = [st.duty for st in stats.values() if st.mode == "styrd" and st.duty is not None]
        l1 = self.summary()["levels"][1]
        if not s.heat_pump.curve_entity and styrda and not cold and max(styrda) < 0.6 and l1["days"] >= 7:
            # Två grader lägre framledning, runt 2 % mindre el per grad, under ett halvår.
            save = l1["d30_kwh"] / l1["days"] * 182 * 0.04 * price
            text = (
                f"Inget rum behöver värme mer än {max(styrda) * 100:.0f} % av tiden. Sänk kurvan i "
                f"värmepumpen en eller ett par grader; det sparar runt {_kr(save)} per vinter."
            )
            out.append((save, "Sänk värmekurvan", text))

        hp = s.heat_pump
        if hp.ext_ports and not hp.ext("dhw") and hp.hot_water_kwh_entities:
            if time.time() - self._ext_tip[0] > 3600:
                self._ext_tip = (time.time(), *ledger.dhw_shift_saving(self.store, s))
            _, save, days = self._ext_tip
            if days >= 7 and save > 5:
                text = (
                    "Ställ en EXT-ingång på att blockera varmvatten i värmepumpen och välj samma under "
                    f"Inställningar. På nivå 3 hade det sparat {_kr(save)} de senaste {days} dygnen."
                )
                out.append((save * 365 / days, "Pausa varmvattnet när elen är dyr", text))

        if s.price.contract == "daily":
            book = self.store.days((date.today() - timedelta(days=30)).isoformat())
            days = len(book)
            d = sum(r["cost"] - r["quarter_l3"] for r in book)
            if days >= 7 and d * 365 / days >= 100:
                text = (
                    f"Med kvartspris och nivå 3 hade de senaste {days} dygnen kostat {_kr(d)} mindre "
                    "än de gjorde med ditt dygnspris."
                )
                out.append((d * 365 / days, "Byt till kvartspris", text))
        out.sort(key=lambda x: -x[0])
        return [{"title": t, "text": x} for _, t, x in out[:3]]

    async def discover(self) -> dict[str, Any]:
        return discover(await self.ha.states())

    def ensure_hp_from_discovery(self, found: dict[str, Any]) -> None:
        """Fyll i värmepumpens mätare från en upptäckt om de saknas (0.x-migrering)."""
        hp = self.setup.heat_pump
        sug = found["suggestion"]["heat_pump"]
        changed = False
        for key in (
            "heating_kwh_entities",
            "hot_water_kwh_entities",
            "heat_out_kwh_entities",
            "hot_water_out_kwh_entities",
        ):
            if not getattr(hp, key) and sug.get(key):
                setattr(hp, key, sug[key])
                changed = True
        if not hp.ext_ports and sug.get("ext_ports"):
            hp.ext_ports = [ExtPort.model_validate(p) for p in sug["ext_ports"]]
            changed = True
        # Varmvattnets toppgivare visar hur varmt vattnet faktiskt blir.
        top = sug.get("hot_water_temp_entity")
        if top and top != hp.hot_water_temp_entity and "setpoint" in (hp.hot_water_temp_entity or "setpoint"):
            hp.hot_water_temp_entity = top
            changed = True
        for key in ("forward_setpoint_entity", "aux_entity"):
            if not getattr(hp, key) and sug.get(key):
                setattr(hp, key, sug[key])
                changed = True
        if changed:
            self.save_setup(self.setup)
