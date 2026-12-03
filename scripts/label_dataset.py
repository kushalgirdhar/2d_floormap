"""Audit dataset JSON through Stages 1-3 and label invalid entries without deleting them."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any

from floorplan_gen.dataset_adapter import entry_to_plot_spec
from floorplan_gen.rules import ArchitecturalRulesEngine, RoomCatalog
from floorplan_gen.topology import TopologyBuilder


def _parse_error_code(msg: str) -> str:
    if "plot_dimensions" in msg:
        return "MISSING_PLOT_DIMENSIONS"
    if "Unrecognized room name" in msg:
        return "UNRECOGNIZED_ROOM_NAME"
    return "PARSE_ERROR"


def label_dataset_entries(
    entries: list[dict[str, Any]],
    rules_engine: ArchitecturalRulesEngine | None = None,
) -> tuple[list[dict[str, Any]], Counter[str]]:
    """Return updated entries list (all entries preserved) and status summary counts."""
    engine = rules_engine or ArchitecturalRulesEngine()
    topo_builder = TopologyBuilder(engine)
    counts: Counter[str] = Counter()
    updated: list[dict[str, Any]] = []

    for raw in entries:
        item = dict(raw)
        # Re-evaluate cleanly from raw fields so labeling is idempotent
        item.pop("status", None)
        item.pop("rejection_stage", None)
        item.pop("rejection_issues", None)

        try:
            spec = entry_to_plot_spec(item, allow_dimension_flex=True, catalog=engine.catalog)
        except Exception as exc:
            msg = str(exc)
            item["status"] = "rejected"
            item["rejection_stage"] = "parse"
            item["rejection_issues"] = [{"code": _parse_error_code(msg), "message": msg}]
            counts["rejected_parse"] += 1
            updated.append(item)
            continue

        rules_report = engine.validate_input_spec(spec)
        if not rules_report.is_valid:
            item["status"] = "rejected"
            item["rejection_stage"] = "rules"
            item["rejection_issues"] = [
                {"code": e.code, "message": e.message} for e in rules_report.errors
            ]
            counts["rejected_rules"] += 1
            updated.append(item)
            continue

        _, topo_report = topo_builder.build(spec)
        if not topo_report.is_valid:
            item["status"] = "rejected"
            item["rejection_stage"] = "topology"
            item["rejection_issues"] = [
                {"code": e.code, "message": e.message} for e in topo_report.errors
            ]
            counts["rejected_topology"] += 1
            updated.append(item)
            continue

        counts["valid"] += 1
        updated.append(item)

    return updated, counts


def main() -> None:
    parser = argparse.ArgumentParser(description="Label invalid/unusable entries in a dataset JSON.")
    parser.add_argument("--dataset", default=None, help="Path to dataset JSON")
    parser.add_argument("--dry-run", action="store_true", help="Report counts without writing file")
    args = parser.parse_args()

    catalog = RoomCatalog.from_file()
    path: Path = catalog.resolve_default_dataset_path(args.dataset)
    with path.open("r", encoding="utf-8") as f:
        data = json.load(f)

    labeled, counts = label_dataset_entries(data, ArchitecturalRulesEngine(catalog=catalog))
    if not args.dry_run:
        with path.open("w", encoding="utf-8") as f:
            json.dump(labeled, f, indent=2, ensure_ascii=False)
            f.write("\n")

    print(f"Dataset: {path} (total={len(labeled)}, dry_run={args.dry_run})")
    for key in ("valid", "rejected_parse", "rejected_rules", "rejected_topology"):
        print(f"  {key}: {counts[key]}")


if __name__ == "__main__":
    main()
