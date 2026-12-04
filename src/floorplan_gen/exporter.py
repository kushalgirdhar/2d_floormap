"""Multi-format Export Layer (SVG, PNG, PDF, DXF) + End-to-End Pipeline Orchestrator."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cairosvg
import drawsvg as draw

from floorplan_gen.geometry import GeometryArtifacts, GeometryBuilder
from floorplan_gen.renderer_dxf import DXFRenderer
from floorplan_gen.renderer_svg import SVGRenderer
from floorplan_gen.rules.engine import ArchitecturalRulesEngine
from floorplan_gen.schema import PlotSpec, SolvedLayout
from floorplan_gen.solver import LayoutSolver
from floorplan_gen.symbols import SymbolBundle, build_all_symbols
from floorplan_gen.topology import TopologyBuilder, TopologyPlan
from floorplan_gen.validation import (
    ValidationGateError,
    validate_geometry_gate,
    validate_layout_gate,
)


@dataclass
class PipelineResult:
    spec: PlotSpec
    topology: TopologyPlan
    layout: SolvedLayout
    artifacts: GeometryArtifacts
    symbols: SymbolBundle
    svg_drawing: draw.Drawing
    warnings: list[str]


class FloorPlanPipeline:
    """Strictly layered 9-stage deterministic floor plan generation pipeline."""

    def __init__(
        self,
        rules_engine: ArchitecturalRulesEngine | None = None,
        timeout_seconds: float | None = None,
    ) -> None:
        self.rules_engine = rules_engine or ArchitecturalRulesEngine()
        style = self.rules_engine.catalog.style
        self.topology_builder = TopologyBuilder(self.rules_engine)
        self.solver = LayoutSolver(self.rules_engine, timeout_seconds=timeout_seconds)
        self.geometry_builder = GeometryBuilder(self.rules_engine)
        self.svg_renderer = SVGRenderer(style=style)
        self.dxf_renderer = DXFRenderer(style=style)

    def run(self, spec: PlotSpec, show_tags: bool = True) -> PipelineResult:
        """Execute all 9 pipeline stages; raise ValidationGateError on mandatory failure."""
        warnings: list[str] = []

        # Stage 1 & 2: Input & Rules Validation
        input_report = self.rules_engine.validate_input_spec(spec)
        warnings.extend(w.message for w in input_report.warnings)
        if not input_report.is_valid:
            raise ValidationGateError("InputRules", input_report)

        # Stage 3: NetworkX Topology
        topology, topo_report = self.topology_builder.build(spec)
        warnings.extend(w.message for w in topo_report.warnings)
        if not topo_report.is_valid:
            raise ValidationGateError("Topology", topo_report)

        # Stage 4: OR-Tools Layout Solver
        layout = self.solver.solve(spec, topology)

        # Stage 5: Layout Validation Gate
        layout_report = validate_layout_gate(spec, layout, self.rules_engine)
        warnings.extend(w.message for w in layout_report.warnings)
        vent_warned_rooms = {
            rid
            for w in layout_report.warnings
            if w.code == "VENTILATION_MISSING"
            for rid in w.room_ids
        }

        # Stage 6: Shapely Geometry Generation + Geometry Validation Gate
        artifacts = self.geometry_builder.build(layout)
        geom_report = validate_geometry_gate(
            artifacts.model,
            enforce_required_windows=self.rules_engine.catalog.openings.enforce_window_constraints,
        )
        for gw in geom_report.warnings:
            if gw.code == "MISSING_REQUIRED_WINDOW" and gw.room_ids and all(r in vent_warned_rooms for r in gw.room_ids):
                continue
            warnings.append(gw.message)

        # Stage 7: Architectural Symbols
        symbols = build_all_symbols(
            artifacts.model,
            style=self.rules_engine.catalog.style,
            show_tags=show_tags,
        )

        # Stage 8: Pure SVG Rendering
        svg_drawing = self.svg_renderer.render(artifacts, symbols)

        return PipelineResult(
            spec=spec,
            topology=topology,
            layout=layout,
            artifacts=artifacts,
            symbols=symbols,
            svg_drawing=svg_drawing,
            warnings=warnings,
        )

    def export_all(
        self,
        result: PipelineResult,
        out_dir: Path | str,
        stem: str,
        formats: tuple[str, ...] = ("svg", "png", "pdf", "dxf"),
        png_scale: float | None = None,
    ) -> dict[str, Path]:
        """Stage 9: Export SVG, PNG, PDF, and optional DXF from the exact same model."""
        out_root = Path(out_dir)
        out_root.mkdir(parents=True, exist_ok=True)
        exported: dict[str, Path] = {}
        effective_png_scale = (
            png_scale if png_scale is not None else self.rules_engine.catalog.style.png_scale
        )

        svg_str = result.svg_drawing.as_svg()
        svg_bytes = svg_str.encode("utf-8")

        if "svg" in formats:
            p = out_root / f"{stem}.svg"
            p.write_text(svg_str, encoding="utf-8")
            exported["svg"] = p

        if "png" in formats:
            p = out_root / f"{stem}.png"
            cairosvg.svg2png(
                bytestring=svg_bytes,
                write_to=str(p),
                background_color=self.rules_engine.catalog.style.paper_color,
                scale=effective_png_scale,
            )
            exported["png"] = p

        if "pdf" in formats:
            p = out_root / f"{stem}.pdf"
            cairosvg.svg2pdf(bytestring=svg_bytes, write_to=str(p))
            exported["pdf"] = p

        if "dxf" in formats:
            p = out_root / f"{stem}.dxf"
            self.dxf_renderer.export(result.artifacts, p, symbols=result.symbols)
            exported["dxf"] = p

        return exported
