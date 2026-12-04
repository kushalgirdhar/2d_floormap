"""Configurable room classification catalog, solver, openings, zones, and style configs."""

from __future__ import annotations

import json
import re
from importlib import resources
from pathlib import Path
from typing import Any

from floorplan_gen.schema import (
    OpeningsConfig,
    RelationshipTemplatesConfig,
    RoomAliasRule,
    RoomCategory,
    RoomRuleConfig,
    RoomType,
    SolverConfig,
    StyleConfig,
    UIConfig,
    ZoneName,
    ZonesConfig,
)

def _resolve_default_rules_path() -> Path:
    repo_root = Path(__file__).resolve().parents[3] / "configs" / "default_rules.json"
    if repo_root.exists():
        return repo_root
    bundled = Path(__file__).resolve().parents[1] / "configs" / "default_rules.json"
    if bundled.exists():
        return bundled
    return Path(str(resources.files("floorplan_gen").joinpath("configs/default_rules.json")))


DEFAULT_RULES_PATH = _resolve_default_rules_path()


class RoomCatalog:
    """Single source of truth for configurable room rules, solver params, openings, and style."""

    def __init__(self, config_data: dict[str, Any]) -> None:
        self.raw_config = config_data
        walls = config_data.get("walls", {})
        dataset_cfg = config_data.get("dataset", {})

        self.external_wall_thickness: int = int(walls.get("external_wall_thickness", 18))
        self.internal_wall_thickness: int = int(walls.get("internal_wall_thickness", 9))
        self.open_edge_thickness: int = int(walls.get("open_edge_thickness", 0))
        self.open_threshold_thickness: int = int(walls.get("open_threshold_thickness", 2))

        self.openings = OpeningsConfig(**config_data.get("openings", {}))
        self.zones = ZonesConfig(**config_data.get("zones", {}))
        self.solver_config = SolverConfig(**config_data.get("solver", {}))
        self.style = StyleConfig(**config_data.get("style", {}))
        self.ui = UIConfig(**config_data.get("ui", {}))

        # Backwards-compatible convenience attributes backed by self.openings
        self.room_door_width: int = self.openings.room_door_width
        self.service_door_width: int = self.openings.service_door_width
        self.main_door_width: int = self.openings.main_door_width
        self.arch_opening_width: int = self.openings.arch_opening_width
        self.door_jamb_margin: int = self.openings.door_jamb_margin
        self.window_width: int = self.openings.window_width
        self.kitchen_window_width: int = self.openings.kitchen_window_width
        self.ventilator_width: int = self.openings.ventilator_width

        self.default_dataset_paths: list[str] = list(
            dataset_cfg.get("default_paths", ["dataset_518.json", "dataset_200_clean.json"])
        )
        self.ignored_non_room_tokens: set[str] = {
            self._normalize_text(tok) for tok in config_data.get("ignored_non_room_tokens", [])
        }
        self.aliases: list[RoomAliasRule] = [
            RoomAliasRule(**item) for item in config_data.get("aliases", [])
        ]
        self.relationship_templates = RelationshipTemplatesConfig(
            **config_data.get("relationships", {})
        )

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

    @staticmethod
    def _normalize_text(text: str) -> str:
        cleaned = text.strip().lower().replace("_", " ")
        return re.sub(r"\s+", " ", cleaned)

    def is_ignored_non_room_token(self, raw_name: str) -> bool:
        return self._normalize_text(raw_name) in self.ignored_non_room_tokens

    def resolve_room_alias(self, raw_name: str) -> tuple[RoomType, str]:
        """Resolve a user or dataset room name using config-driven aliases."""
        norm = self._normalize_text(raw_name)
        stripped = re.sub(r"\s*\d+'\s*[xX×]\s*\d+'?\s*$", "", norm).strip()
        stripped = re.sub(r"\s*\([^)]*\)\s*$", "", stripped).strip()
        stripped = re.sub(r"[-\s]+\d+$", "", stripped).strip()
        singular = (
            stripped[:-1]
            if stripped.endswith("s") and not stripped.endswith(("ots", "dress", "ss"))
            else stripped
        )

        candidates: list[str] = []
        for c in (norm, stripped, singular):
            if c and c not in candidates:
                candidates.append(c)

        for cand in candidates:
            for rule in self.aliases:
                if rule.alias == cand:
                    return rule.room_type, rule.label

        punct_candidates = [re.sub(r"[.\s]+", "", c) for c in candidates]
        for pc in punct_candidates:
            for rule in self.aliases:
                if re.sub(r"[.\s]+", "", rule.alias) == pc:
                    return rule.room_type, rule.label

        for cand in candidates:
            for rule in self.aliases:
                if len(rule.alias) <= 3:
                    if re.search(rf"(?<![a-z0-9]){re.escape(rule.alias)}(?![a-z0-9])", cand):
                        return rule.room_type, rule.label
                elif rule.alias in cand:
                    return rule.room_type, rule.label

        raise ValueError(
            f"Unrecognized room name: {raw_name!r}. Try common names like 'bedroom', 'kitchen', 'drg.room', "
            "'lobby', 'toilet', 'store', 'pooja', 'ots', 'porch', or 'staircase' (or add an alias in configs/default_rules.json)."
        )

    def resolve_default_dataset_path(self, explicit_path: Path | str | None = None) -> Path:
        """Resolve dataset path from explicit override or configured default paths."""
        if explicit_path is not None:
            return Path(explicit_path)
        for rel in self.default_dataset_paths:
            p = Path(rel)
            if p.exists():
                return p
        return Path(self.default_dataset_paths[0])

    def door_tag_for_width(self, door_width: int) -> str:
        for rule in self.openings.door_tags:
            if rule.max_width is None or door_width <= rule.max_width:
                return rule.tag
        return "D1"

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
