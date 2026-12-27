"""Regressionstester för sådant som gått fel i drift: gatewayen som tappade
kontakten, räknare som nollställdes och kurvan som skrevs utanför ramen."""

import asyncio
import time
from datetime import datetime

import numpy as np
import pytest

from hemopt import curve as curve_mod
from hemopt import health
from hemopt.config import HeatPump, Level, Price, Room, Runtime, Setup
from hemopt.control import Controller
from hemopt.curve import CurveController, advise, day_offset
from hemopt.model import HouseModel
from hemopt.savings import meter_check, split_day, summarize
from hemopt.simulate import house_band
from hemopt.store import Store

MODEL = HouseModel(k=0.09, m=-0.4, tau_h=100, default=False)
CURVE = "climate.h66_curver"
FWD = "sensor.h66_forward"
DHW = "sensor.h66_dhw_top"


class FakeHA:
    def __init__(self, values, ignore=False):
        self.values, self.writes, self.ignore = dict(values), [], ignore

    async def state(self, entity):
        attrs = {"temperature": self.values.get(entity), "min_temp": 10, "max_temp": 80}
        return {"state": "heat", "attributes": attrs}

    async def set_temperature(self, entity, value):
        self.writes.append((entity, value))
        if not self.ignore:
            self.values[entity] = value


def make_setup(rooms=("a",), **hp):
    return Setup(
        total_power_entity="sensor.p1",
        outdoor_entity="sensor.h66_out",
        weather_entity="weather.home",
        rooms=[Room(key=k, name=k.upper(), climate_entity=f"climate.{k}", target=21, flex=0) for k in rooms],
        heat_pump=HeatPump(curve_entity=CURVE, forward_setpoint_entity=FWD, hot_water_temp_entity=DHW, **hp),
    )


def feed(store, duties, temps=None, hours=72, fwd=38.0):
    now = int(time.time()) // 3600 * 3600
    rows = []
    for h in range(1, hours + 1):
        ts = now - h * 3600
        rows += [(FWD, ts, fwd), (DHW, ts, 50.0)]
        for k, duty in duties.items():
            rows += [
                (f"climate.{k}:heating", ts, duty),
                (f"climate.{k}:current", ts, (temps or {}).get(k, 21.0)),
                (f"climate.{k}:target", ts, 21.0),
            ]
    store.add_samples(rows)


@pytest.fixture
def noon(monkeypatch):
    noon = time.struct_time((2026, 12, 4, 12, 0, 0, 4, 338, 0))
    monkeypatch.setattr(curve_mod.time, "localtime", lambda *a: noon)


def step(store, ha, setup, level=Level.ENERGY, alive=True):
    ctl = CurveController(Controller(ha, store))
    return asyncio.run(ctl.step(setup, level, alive)), ctl


# --- datakvalitet -----------------------------------------------------------
def st(v):
    return {"state": str(v)}


def test_gateway_with_only_zeros_is_dead():
    s = make_setup()
    assert health.alive(s, {DHW: st(0.0), FWD: st(0.0)}) is False
    assert health.alive(s, {DHW: st(48.2), FWD: st(0.0)}) is True  # sommar: ingen värme, men varmvatten
    assert health.alive(s, {DHW: st("unavailable")}) is False
    assert health.alive(Setup(), {}) is None


def test_dead_hours_use_weather_instead_of_outdoor_sensor(tmp_path):
    store, s = Store(tmp_path / "t.db"), make_setup()
    store.add_samples([(DHW, 0, 50.0), (DHW, 3600, 0.0), (FWD, 3600, 0.0)])
    dead = health.dead_hours(store, s, 0, 7200)
    assert dead == {3600}
    assert health.outdoor_series(s, {0: -3.0, 3600: 0.0}, {0: -2.0, 3600: -4.0}, dead) == {
        0: -3.0,
        3600: -4.0,
    }


def test_counter_jumps_are_rejected():
    assert health.plausible_hour(-22242.0, 12) is None
    assert health.plausible_hour(20400.0, 12) is None
    assert health.plausible_hour(1.7, 12) == 1.7


