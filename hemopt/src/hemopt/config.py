"""Inställningar för ett hushåll.

Allt som användaren ställer in sparas som JSON i databasens settings-tabell
under nyckeln ``setup``. Inga YAML-filer behövs.
"""

from __future__ import annotations

import json
import logging
import os
from enum import IntEnum
from pathlib import Path

from pydantic import BaseModel, Field

_LOGGER = logging.getLogger(__name__)


class Level(IntEnum):
    """De tre styrnivåerna."""

    OFF = 1  # Ingen styrning
    ENERGY = 2  # Förbrukningsoptimering: minst kWh
    COST = 3  # Totalkostnadsoptimering: lägst kostnad med kvarts-/spotpris


LEVEL_NAMES = {
    Level.OFF: "Ingen styrning",
    Level.ENERGY: "Spara energi",
    Level.COST: "Spara pengar",
}

# Hur mycket ett rum får avvika från önskad temperatur (°C).
FLEX_STEPS = {0: 0.0, 1: 0.5, 2: 1.0}
FLEX_NAMES = {0: "Ingen", 1: "Lite", 2: "Mer"}


class Room(BaseModel):
    key: str
    name: str
    climate_entity: str
    temperature_entity: str | None = None  # annars används termostatens egen givare
    target: float = 21.0  # önskad temperatur
    flex: int = 1  # 0 ingen, 1 lite, 2 mer
    weight: float = 1.0  # hur stor del av husets värme rummet tar
    enabled: bool = True
    curve: bool = True  # räknas rummet med när värmekurvan ställs in?

    @property
    def flex_c(self) -> float:
        return FLEX_STEPS.get(self.flex, 0.5)

    @property
    def band(self) -> tuple[float, float]:
        return self.target - self.flex_c, self.target + self.flex_c


class Price(BaseModel):
    area: str = "SE3"
    contract: str = "daily"  # daily | hourly | quarterly
    # Allt som läggs på spotpriset per kWh: påslag, elcertifikat, energiskatt,
    # överföring och moms. Öre/kWh inkl. moms.
    adders_ore: float = 107.0
    vat: float = 0.25


EXT_FUNCTIONS = {"none": "Används inte", "dhw": "Blockerar varmvatten", "heat": "Blockerar värme"}


class ExtPort(BaseModel):
    """En extern ingång på värmepumpen. ``function`` ska motsvara det som är
    inställt i värmepumpen."""

    entity: str
    name: str = ""
    function: str = "none"  # none | dhw | heat


class HeatPump(BaseModel):
    # Kumulativa elmätare (kWh) för värmepumpens uppvärmning respektive
    # varmvatten. Saknas de uppskattas värmen ur husets totala förbrukning.
    heating_kwh_entities: list[str] = Field(default_factory=list)
    hot_water_kwh_entities: list[str] = Field(default_factory=list)
    # Levererad värme (kWh), för att räkna COP. Frivilligt.
    heat_out_kwh_entities: list[str] = Field(default_factory=list)
    hot_water_out_kwh_entities: list[str] = Field(default_factory=list)
    max_kw: float = 3.2  # högsta eleffekt till värme
    # Värmekurvans finjustering (climate/number). Höjs/sänks i små steg.
    curve_entity: str | None = None
    # Framledningens börvärde (bara läsning): visar om kurvjusteringen verkar.
    forward_setpoint_entity: str | None = None
    curve_max_step: float = 0.5
    curve_max_total: float = 3.0
    hot_water_temp_entity: str | None = None  # varmvattnets toppgivare, för tips
    # Tillsatsens (elpatronens) status, bara läsning: värmepauser kortas om
    # tillsatsen går in efter dem.
    aux_entity: str | None = None
    ext_ports: list[ExtPort] = Field(default_factory=list)

    def ext(self, function: str) -> list[ExtPort]:
        return [p for p in self.ext_ports if p.function == function]


