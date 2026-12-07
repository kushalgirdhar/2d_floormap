"""Unit tests for dataset_adapter, dirty-entry handling, and config-driven aliases."""

import pytest

from floorplan_gen.dataset_adapter import entry_to_plot_spec, load_entry_by_id, load_usable_entries
from floorplan_gen.input_parser import parse_room_names
from floorplan_gen.rules.catalog import RoomCatalog
from floorplan_gen.schema import RoomType


def test_missing_plot_dimensions_raises_clean_value_error():
    entry = {
        "id": "broken_plot",
        "plot_dimensions": None,
        "room_dimensions": {"Lobby": "10'-0\" x 12'-0\""},
    }
    with pytest.raises(ValueError, match="broken_plot.*plot_dimensions"):
        entry_to_plot_spec(entry)


def test_partial_null_and_zero_dimensions_become_none():
    entry = {
        "id": "partial_dims",
        "plot_dimensions": "30'-0\" x 40'-0\"",
        "room_dimensions": {
            "Staircase": "10'-0\" x null",
            "Toilet-2": "0'-0\" x 4'-0\"",
        },
    }
    spec = entry_to_plot_spec(entry)
    by_id = {r.id: r for r in spec.rooms}
    assert by_id["staircase"].target_width == 240
    assert by_id["staircase"].target_length is None
    assert by_id["staircase"].allow_dimension_flex is True

    assert by_id["toilet_2"].target_width is None
    assert by_id["toilet_2"].target_length == 96
    assert by_id["toilet_2"].allow_dimension_flex is True


def test_duplicate_slugified_room_ids_are_deduplicated():
    entry = {
        "id": "dup_slugs",
        "plot_dimensions": "30'-0\" x 60'-0\"",
        "room_dimensions": {
            "Toilet": "4'-9\" x 5'-5\"",
            "Toilet-1": "6'-2\" x 6'-2\"",
        },
    }
    spec = entry_to_plot_spec(entry)
    ids = [r.id for r in spec.rooms]
    assert ids == ["toilet", "toilet_1"]
    assert all(r.type == RoomType.TOILET for r in spec.rooms)


def test_config_driven_aliases_shared_across_dataset_and_prompt():
    entry = {
        "id": "alias_test",
        "plot_dimensions": "30'-0\" x 50'-0\"",
        "room_dimensions": {
            "Bed Room": "10'-0\" x 11'-0\"",
            "Porch": "10'-0\" x 12'-0\"",
            "Kitchen": "7'-0\" x 9'-0\"",
            "Living Room": "11'-0\" x 12'-0\"",
            "Dinning Room": "9'-0\" x 10'-0\"",
            "Store Room": "5'-0\" x 6'-0\"",
            "Toilet": "4'-0\" x 6'-0\"",
            "Puja Room": "4'-0\" x 4'-0\"",
            "O.T.S.": "6'-0\" x 5'-0\"",
            "Lobby": "10'-0\" x 12'-0\"",
            "Staris": "7'-0\" x 10'-0\"",
            "Main Gate": "8'-0\" x 1'-0\"",  # ignored CAD tag
            "D2": "3'-0\" x 1'-0\"",         # ignored CAD tag
        },
    }
    spec = entry_to_plot_spec(entry)
    type_by_id = {r.id: r.type for r in spec.rooms}
    assert type_by_id["bed_room"] == RoomType.BEDROOM
    assert type_by_id["porch"] == RoomType.PORCH
    assert type_by_id["kitchen"] == RoomType.KITCHEN
    assert type_by_id["living_room"] == RoomType.LIVING_ROOM
    assert type_by_id["dinning_room"] == RoomType.DINING_ROOM
    assert type_by_id["store_room"] == RoomType.STORE
    assert type_by_id["toilet"] == RoomType.TOILET
    assert type_by_id["puja_room"] == RoomType.PUJA
    assert type_by_id["o_t_s"] == RoomType.OTS
    assert type_by_id["lobby"] == RoomType.LOBBY
    assert type_by_id["staris"] == RoomType.STAIRCASE
    assert "main_gate" not in type_by_id
    assert "d2" not in type_by_id

    prompt_rooms = parse_room_names(
        "bedroom, porch, kitchen, living room, dinning room, store, toilet, pooja, ots, lobby, staris"
    )
    assert [r.type for r in prompt_rooms] == [
        RoomType.BEDROOM,
        RoomType.PORCH,
        RoomType.KITCHEN,
        RoomType.LIVING_ROOM,
        RoomType.DINING_ROOM,
        RoomType.STORE,
        RoomType.TOILET,
        RoomType.PUJA,
        RoomType.OTS,
        RoomType.LOBBY,
        RoomType.STAIRCASE,
    ]


def test_removed_room_types_and_aliases_are_rejected():
    for removed in ("drawing room", "hall", "master bedroom", "bath", "wc", "verandah", "balcony", "study", "lawn"):
        with pytest.raises(ValueError, match="Unrecognized room name"):
            parse_room_names(removed)


def test_unknown_room_name_raises_instead_of_falling_back_to_lobby():
    entry = {
        "id": "unknown_key",
        "plot_dimensions": "25'-0\" x 50'-0\"",
        "room_dimensions": {"CompletelyFakeSpace": "10'-0\" x 10'-0\""},
    }
    with pytest.raises(ValueError, match="Unrecognized room name"):
        entry_to_plot_spec(entry)


def test_default_dataset_discovery_resolves_dataset_518():
    resolved = RoomCatalog.from_file().resolve_default_dataset_path()
    assert resolved.name == "dataset_518.json"
    spec = load_entry_by_id("floorplan_000010", allow_dimension_flex=True)
    assert spec.id == "floorplan_000010"


def test_rejected_entries_are_blocked_and_excluded_from_usable():
    rejected = {
        "id": "floorplan_000692",
        "plot_dimensions": None,
        "status": "rejected",
        "rejection_stage": "parse",
        "rejection_issues": [{"code": "MISSING_PLOT_DIMENSIONS", "message": "Missing plot"}],
    }
    with pytest.raises(ValueError, match="labeled 'rejected'"):
        entry_to_plot_spec(rejected)

    usable = load_usable_entries()
    assert len(usable) == 315
    assert all(item.get("status") != "rejected" for item in usable)
