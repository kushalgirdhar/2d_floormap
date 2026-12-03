"""Tests for plot dimension + room name input parsing and end-to-end generation."""

from pathlib import Path

import pytest

from floorplan_gen.exporter import FloorPlanPipeline
from floorplan_gen.input_parser import build_spec_from_prompt, parse_plot_dimensions, parse_room_names
from floorplan_gen.schema import PlotSide, RoomType
from floorplan_gen.units import feet_to_units


def test_parse_plot_and_room_names():
    assert parse_plot_dimensions("25x50") == (feet_to_units(25), feet_to_units(50))
    assert parse_plot_dimensions("30'-0\" x 40'-0\"") == (feet_to_units(30), feet_to_units(40))

    rooms = parse_room_names("2 bedrooms, kitchen, drawing room, lobby, 2 toilets, store, ots, staircase, porch")
    assert len(rooms) == 11
    assert [r.type for r in rooms].count(RoomType.BEDROOM) == 2
    assert [r.type for r in rooms].count(RoomType.TOILET) == 2
    assert all(r.target_width is None and r.target_length is None for r in rooms)

    with pytest.raises(ValueError):
        parse_room_names("unknown_space_xyz")


def test_generate_from_plot_and_room_names_only(tmp_path: Path):
    spec = build_spec_from_prompt(
        plot_dimensions="25x50",
        rooms_text="2 bedrooms, kitchen, drawing room, lobby, 2 toilets, store, ots, staircase, porch",
        spec_id="prompt_25x50",
    )
    assert spec.open_sides == [PlotSide.FRONT]
    pipeline = FloorPlanPipeline(timeout_seconds=12.0)
    result = pipeline.run(spec)
    assert len(result.layout.rooms) == 11

    paths = pipeline.export_all(result, out_dir=tmp_path, stem="prompt_25x50")
    assert paths["png"].exists()
    assert paths["svg"].exists()
