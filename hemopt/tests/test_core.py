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
