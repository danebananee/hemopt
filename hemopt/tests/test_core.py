import json
from datetime import datetime

import numpy as np
import pytest

from hemopt.config import Level, Price, Room, Setup, migrate_profile
from hemopt.control import plan_fraction, room_setpoint
from hemopt.model import HouseModel, fit
from hemopt.prices import contract_prices, unit_price
from hemopt.simulate import Band, house_band, plan_heat, simulate_day
from hemopt.store import Store

MODEL = HouseModel(k=0.09, m=-0.4, tau_h=100, default=False)


def spiky_prices(n=96):
    p = np.full(n, 1.0)
    p[32:48] = 4.0  # dyrt 08–12
    return p


def test_plan_preheats_before_price_spike():
    band = Band(20.5, 21.5, 21.0, 21.0)
    t_out = np.full(96, 0.0)
    power, temps = plan_heat(MODEL, t_out, spiky_prices(), 20.8, band, 3.2)
    assert power[24:32].mean() > power[32:48].mean()  # mer värme före toppen än under
    assert temps[32] > temps[48]  # huset laddas och får sedan svalna


def test_plan_keeps_comfort_band():
    band = Band(20.5, 21.5, 21.0, 21.0)
    _, temps = plan_heat(MODEL, np.full(144, -5.0), spiky_prices(144), 21.0, band, 3.2)
    assert temps.min() > 20.4 and temps.max() < 21.6


def test_flat_price_uses_steady_heat():
    band = Band(20.5, 21.5, 21.0, 21.0)
    power, _ = plan_heat(MODEL, np.full(96, 0.0), np.full(96, 2.0), 20.5, band, 3.2)
    steady = MODEL.heat_kw(20.5, 0.0)
    assert abs(power.mean() - steady) < 0.25


def test_contract_prices_daily_is_mean():
    t0 = int(datetime(2026, 12, 1).timestamp())
    times = [t0 + i * 900 for i in range(96)]
    spot = list(spiky_prices())
    daily = contract_prices(spot, times, "daily")
    assert pytest.approx(daily[0]) == np.mean(spot)
    assert contract_prices(spot, times, "quarterly") == spot


def test_unit_price_includes_vat_and_adders():
    assert unit_price(1.0, Price(adders_ore=100, vat=0.25)) == pytest.approx(2.25)


def test_room_setpoint_levels():
    r = Room(key="a", name="A", climate_entity="climate.a", target=21.0, flex=2)
    assert room_setpoint(r, Level.ENERGY, None) == 20.0
    assert room_setpoint(r, Level.COST, 1.0) == 22.0
    assert room_setpoint(r, Level.COST, 0.5) == 21.0
    fixed = Room(key="b", name="B", climate_entity="climate.b", target=21.0, flex=0)
    assert room_setpoint(fixed, Level.COST, 1.0) == 21.0


def test_plan_fraction():
    band = Band(20.0, 22.0, 21.0, 21.0)
    assert plan_fraction([21.0] * 10, band) == pytest.approx(0.5)


def test_simulate_day_orders_levels():
    setup = Setup(
        total_power_entity="sensor.p",
        outdoor_entity="sensor.o",
        price=Price(contract="daily"),
        rooms=[Room(key="a", name="A", climate_entity="climate.a", target=21.0, flex=1)],
    )
    band = house_band(setup, {"a": 22.0})  # utan styrning står termostaten på 22
    t0 = int(datetime(2026, 12, 1).timestamp())
    times = np.array([t0 + i * 900 for i in range(96)])
    t_out = np.full(96, 0.0)
    t_in = np.full(96, 22.0)
    heat = np.full(96, MODEL.heat_kw(22.0, 0.0) * 0.25)
    other = np.full(96, 0.15)
    res = {
        r.level: r
        for r in simulate_day(MODEL, setup, band, times, t_out, spiky_prices(), t_in, heat, other, Level.OFF)
    }
    assert res[Level.OFF].measured and not res[Level.ENERGY].measured
    assert res[Level.ENERGY].kwh < res[Level.OFF].kwh
    assert res[Level.COST].cost < res[Level.ENERGY].cost  # kvartspris + lastflytt


