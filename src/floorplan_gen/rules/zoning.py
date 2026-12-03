"""Configurable building zone mappings for top-left (0, 0) Y-down coordinates."""

from __future__ import annotations

from floorplan_gen.schema import ZoneName, ZonesConfig

ZoneConfig = ZonesConfig


def evaluate_zone_bounds(
    zone: ZoneName,
    plot_length: int,
    config: ZonesConfig | None = None,
) -> tuple[int, int]:
    """Return inclusive (min_y, max_y) in integer half-inch units for a zone."""
    cfg = config or ZonesConfig()
    band_map = {
        ZoneName.REAR: cfg.rear_band,
        ZoneName.CENTRAL: cfg.central_band,
        ZoneName.FRONT: cfg.front_band,
        ZoneName.PRIVATE: cfg.private_band,
        ZoneName.PUBLIC: cfg.public_band,
        ZoneName.SERVICE: cfg.service_band,
    }
    low_f, high_f = band_map[zone]
    return int(round(low_f * plot_length)), int(round(high_f * plot_length))
