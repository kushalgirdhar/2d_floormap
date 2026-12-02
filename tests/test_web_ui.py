"""Tests for the Web UI generation and export handlers."""

from floorplan_gen.web_ui import export_latest_bytes, generate_plan_payload


def test_ui_generate_prompt_and_export():
    status, data = generate_plan_payload(
        {
            "mode": "prompt",
            "plot": "25x45",
            "rooms": "2 bedrooms, kitchen, lobby, 2 toilets, porch, staircase",
            "orientation": "north",
            "show_tags": True,
        }
    )
    assert status == 200
    assert data["ok"] is True
    assert "<svg" in data["svg"]
    assert len(data["rooms"]) == 8

    for fmt, prefix in (("svg", b"<svg"), ("png", b"\x89PNG"), ("pdf", b"%PDF"), ("dxf", b"0\nSECTION")):
        raw, mime, fname = export_latest_bytes(fmt)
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
