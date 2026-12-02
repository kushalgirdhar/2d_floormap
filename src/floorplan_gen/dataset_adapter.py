"""Adapter to translate entries from dataset_200_clean.json into PlotSpec."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from floorplan_gen.schema import Orientation, PlotSpec, RoomRequirement, RoomType
from floorplan_gen.units import parse_dimension_pair


def _classify_room_key(raw_key: str) -> tuple[RoomType, str]:
    k = raw_key.lower()
    if "bedroom" in k or "bed room" in k:
        label = "M.BEDROOM" if "master" in k else "BED ROOM"
        return RoomType.BEDROOM, label
    if "kitchen" in k:
        return RoomType.KITCHEN, "KITCHEN"
    if "drawing" in k:
        return RoomType.DRAWING_ROOM, "DRG.ROOM"
    if "living" in k:
        return RoomType.LIVING_ROOM, "LIVING ROOM"
    if "hall" in k:
        return RoomType.LOBBY, "HALL"
    if "lobby" in k:
        return RoomType.LOBBY, "LOBBY"
    if "dining" in k:
        return RoomType.DINING_ROOM, "DINING"
    if "toilet" in k:
        return RoomType.TOILET, "TOILET"
    if "bath" in k:
        return RoomType.BATHROOM, "BATH"
    if "store" in k:
        return RoomType.STORE, "STORE"
    if "puja" in k or "pooja" in k:
        return RoomType.PUJA, "POOJA"
    if "ward" in k:
        return RoomType.WARDROBE, "WARDROBE"
    if "ots" in k or "open to sky" in k:
        return RoomType.OTS, "O.T.S."
    if "porch" in k or "portico" in k:
        return RoomType.PORCH, "PORCH"
    if "verandha" in k or "verandah" in k:
        return RoomType.VERANDAH, "VERANDHA"
    if "utility" in k:
        return RoomType.UTILITY, "UTILITY"
    if "balcony" in k:
        return RoomType.BALCONY, "BALCONY"
    if "stair" in k:
        return RoomType.STAIRCASE, "STAIRCASE"
    return RoomType.LOBBY, raw_key.upper()


def _parse_orientation(raw: str | None) -> Orientation | None:
    if not raw:
        return None
    low = raw.lower()
    for ori in Orientation:
        if ori.value in low:
            return ori
    return None


def entry_to_plot_spec(
    entry: dict[str, Any],
    allow_dimension_flex: bool = False,
    include_staircase_if_captioned: bool = True,
) -> PlotSpec:
    """Convert a dataset_200_clean.json dictionary entry into a PlotSpec."""
    plot_w, plot_l = parse_dimension_pair(entry["plot_dimensions"])
    rooms: list[RoomRequirement] = []

    raw_dims: dict[str, str | None] = entry.get("room_dimensions") or {}
    for raw_name, dim_str in raw_dims.items():
        rtype, label = _classify_room_key(raw_name)
        slug = re.sub(r"[^a-z0-9]+", "_", raw_name.lower()).strip("_")

        tw: int | None = None
        tl: int | None = None
        if dim_str:
            tw, tl = parse_dimension_pair(dim_str)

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
            rooms.append(
                RoomRequirement(
                    id="staircase",
                    type=RoomType.STAIRCASE,
                    label="STAIRCASE",
                    allow_dimension_flex=True,
                )
            )

    orientation = _parse_orientation(entry.get("orientation"))
    title = f"{orientation.value.upper()} FACING HOUSE" if orientation else None

    return PlotSpec(
        id=entry["id"],
        width=plot_w,
        length=plot_l,
        orientation=orientation,
        floor=entry.get("floor") or "ground floor",
        rooms=rooms,
        title=title,
    )


def load_entry_by_id(
    entry_id: str,
    dataset_path: Path | str = Path("dataset_200_clean.json"),
    allow_dimension_flex: bool = False,
) -> PlotSpec:
    with Path(dataset_path).open("r", encoding="utf-8") as f:
        data = json.load(f)
    for item in data:
        if item.get("id") == entry_id or entry_id in str(item.get("id")):
            return entry_to_plot_spec(item, allow_dimension_flex=allow_dimension_flex)
    raise KeyError(f"Dataset entry {entry_id!r} not found in {dataset_path}")
