"""CLI entrypoint to generate deterministic 2D CAD floor plans.

Supports two input modes:
  1. Custom prompt mode: --plot "25x50" --rooms "2 bedrooms, kitchen, lobby, 2 toilets, porch"
  2. Dataset mode:       --id 378 --flex
  3. Interactive mode:   --interactive
"""

from __future__ import annotations

import argparse
from pathlib import Path

from floorplan_gen.dataset_adapter import load_entry_by_id
from floorplan_gen.exporter import FloorPlanPipeline
from floorplan_gen.input_parser import build_spec_from_prompt


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate non-ML 2D architectural floor plans.")
    parser.add_argument("--id", help="Dataset ID (e.g. floorplan_000378, 378, 477, 511)")
    parser.add_argument("--plot", help="Plot dimensions, e.g. '25x50' or \"30'-0\\\" x 40'-0\\\"\"")
    parser.add_argument(
        "--rooms",
        help="Comma-separated room names, e.g. '2 bedrooms, kitchen, drawing room, lobby, 2 toilets, porch, staircase'",
    )
    parser.add_argument(
        "--open-sides",
        nargs="+",
        choices=["front", "rear", "left", "right"],
        default=["front"],
        help="Open exterior plot sides receiving daylight/ventilation (default: front)",
    )
    parser.add_argument("--title", help="Optional heading title")
    parser.add_argument("--name", default="custom_plan", help="Output filename stem for custom mode")
    parser.add_argument("--interactive", action="store_true", help="Prompt interactively for plot and rooms")
    parser.add_argument("--dataset", default=None, help="Path to dataset JSON (auto-discovers from config if omitted)")
    parser.add_argument("--out", default="output", help="Output directory")
    parser.add_argument("--flex", action="store_true", help="Allow dimension flex when fitting tight plots")
    parser.add_argument("--formats", nargs="+", default=["svg", "png", "pdf", "dxf"])
    args = parser.parse_args()

    if args.interactive:
        plot_in = input("Enter plot dimensions (e.g. 25x50): ").strip()
        rooms_in = input("Enter rooms (e.g. 2 bedrooms, kitchen, drawing room, lobby, 2 toilets, porch): ").strip()
        sides_raw = input("Open sides [comma/space-separated front,rear,left,right; default front]: ").strip()
        open_sides = [s.strip() for s in sides_raw.replace(",", " ").split() if s.strip()] or ["front"]
        spec = build_spec_from_prompt(plot_in, rooms_in, open_sides=open_sides, spec_id=args.name)
    elif args.plot and args.rooms:
        spec = build_spec_from_prompt(
            args.plot,
            args.rooms,
            open_sides=args.open_sides,
            title=args.title,
            spec_id=args.name,
        )
    elif args.id:
        spec = load_entry_by_id(
            args.id,
            dataset_path=args.dataset,
            allow_dimension_flex=args.flex,
            open_sides=args.open_sides,
        )
    else:
        parser.error("Provide either (--plot and --rooms), --id, or --interactive.")

    pipeline = FloorPlanPipeline()
    result = pipeline.run(spec)
    paths = pipeline.export_all(result, out_dir=args.out, stem=spec.id, formats=tuple(args.formats))

    print(f"Generated {spec.id} ({len(result.layout.rooms)} rooms, {len(result.artifacts.model.walls)} walls):")
    for r in result.layout.rooms:
        print(f"  - {r.id}: {r.label.replace(chr(10), ' ')}")
    for fmt, p in paths.items():
        print(f"  {fmt.upper()}: {p}")
    if result.warnings:
        print("Warnings:")
        for w in result.warnings:
            print(f"  - {w}")


if __name__ == "__main__":
    main()
