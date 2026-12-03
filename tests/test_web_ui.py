"""Tests for the Web UI generation, config, multi-plan cache, and export handlers."""

from floorplan_gen.web_ui import _HTML_PAGE, export_plan_bytes, generate_plan_payload, get_ui_config_payload


def test_ui_generate_prompt_and_export_isolation():
    assert "titleInput" not in _HTML_PAGE
    assert "Plan Title" not in _HTML_PAGE
    cfg = get_ui_config_payload()
    assert cfg["ok"] is True
    assert len(cfg["prompt_presets"]) >= 1

    status_a, data_a = generate_plan_payload(
        {
            "mode": "prompt",
            "plot": "25x45",
            "rooms": "2 bedrooms, kitchen, lobby, 2 toilets, porch, ots, staircase",
            "open_sides": ["front"],
            "title": "PLAN ALPHA",
            "show_tags": True,
        }
    )
    assert status_a == 200
    assert data_a["ok"] is True
    assert data_a["open_sides"] == ["front"]
    assert "<svg" in data_a["svg"]
    assert len(data_a["rooms"]) == 9
    plan_a_id = data_a["plan_id"]

    # Generate a second plan; exporting plan A by ID must still return PLAN ALPHA
    status_b, data_b = generate_plan_payload(
        {
            "mode": "prompt",
            "plot": "30x40",
            "rooms": "bedroom, kitchen, lobby, toilet, porch",
            "open_sides": ["front", "rear"],
            "title": "PLAN BETA",
        }
    )
    assert status_b == 200
    assert data_b["plan_id"] != plan_a_id

    svg_a, _, _ = export_plan_bytes(plan_a_id, "svg")
    assert b"PLAN ALPHA" in svg_a
    assert b"PLAN BETA" not in svg_a

    for fmt, prefix in (("svg", b"<svg"), ("png", b"\x89PNG"), ("pdf", b"%PDF"), ("dxf", b"0\nSECTION")):
        raw, mime, fname = export_plan_bytes(plan_a_id, fmt)
        assert len(raw) > 100
        assert fname.endswith(f".{fmt}")
        if fmt != "svg":
            assert raw.startswith(prefix) or prefix in raw[:32]
        else:
            assert b"<svg" in raw


def test_ui_returns_validation_error_for_empty_input():
    status, data = generate_plan_payload({"mode": "prompt", "plot": "", "rooms": ""})
    assert status == 400
    assert data["ok"] is False


def test_ui_solves_front_only_without_blocking_on_windows():
    status_25x50, data_25x50 = generate_plan_payload(
        {
            "mode": "prompt",
            "plot": "25x50",
            "rooms": "2 bedroom, kitchen, toilet, lobby, pooja, staircase, store, porch",
            "open_sides": ["front"],
        }
    )
    assert status_25x50 == 200
    assert data_25x50["ok"] is True
    assert "<svg" in data_25x50["svg"]

    status_25x30, data_25x30 = generate_plan_payload(
        {
            "mode": "prompt",
            "plot": "25x30",
            "rooms": "bedrooms, kitchen,, toilet, staircase, porch, store",
            "open_sides": ["front"],
        }
    )
    assert status_25x30 == 200
    assert data_25x30["ok"] is True
    assert "<svg" in data_25x30["svg"]

    status_40x80, data_40x80 = generate_plan_payload(
        {
            "mode": "prompt",
            "plot": "40x80",
            "rooms": "3 bedroom, kitchen, lobby, 2 toilet, porch, pooja, staircase, bath, pooja, hall, verandah, store",
            "open_sides": ["front"],
        }
    )
    assert status_40x80 == 200
    assert data_40x80["ok"] is True
    assert "<svg" in data_40x80["svg"]
    assert "HALL" in data_40x80["svg"]
