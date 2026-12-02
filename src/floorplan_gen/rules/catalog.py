"""Configurable room classification catalog (enclosed, open, circulation)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from floorplan_gen.schema import RoomCategory, RoomRuleConfig, RoomType, ZoneName

DEFAULT_RULES_PATH = Path(__file__).resolve().parents[3] / "configs" / "default_rules.json"


class RoomCatalog:
    """Loads and exposes configurable room properties and wall/opening defaults."""

    def __init__(self, config_data: dict[str, Any]) -> None:
        self.raw_config = config_data
        walls = config_data.get("walls", {})
        openings = config_data.get("openings", {})

        self.external_wall_thickness: int = int(walls.get("external_wall_thickness", 18))
        self.internal_wall_thickness: int = int(walls.get("internal_wall_thickness", 9))
        self.open_edge_thickness: int = int(walls.get("open_edge_thickness", 0))

        self.room_door_width: int = int(openings.get("room_door_width", 72))
        self.service_door_width: int = int(openings.get("service_door_width", 60))
        self.main_door_width: int = int(openings.get("main_door_width", 84))
        self.arch_opening_width: int = int(openings.get("arch_opening_width", 120))
        self.door_jamb_margin: int = int(openings.get("door_jamb_margin", 6))
        self.window_width: int = int(openings.get("window_width", 96))
        self.kitchen_window_width: int = int(openings.get("kitchen_window_width", 72))
        self.ventilator_width: int = int(openings.get("ventilator_width", 48))

        self._rooms: dict[RoomType, RoomRuleConfig] = {}
        for key, spec in config_data.get("rooms", {}).items():
            room_type = RoomType(key)
            self._rooms[room_type] = RoomRuleConfig(**spec)

    @classmethod
    def from_file(cls, path: Path | str = DEFAULT_RULES_PATH) -> "RoomCatalog":
        with Path(path).open("r", encoding="utf-8") as f:
            return cls(json.load(f))

    @classmethod
    def with_overrides(
        cls,
        room_overrides: dict[str, dict[str, Any]] | None = None,
        base_path: Path | str = DEFAULT_RULES_PATH,
    ) -> "RoomCatalog":
        with Path(base_path).open("r", encoding="utf-8") as f:
            data = json.load(f)
        if room_overrides:
            for rtype, patch in room_overrides.items():
                data.setdefault("rooms", {}).setdefault(rtype, {}).update(patch)
        return cls(data)

    def get(self, room_type: RoomType) -> RoomRuleConfig:
        if room_type not in self._rooms:
            raise KeyError(f"RoomType {room_type.value!r} not configured in RoomCatalog.")
        return self._rooms[room_type]

    def category_of(self, room_type: RoomType) -> RoomCategory:
        return self.get(room_type).category

    def rooms_in_category(self, category: RoomCategory) -> list[RoomType]:
        return [rt for rt, cfg in self._rooms.items() if cfg.category == category]

    def ventilation_provider_types(self) -> set[RoomType]:
        return {rt for rt, cfg in self._rooms.items() if cfg.provides_ventilation}

    def preferred_zones_for(self, room_type: RoomType) -> list[ZoneName]:
        return list(self.get(room_type).preferred_zones)
