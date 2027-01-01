"""The options of the app."""

import dataclasses
import json
import os
import pathlib
import zoneinfo
from typing import Any

from .reconstruct import Habits


@dataclasses.dataclass(frozen=True, slots=True)
class Options:
    db_host: str
    db_port: int
    db_name: str
    db_user: str
    db_password: str = dataclasses.field(repr=False)
    readers: tuple[str, ...]
    car_entity: str
    trips_entity: str
    statistics_entity: str
    tracker_entity: str
    charger_energy_entity: str | None
    points_per_kwh: float
    habits: Habits
    tz: zoneinfo.ZoneInfo

    @classmethod
    def load(cls, path: pathlib.Path = pathlib.Path("/data/options.json")) -> Options:
        return cls.parse(json.loads(path.read_text(encoding="utf-8")))

    @classmethod
    def parse(cls, raw: dict[str, Any]) -> Options:
        return cls(
            db_host=raw["db_host"],
            db_port=raw["db_port"],
            db_name=raw["db_name"],
            db_user=raw["db_user"],
            db_password=raw["db_password"],
            readers=tuple(raw["readers"]),
            car_entity=raw["car_entity"],
            trips_entity=raw["trips_entity"],
            statistics_entity=raw["statistics_entity"],
            tracker_entity=raw["tracker_entity"],
            charger_energy_entity=raw.get("charger_energy_entity") or None,
            points_per_kwh=raw["points_per_kwh"],
            habits=Habits(raw["trip_minutes"], raw["trip_minutes_per_km"]),
            # The Supervisor gives every app the time zone of Home Assistant.
            tz=zoneinfo.ZoneInfo(raw.get("time_zone") or os.environ.get("TZ") or "UTC"),
        )