def test_fit_recovers_signature(tmp_path):
    store = Store(tmp_path / "t.db")
    setup = Setup(
        total_power_entity="sensor.p",
        outdoor_entity="sensor.o",
        rooms=[Room(key="a", name="A", climate_entity="climate.a", temperature_entity="sensor.a")],
    )
    rng = np.random.default_rng(1)
    start = 1_790_000_000 // 3600 * 3600
    rows, hp = [], []
    t_in = 21.0
    for h in range(24 * 30):
        ts = start + h * 3600
        t_out = 5 + 8 * np.sin(h / 24 / 5) + rng.normal(0, 0.5)
        heat = max(0.0, 0.1 * (t_in - t_out) - 0.3 + rng.normal(0, 0.05))
        rows += [
            ("sensor.a", ts, t_in + rng.normal(0, 0.05)),
            ("sensor.o", ts, t_out),
            ("sensor.p", ts, (heat + 0.5) * 1000),
        ]
        hp.append((ts, heat, 0.0, heat * 3, 0.0))
    store.add_samples(rows)
    store.add_hp_hours(hp)
    m = fit(store, setup, start, start + 24 * 30 * 3600, 0)
    assert not m.default
    assert m.k == pytest.approx(0.1, rel=0.15)
    assert m.base_kw == pytest.approx(0.5, abs=0.1)
    assert m.cop_heat == pytest.approx(3.0, rel=0.01)