def test_sync_drops_dead_and_reset_hours(tmp_path):
    from hemopt.engine import Engine

    e = Engine(Runtime(data_dir=tmp_path, ha_url="http://127.0.0.1:9", ha_token="x", addon=False))
    e.setup = make_setup(
        heating_kwh_entities=["sensor.h66_kwh"], hot_water_kwh_entities=["sensor.h66_dhw_kwh"]
    )
    now = int(time.time()) // 3600 * 3600
    t = [now - k * 3600 for k in (5, 4, 3, 2)]
    e.store.add_samples([(DHW, t[0], 50), (DHW, t[1], 50), (DHW, t[2], 0), (FWD, t[2], 0), (DHW, t[3], 50)])

    async def stats(ids, start, types):
        change = [1.5, -22242.0, 0.0, 20400.0]
        return {i: [{"start": ts, "change": c} for ts, c in zip(t, change, strict=True)] for i in ids}

    e.ha.statistics = stats
    asyncio.run(e.sync_heat_pump())
    hp = e.store.hp_hours(0, now)
    assert [hp[x]["heat_kwh"] for x in t] == [1.5, None, None, None]


# --- kurvan -----------------------------------------------------------------
def test_curve_untouched_when_heat_pump_is_silent(tmp_path, noon):
    store = Store(tmp_path / "t.db")
    feed(store, {"a": 0.2})
    for alive, value in ((False, 48.6), (None, 48.6), (True, 0.0)):
        ha = FakeHA({CURVE: value})
        step(store, ha, make_setup(), alive=alive)
        assert ha.writes == []


def test_curve_lowers_in_small_steps_within_the_limit(tmp_path, noon):
    store = Store(tmp_path / "t.db")
    feed(store, {"a": 0.2})
    ha = FakeHA({CURVE: 48.6})
    msg, _ = step(store, ha, make_setup())
    assert ha.writes == [(CURVE, 48.1)] and "Sänkte" in msg
    step(store, ha, make_setup())  # samma dag: inget mer
    assert len(ha.writes) == 1
    for day in range(20):
        c = store.get("curve")
        c["last_day"] = f"2026-01-{day + 1:02d}"
        store.put("curve", c)
        step(store, ha, make_setup())
    assert ha.values[CURVE] == pytest.approx(45.6)  # aldrig under utgångsläget minus 3


def test_own_bad_write_is_restored_but_manual_change_is_kept(tmp_path, noon):
    store = Store(tmp_path / "t.db")
    feed(store, {"a": 0.5})
    store.put("curve", {"entity": CURVE, "reference": 48.6, "offset": -24.3})
    store.log_write(1, CURVE, 0.0, 24.3, "fel från förr")
    ha = FakeHA({CURVE: 24.3})
    step(store, ha, make_setup())
    assert ha.values[CURVE] == 48.6
    ha.values[CURVE] = 40.0  # ändrat i värmepumpen av användaren
    c = store.get("curve")
    c.pop("pending", None)
    store.put("curve", c)
    msg, _ = step(store, ha, make_setup())
    assert "för hand" in msg and ha.values[CURVE] == 40.0
    assert store.get("curve")["reference"] == 40.0


def test_unanswered_write_pauses_the_curve(tmp_path, noon):
    store = Store(tmp_path / "t.db")
    feed(store, {"a": 0.2})
    ha = FakeHA({CURVE: 48.6}, ignore=True)
    step(store, ha, make_setup())
    c = store.get("curve")
    c["pending"]["ts"] -= 7200
    c["last_day"] = "2026-01-01"
    store.put("curve", c)
    msg, _ = step(store, ha, make_setup())
    assert "tog inte emot" in msg and len(ha.writes) == 1


def test_level_one_restores_reference(tmp_path, noon):
    store = Store(tmp_path / "t.db")
    store.put("curve", {"entity": CURVE, "reference": 48.6, "offset": -1.0})
    store.log_write(1, CURVE, 48.1, 47.6, "test")
    ha = FakeHA({CURVE: 47.6})
    step(store, ha, make_setup(), level=Level.OFF)
    assert ha.values[CURVE] == 48.6


def test_advice_one_starved_room_does_not_raise_the_curve(tmp_path):
    store = Store(tmp_path / "t.db")
    s = make_setup(("a", "b", "c"))
    feed(store, {"a": 0.4, "b": 0.3, "c": 1.0}, {"c": 19.5})
    now = int(time.time())
    adv = advise(store, s, 0.0, now)
    assert adv.starved == ["C"] and adv.target == 0.0 and not adv.widespread
    assert advise(store, s, 3.0, now).target < 3.0  # en höjd kurva sänks tillbaka
    s.rooms[2].curve = False  # användaren räknar bort rummet
    assert advise(store, s, 0.0, now).target < 0.0