class Setup(BaseModel):
    version: int = 1
    done: bool = False
    total_power_entity: str | None = None
    outdoor_entity: str | None = None
    weather_entity: str | None = None
    price: Price = Field(default_factory=Price)
    heat_pump: HeatPump = Field(default_factory=HeatPump)
    rooms: list[Room] = Field(default_factory=list)

    def room(self, key: str) -> Room | None:
        return next((r for r in self.rooms if r.key == key), None)

    @property
    def active_rooms(self) -> list[Room]:
        return [r for r in self.rooms if r.enabled]

    def missing(self) -> list[str]:
        """Det som måste vara ifyllt för att hemopt ska kunna räkna."""
        out = []
        if not self.total_power_entity:
            out.append("elmätare")
        if not (self.outdoor_entity or self.weather_entity):
            out.append("utetemperatur")
        if not self.active_rooms:
            out.append("rum")
        return out


class Runtime(BaseModel):
    """Miljö: var data ligger och hur Home Assistant nås."""

    data_dir: Path
    ha_url: str
    ha_token: str
    addon: bool

    @classmethod
    def from_env(cls) -> Runtime:
        supervisor = os.environ.get("SUPERVISOR_TOKEN", "")
        s6 = Path("/run/s6/container_environment/SUPERVISOR_TOKEN")
        if not supervisor and s6.exists():
            supervisor = s6.read_text().strip()
        if supervisor:
            url, token = "http://supervisor/core", supervisor
        else:
            url = os.environ.get("HEMOPT_HA_URL", "http://homeassistant.local:8123")
            token = os.environ.get("HEMOPT_HA_TOKEN", os.environ.get("HOMEASSISTANT_TOKEN", ""))
        return cls(
            data_dir=Path(os.environ.get("HEMOPT_DATA", "./data")),
            ha_url=url.rstrip("/"),
            ha_token=token,
            addon=bool(supervisor),
        )


def migrate_profile(path: Path, manual_setpoints: dict[str, float] | None) -> Setup | None:
    """Läs en hemopt 0.x-profil (profile.json) och gör om den till en Setup.

    Rummens tidigare prioritet blir flexibilitet: 1 (håll) blir Ingen,
    2 (normal) blir Lite och 3 (flexibel) blir Mer.
    """
    if not path.exists():
        return None
    try:
        old = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        _LOGGER.warning("kunde inte läsa gammal profil: %s", exc)
        return None
    manual = manual_setpoints or {}
    rooms = []
    for r in old.get("rooms", []):
        if not r.get("climate_entity"):
            continue
        lo, hi = r.get("comfort_min", 20.5), r.get("comfort_max", 21.5)
        target = manual.get(r["key"], round((lo + hi) / 2 * 2) / 2)
        rooms.append(
            Room(
                key=r["key"],
                name=r.get("name", r["key"]).replace("Entre", "Entré").replace("Tvattstuga", "Tvättstuga"),
                climate_entity=r["climate_entity"],
                temperature_entity=r.get("temperature_entity"),
                target=float(target),
                flex={1: 0, 2: 1, 3: 2}.get(int(r.get("priority", 2)), 1),
                weight=float(r.get("heat_share", 1.0)),
            )
        )
    site, ep = old.get("site", {}), old.get("energy_price", {})
    hp, hc = old.get("heat_pump", {}), old.get("heat_curve", {})
    adders_ex_vat = sum(
        float(ep.get(k) or 0)
        for k in (
            "supplier_markup_ore",
            "certificate_ore",
            "balancing_ore",
            "energy_tax_ore",
            "transfer_fee_normal_ore",
        )
    )
    vat = float(ep.get("vat_rate", 0.25))
    return Setup(
        done=bool(rooms) and bool(old.get("base_load", {}).get("total_power_entity")),
        total_power_entity=old.get("base_load", {}).get("total_power_entity"),
        outdoor_entity=hp.get("outdoor_entity"),
        weather_entity=site.get("weather_entity"),
        price=Price(
            area=site.get("price_area", "SE3"),
            contract=ep.get("contract", "daily"),
            adders_ore=round(adders_ex_vat * (1 + vat), 1) if adders_ex_vat else 107.0,
            vat=vat,
        ),
        heat_pump=HeatPump(
            max_kw=float(hp.get("max_electrical_kw", 3.2)),
            curve_entity=hc.get("fine_entity"),
            hot_water_temp_entity=old.get("hot_water", {}).get("top_temperature_entity"),
        ),
        rooms=rooms,
    )