def test_migrate_profile(tmp_path):
    p = tmp_path / "profile.json"
    p.write_text(
        json.dumps(
            {
                "site": {"price_area": "SE3", "weather_entity": "weather.home"},
                "energy_price": {
                    "contract": "daily",
                    "energy_tax_ore": 36,
                    "transfer_fee_normal_ore": 35.6,
                    "supplier_markup_ore": 7,
                    "vat_rate": 0.25,
                },
                "base_load": {"total_power_entity": "sensor.p1"},
                "heat_pump": {"outdoor_entity": "sensor.ute", "max_electrical_kw": 3.2},
                "heat_curve": {"fine_entity": "climate.kurva"},
                "rooms": [
                    {
                        "key": "sovrum",
                        "name": "Sovrum",
                        "climate_entity": "climate.s",
                        "priority": 3,
                        "comfort_min": 18.5,
                        "comfort_max": 22.0,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    s = migrate_profile(p, {"sovrum": 19.5})
    assert s.done and s.rooms[0].target == 19.5 and s.rooms[0].flex == 2
    assert s.heat_pump.curve_entity == "climate.kurva"
    assert s.price.adders_ore == pytest.approx((7 + 36 + 35.6) * 1.25, abs=0.1)


def test_ext_block_mask_and_shift():
    from hemopt.ext import DHW_MAX_RUN, block_mask, shift_dhw

    price = np.full(96, 1.0)
    price[28:52] = 3.0  # 6 dyra timmar
    mask = block_mask(price)
    assert mask[40:52].all() and not mask[:40].any()  # blocket slutar där priset faller
    runs, run = [], 0
    for m in mask:
        run = run + 1 if m else (runs.append(run) or 0) if run else 0
    assert max(runs + [run]) <= DHW_MAX_RUN
    dhw = np.full(96, 0.05)
    moved = shift_dhw(dhw, mask)
    assert moved[mask].sum() == 0
    assert moved.sum() == pytest.approx(dhw.sum() + dhw[mask].sum() * 0.02)
    assert (moved * price).sum() < (dhw * price).sum()
    assert not block_mask(np.full(96, 2.0)).any()  # platt pris: inget att vinna


def test_ext_dhw_lowers_level3_cost():
    from hemopt.config import ExtPort

    setup = Setup(
        total_power_entity="sensor.p",
        outdoor_entity="sensor.o",
        price=Price(contract="daily"),
        rooms=[Room(key="a", name="A", climate_entity="climate.a", target=21.0, flex=1)],
    )
    band = house_band(setup, {"a": 21.0})
    t0 = int(datetime(2026, 12, 1).timestamp())
    times = np.array([t0 + i * 900 for i in range(96)])
    args = (MODEL, setup, band, times, np.full(96, 0.0), spiky_prices())
    rest = (np.full(96, 21.0), np.full(96, 0.5), np.full(96, 0.2), Level.OFF)
    dhw = np.full(96, 0.05)
    before = {r.level: r.cost for r in simulate_day(*args, *rest, dhw_actual=dhw)}
    setup.heat_pump.ext_ports = [ExtPort(entity="climate.ext1", function="dhw")]
    after = {r.level: r.cost for r in simulate_day(*args, *rest, dhw_actual=dhw)}
    assert after[Level.COST] < before[Level.COST]
    assert after[Level.OFF] == before[Level.OFF]


def test_room_modes_and_temps():
    from hemopt.rooms import RoomStat, room_temp

    full = RoomStat(duty=0.97, temp=19.7, target=21.0, hours=100)
    off = RoomStat(duty=0.0, temp=21.5, target=19.5, hours=100)
    ctl = RoomStat(duty=0.4, temp=21.3, target=21.0, hours=100)
    assert (full.mode, off.mode, ctl.mode) == ("full", "av", "styrd")
    assert RoomStat(duty=0.5, temp=21.0, target=21.0, hours=10).mode == "okänd"
    # Vid nuvarande börvärde blir det alltid den uppmätta temperaturen.
    for st in (full, off, ctl):
        assert room_temp(st, st.target) == pytest.approx(st.temp)
    assert room_temp(full, 20.5) == pytest.approx(19.7)  # sänkning märks inte
    assert room_temp(off, 19.0) == pytest.approx(21.5)  # sänkning märks inte
    assert room_temp(ctl, 20.5) == pytest.approx(20.8)  # följer börvärdet


def test_house_band_narrows_with_unresponsive_rooms():
    from hemopt.rooms import RoomStat

    setup = Setup(
        rooms=[
            Room(key="a", name="A", climate_entity="climate.a", target=21.0, flex=1),
            Room(key="b", name="B", climate_entity="climate.b", target=21.0, flex=1),
        ]
    )
    stats = {
        "a": RoomStat(duty=0.4, temp=21.0, target=21.0, hours=100),
        "b": RoomStat(duty=0.0, temp=22.0, target=21.0, hours=100),
    }
    plain, real = house_band(setup), house_band(setup, None, stats)
    assert plain.hi - plain.lo == pytest.approx(1.0)
    assert real.hi - real.lo == pytest.approx(0.5)


def test_history_to_samples():
    from hemopt.rooms import history_to_samples

    t0 = int(datetime(2026, 12, 1).timestamp())
    iso = lambda t: datetime.fromtimestamp(t).astimezone().isoformat()  # noqa: E731
    hist = [
        [
            {
                "entity_id": "climate.a",
                "last_updated": iso(t0),
                "attributes": {"hvac_action": "heating", "current_temperature": 20.5, "temperature": 21},
            },
            {
                "entity_id": "climate.a",
                "last_updated": iso(t0 + 1800),
                "attributes": {"hvac_action": "idle", "current_temperature": 21.0, "temperature": 21},
            },
        ]
    ]
    rows = history_to_samples(hist, t0 + 3600)
    heat = [v for e, _, v in rows if e == "climate.a:heating"]
    assert len(heat) == 12 and sum(heat) == 6  # första halvtimmen värmer, andra inte


def test_spread_hourly_follows_meter():
    from hemopt.ledger import spread_hourly

    times = np.arange(0, 3600 * 2, 900)
    total = np.array([0.15, 0.75, 0.75, 0.15, 0.15, 0.15, 0.15, 0.15])  # kompressorn går kvart 2–3
    heat = np.full(8, 1.0 / 4)  # räknaren: 1 kWh första timmen, jämnt utsmetat
    heat[4:] = 0.0
    (h,) = spread_hourly(times, total, 0.15, heat)
    assert h.sum() == pytest.approx(1.0)
    assert h[1] == pytest.approx(0.5) and h[0] == 0.0
    assert (h <= total + 1e-9).all()


def test_heat_blocks_pause_and_catch_up():
    from hemopt.ext import heat_block_mask, run_with_heat_blocks

    band = Band(20.8, 21.2, 21.0, 21.0)
    t_out = np.full(96, 0.0)
    plan, _ = plan_heat(MODEL, t_out, np.full(96, 2.0), 21.0, band, 3.2)
    mask = heat_block_mask(spiky_prices())
    assert mask[32:48].any() and mask.sum() <= 16
    power, temps = run_with_heat_blocks(MODEL, t_out, plan, 21.0, mask, 3.2, band.lo)
    assert (power[mask] == 0).all()
    assert temps.min() > band.lo - 0.4  # pausen avbryts innan huset blir kallt
    assert abs(power.sum() - plan.sum()) < 0.1 * plan.sum()  # värmen tas igen
    assert not heat_block_mask(spiky_prices(), max_run=1).any()


def test_ext_heat_lowers_level3_cost_with_quarter_price():
    from hemopt.config import ExtPort

    setup = Setup(
        total_power_entity="sensor.p",
        outdoor_entity="sensor.o",
        price=Price(contract="daily"),
        rooms=[Room(key="a", name="A", climate_entity="climate.a", target=21.0, flex=0)],
    )
    band = house_band(setup, {"a": 21.0})
    t0 = int(datetime(2026, 12, 1).timestamp())
    times = np.array([t0 + i * 900 for i in range(96)])
    args = (MODEL, setup, band, times, np.full(96, 0.0), spiky_prices())
    rest = (np.full(96, 21.0), np.full(96, 0.5), np.full(96, 0.2), Level.OFF)
    before = {r.level: r.cost for r in simulate_day(*args, *rest)}
    setup.heat_pump.ext_ports = [ExtPort(entity="climate.ext2", function="heat")]
    after = {r.level: r.cost for r in simulate_day(*args, *rest)}
    assert after[Level.COST] < before[Level.COST]
    off = {r.level: r.cost for r in simulate_day(*args, *rest, heat_max_run=0)}
    assert off[Level.COST] == pytest.approx(before[Level.COST])


def test_api_reads_json_bodies(tmp_path):
    from fastapi.testclient import TestClient

    from hemopt.config import Runtime
    from hemopt.web import create_app

    rt = Runtime(data_dir=tmp_path, ha_url="http://127.0.0.1:9", ha_token="x", addon=False)
    with TestClient(create_app(rt)) as client:
        assert client.post("api/level", json={"level": 1}).json() == {"level": 1}
        # Utan inställningar går nivå 2 inte att välja, men anropet ska läsas (inte 422).
        assert client.post("api/level", json={"level": 2}).status_code == 409
        assert client.post("api/rooms/finns_inte", json={"target": 21}).status_code == 404


class FakeHA:
    def __init__(self, values):
        self.values = dict(values)
        self.writes = []

    async def state(self, entity):
        return {"state": "heat", "attributes": {"temperature": self.values.get(entity)}}

    async def set_temperature(self, entity, value):
        self.writes.append((entity, value))
        self.values[entity] = value


def _noon(monkeypatch):
    import time as _t

    from hemopt import control

    monkeypatch.setattr(
        control.time, "localtime", lambda *a: _t.struct_time((2026, 12, 4, 12, 0, 0, 4, 338, 0))
    )


def test_curve_state_follows_entity(tmp_path, monkeypatch):
    import asyncio

    from hemopt.config import HeatPump
    from hemopt.control import Controller

    _noon(monkeypatch)
    store = Store(tmp_path / "t.db")
    # Utgångsläge sparat för ett annat reglage (rumsbörvärdet 16,5).
    store.put("curve", {"reference": 16.5, "offset": -1.0, "last_day": "2026-01-01"})
    ha = FakeHA({"climate.curver": 48.6})
    ctl = Controller(ha, store)
    setup = Setup(heat_pump=HeatPump(curve_entity="climate.curver", curve_max_total=6))
    msg = asyncio.run(ctl.adjust_curve(setup, Level.ENERGY, deficit=0.0, surplus_share=0.8))
    assert ha.writes == [("climate.curver", 48.1)] and "Sänkte" in msg
    assert store.get("curve")["reference"] == 48.6
    asyncio.run(ctl.restore_curve(setup, "test"))
    assert ha.values["climate.curver"] == 48.6


def test_curve_raises_faster_than_it_lowers(tmp_path, monkeypatch):
    import asyncio

    from hemopt.config import HeatPump
    from hemopt.control import Controller

    _noon(monkeypatch)
    store = Store(tmp_path / "t.db")
    store.put("curve", {"entity": "climate.curver", "reference": 48.6, "offset": -4.0})
    ha = FakeHA({"climate.curver": 44.6})
    setup = Setup(heat_pump=HeatPump(curve_entity="climate.curver", curve_max_total=6))
    asyncio.run(
        Controller(ha, store).adjust_curve(setup, Level.ENERGY, deficit=0.0, surplus_share=0.9, urgent=True)
    )
    assert ha.values["climate.curver"] == pytest.approx(46.6)  # halva sänkningen tillbaka direkt


def test_write_backoff(tmp_path):
    import asyncio

    from hemopt.control import Controller

    ha = FakeHA({})
    ctl = Controller(ha, Store(tmp_path / "t.db"))
    # Molnet visar fortfarande det gamla värdet: skriv inte om direkt.
    assert asyncio.run(ctl._write("climate.a", 21.0, 20.5, "test"))
    assert not asyncio.run(ctl._write("climate.a", 21.0, 20.5, "test"))
    assert len(ha.writes) == 1


def test_discovery_prefers_curve_slope():
    from hemopt.discovery import discover

    def climate(eid, t):
        return {"entity_id": eid, "attributes": {"temperature": t, "friendly_name": eid}}

    found = discover(
        [
            climate("climate.h66_hproom_temp_setpoint", 16.5),
            climate("climate.h66_hpheat_set_2_curver_2", 35.0),
            climate("climate.h66_hpheat_set_2_curver", 48.6),
            climate("climate.h66_hpheat_set_1_curvel", 20.0),
        ]
    )
    assert found["suggestion"]["heat_pump"]["curve_entity"] == "climate.h66_hpheat_set_2_curver"


def test_room_deficit_ignores_preheat():
    from hemopt.control import room_deficit

    temp = {0: 20.0, 3600: 20.2, 7200: 20.4}
    preheat = {0: 21.5, 3600: 21.5, 7200: 21.5}
    assert room_deficit(temp, preheat, floor=20.0) == 0.0
    assert room_deficit(temp, dict.fromkeys(temp, 20.5), floor=21.0) == pytest.approx(0.3)
    assert room_deficit(temp, preheat, floor=21.0, since=3600) == pytest.approx(0.7)
    assert room_deficit({}, preheat, floor=20.0) is None


def test_restore_baseline_reports_rooms_not_yet_restored(tmp_path):
    import asyncio

    from hemopt.config import Room
    from hemopt.control import Controller

    class LaggingHA(FakeHA):
        async def set_temperature(self, entity, value):
            self.writes.append((entity, value))  # molnet visar inte värdet än

    store = Store(tmp_path / "t.db")
    store.put("baseline", {"a": 21.0, "b": 20.0})
    rooms = [Room(key=k, name=k, climate_entity=f"climate.{k}", target=21) for k in "ab"]
    setup = Setup(rooms=rooms)
    ha = LaggingHA({"climate.a": 20.5, "climate.b": 20.0})
    ctl = Controller(ha, store)
    assert asyncio.run(ctl.restore_baseline(setup)) == {"a"}
    ha.values["climate.a"] = 21.0
    assert asyncio.run(ctl.restore_baseline(setup, only={"a"})) == set()
    assert ha.writes == [("climate.a", 21.0)]