def test_advice_raises_when_most_of_the_house_is_cold(tmp_path):
    store = Store(tmp_path / "t.db")
    feed(store, {"a": 1.0, "b": 1.0, "c": 0.4}, {"a": 19.0, "b": 19.5})
    adv = advise(store, make_setup(("a", "b", "c")), 0.0, int(time.time()))
    assert adv.widespread and adv.target > 0


def test_day_offset_uses_the_reference_of_that_day(tmp_path):
    store = Store(tmp_path / "t.db")
    store.put("curve", {"entity": CURVE, "reference": 40.0, "refs": [[0, 48.6], [100_000, 40.0]]})
    store.add_samples([(f"{CURVE}:target", 50_000, 47.6), (f"{CURVE}:target", 90_000, 0.0)])
    assert day_offset(store, 40_000, 60_000) == pytest.approx(-1.0)
    assert day_offset(store, 80_000, 95_000) == pytest.approx(-1.0)  # nollan räknas inte


# --- besparingen ------------------------------------------------------------
def book(active, base=22.0, curve_deg=0.0, contract="daily", heat=None, spot=None):
    s = make_setup()
    s.price = Price(contract=contract)
    band = house_band(s, {"a": base})
    t0 = int(datetime(2026, 12, 1).timestamp())
    times = np.array([t0 + i * 900 for i in range(96)])
    t_in = np.full(96, 21.0 if active != Level.OFF else base)
    heat = np.full(96, 0.4) if heat is None else heat
    spot = np.full(96, 1.0) if spot is None else spot
    return split_day(
        MODEL, s, band, times, np.zeros(96), spot, t_in, heat, np.full(96, 0.15), active, curve_deg=curve_deg
    )


def test_no_control_means_no_saving():
    b = book(Level.OFF, curve_deg=-3.0)
    assert b.saved == pytest.approx(0) and b.cost == pytest.approx(b.cost_without)


def test_causes_add_up_to_the_saving():
    b = book(Level.ENERGY, curve_deg=-2.0)
    assert b.save_temp > 0 and b.save_curve > 0 and b.save_shift == pytest.approx(0, abs=1e-6)
    assert b.saved == pytest.approx(b.cost_without - b.cost)
    # En grad svalare av 22 vid 0 ute: k / (k·22 + m)
    share = 1 - b.kwh_heat / (b.kwh_heat + b.kwh_saved)
    assert share == pytest.approx(1 - (1 - 0.09 / (0.09 * 22 - 0.4)) * 0.95, abs=0.002)


def test_raised_curve_is_booked_as_a_cost():
    b = book(Level.ENERGY, base=21.0, curve_deg=1.5)
    assert b.save_curve < 0 and b.saved < 0


def test_shift_saves_with_quarter_price_only():
    spot = np.where(np.arange(96) < 48, 0.5, 2.0)
    heat = np.where(np.arange(96) < 48, 0.6, 0.2)
    assert book(Level.COST, 21.0, heat=heat, spot=spot, contract="quarterly").save_shift > 1
    assert book(Level.COST, 21.0, heat=heat, spot=spot).save_shift == pytest.approx(0, abs=1e-6)


def test_summary_range_contains_the_saving():
    row = dict(cost=90, cost_without=100, save_temp=6, save_curve=4, save_shift=0)
    row |= dict(kwh_saved=5, kwh_total=40, kwh_heat=25)
    s = summarize([row] * 10, 0.2)
    assert s["saved"] == 100 and s["low"] < 100 < s["high"]
    assert summarize([], 0.2)["saved"] == 0


def test_meter_check_sees_a_real_change_only():
    rng = np.random.default_rng(2)
    day = lambda t, f: (t, (20 + 2 * (14 - t)) * f + rng.normal(0, 2))  # noqa: E731
    before = [day(t, 1.0) for t in rng.uniform(-5, 10, 50)]
    same = meter_check(before, [day(t, 1.0) for t in rng.uniform(-5, 5, 20)])
    less = meter_check(before, [day(t, 0.85) for t in rng.uniform(-5, 5, 20)])
    assert same["verdict"] == "ingen säker skillnad" and less["verdict"] == "lägre"
    assert meter_check(before[:5], before) is None
