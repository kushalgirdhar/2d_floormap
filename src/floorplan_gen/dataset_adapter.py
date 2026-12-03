"""Adapter to translate JSON dataset entries into validated PlotSpec models."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from floorplan_gen.rules.catalog import RoomCatalog
from floorplan_gen.schema import PlotSide, PlotSpec, RoomRequirement, RoomType
from floorplan_gen.units import parse_dimension_pair, parse_imperial


def _parse_partial_dimension_pair(dim_str: str) -> tuple[int | None, int | None]:
    """Parse 'W x L' where either side may be 'null' or zero (treated as None)."""
    parts = re.split(r"\s*[xX×]\s*", dim_str.strip(), maxsplit=1)
    if len(parts) != 2:
        raise ValueError(f"Expected 'W x L' dimension pair, got: {dim_str!r}")

    parsed: list[int | None] = []
    for part in parts:
        token = part.strip()
        if not token or token.lower() in {"null", "none", "na", "n/a", "-"}:
            parsed.append(None)
            continue
        val = parse_imperial(token)
        parsed.append(val if val > 0 else None)
    return parsed[0], parsed[1]


def entry_to_plot_spec(
    entry: dict[str, Any],
    allow_dimension_flex: bool = False,
    include_staircase_if_captioned: bool = True,
    catalog: RoomCatalog | None = None,
    skip_unknown_rooms: bool = False,
    open_sides: list[PlotSide | str] | None = None,
) -> PlotSpec:
    """Convert a dataset JSON dictionary entry into a validated PlotSpec."""
    active_catalog = catalog or RoomCatalog.from_file()
    entry_id = str(entry.get("id") or "unknown")

    if entry.get("status") == "rejected":
        stage = entry.get("rejection_stage", "unknown")
        reasons = "; ".join(
            f"[{i.get('code', 'ERR')}] {i.get('message', '')}"
            for i in (entry.get("rejection_issues") or [])
        )
        raise ValueError(
            f"Entry {entry_id!r} is labeled 'rejected' (stage={stage}) and cannot be used: {reasons}"
        )

    raw_plot = entry.get("plot_dimensions")
    if not raw_plot or not isinstance(raw_plot, str) or not raw_plot.strip():
        raise ValueError(f"Entry {entry_id!r} is missing valid 'plot_dimensions'.")
    plot_w, plot_l = parse_dimension_pair(raw_plot)

    rooms: list[RoomRequirement] = []
    used_ids: dict[str, int] = {}

    raw_dims: dict[str, str | None] = entry.get("room_dimensions") or {}
    for raw_name, dim_str in raw_dims.items():
        if active_catalog.is_ignored_non_room_token(raw_name):
            continue

        try:
            rtype, label = active_catalog.resolve_room_alias(raw_name)
        except ValueError:
            if skip_unknown_rooms:
                continue
            raise

        base_slug = re.sub(r"[^a-z0-9]+", "_", raw_name.lower()).strip("_") or rtype.value
        if base_slug in used_ids:
            used_ids[base_slug] += 1
            slug = f"{base_slug}_{used_ids[base_slug]}"
        else:
            used_ids[base_slug] = 1
            slug = base_slug

        tw: int | None = None
        tl: int | None = None
        if dim_str and isinstance(dim_str, str) and dim_str.strip():
            tw, tl = _parse_partial_dimension_pair(dim_str)

        rooms.append(
            RoomRequirement(
                id=slug,
                type=rtype,
                label=label,
                target_width=tw,
                target_length=tl,
                allow_dimension_flex=allow_dimension_flex or (tw is None or tl is None),
            )
        )

    caption = (entry.get("caption") or "").lower()
    if include_staircase_if_captioned and "staircase" in caption:
        if not any(r.type == RoomType.STAIRCASE for r in rooms):
            stair_id = "staircase"
            if stair_id in used_ids:
                used_ids[stair_id] += 1
                stair_id = f"staircase_{used_ids[stair_id]}"
            rooms.append(
                RoomRequirement(
                    id=stair_id,
                    type=RoomType.STAIRCASE,
                    label="STAIRCASE",
                    allow_dimension_flex=True,
                )
            )

    sides = (
        [s if isinstance(s, PlotSide) else PlotSide(s.lower()) for s in open_sides]
        if open_sides is not None
        else [PlotSide.FRONT]
    )

    return PlotSpec(
        id=entry_id,
        width=plot_w,
        length=plot_l,
        open_sides=sides,
        floor=entry.get("floor") or "ground floor",
        rooms=rooms,
    )


def load_entry_by_id(
    entry_id: str,
    dataset_path: Path | str | None = None,
    allow_dimension_flex: bool = False,
    catalog: RoomCatalog | None = None,
    skip_unknown_rooms: bool = False,
    open_sides: list[PlotSide | str] | None = None,
) -> PlotSpec:
    active_catalog = catalog or RoomCatalog.from_file()
    resolved_path = active_catalog.resolve_default_dataset_path(dataset_path)
    with resolved_path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    for item in data:
        if item.get("id") == entry_id or entry_id in str(item.get("id")):
            return entry_to_plot_spec(
                item,
                allow_dimension_flex=allow_dimension_flex,
                catalog=active_catalog,
                skip_unknown_rooms=skip_unknown_rooms,
                open_sides=open_sides,
            )
    raise KeyError(f"Dataset entry {entry_id!r} not found in {resolved_path}")


def load_usable_entries(
    dataset_path: Path | str | None = None,
    catalog: RoomCatalog | None = None,
) -> list[dict[str, Any]]:
    """Load dataset JSON entries excluding those labeled status='rejected'."""
    active_catalog = catalog or RoomCatalog.from_file()
    resolved_path = active_catalog.resolve_default_dataset_path(dataset_path)
    with resolved_path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    return [item for item in data if item.get("status") != "rejected"]
