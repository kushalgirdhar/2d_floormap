"""Room relationship and topology graph using NetworkX."""

from __future__ import annotations

from dataclasses import dataclass

import networkx as nx

from floorplan_gen.rules.engine import ArchitecturalRulesEngine
from floorplan_gen.schema import (
    WALKABLE_RELATIONSHIPS,
    PlotSpec,
    RelationshipRule,
    RelationshipType,
    RoomType,
    ValidationReport,
)

VENTILATION_RELATIONSHIPS = {
    RelationshipType.WINDOW_CONNECTION,
    RelationshipType.VENTILATION_CONNECTION,
}


@dataclass
class TopologyPlan:
    """Structured output of the NetworkX room-relationship analysis."""

    full_graph: nx.MultiGraph
    walkable_graph: nx.Graph
    relationships: list[RelationshipRule]
    entry_room_ids: list[str]
    unreachable_room_ids: list[str]


class TopologyBuilder:
    """Builds and validates room connectivity and circulation graphs."""

    def __init__(self, rules_engine: ArchitecturalRulesEngine) -> None:
        self.rules_engine = rules_engine

    def build(self, spec: PlotSpec) -> tuple[TopologyPlan, ValidationReport]:
        """Construct relationship graphs and verify physical accessibility."""
        report = ValidationReport()
        relationships = self.rules_engine.resolved_relationships(spec)

        full_graph = nx.MultiGraph()
        walkable_graph = nx.Graph()

        for req in spec.rooms:
            cfg = self.rules_engine.catalog.get(req.type)
            full_graph.add_node(req.id, room_type=req.type, category=cfg.category)
            walkable_graph.add_node(req.id, room_type=req.type, category=cfg.category)

        for rel in relationships:
            if rel.source not in full_graph or rel.target not in full_graph:
                report.add_error(
                    "TOPOLOGY_UNKNOWN_NODE",
                    f"Connection '{rel.source} → {rel.target}' refers to a room not present in your room list "
                    "(for example: check spelling like 'bedroom_1').",
                )
                continue

            full_graph.add_edge(
                rel.source,
                rel.target,
                relationship=rel.relationship,
                mandatory=rel.mandatory,
            )
            if rel.relationship in WALKABLE_RELATIONSHIPS:
                walkable_graph.add_edge(
                    rel.source,
                    rel.target,
                    relationship=rel.relationship,
                    mandatory=rel.mandatory,
                )

        # Determine primary entrance room from config priority
        tmpl = self.rules_engine.catalog.relationship_templates
        entry_priority = list(tmpl.entrance_types) + list(tmpl.reception_types) + list(tmpl.hub_types)
        entry_ids: list[str] = []
        for rt in entry_priority:
            match = next((r.id for r in spec.rooms if r.type == rt), None)
            if match:
                entry_ids = [match]
                break
        if not entry_ids and spec.rooms:
            entry_ids = [spec.rooms[0].id]

        # Check physical walkability ONLY over DOOR_CONNECTION / OPEN_ARCH_CONNECTION
        reachable: set[str] = set()
        for entry in entry_ids:
            if entry in walkable_graph:
                reachable.update(nx.node_connected_component(walkable_graph, entry))

        unreachable: list[str] = []
        for req in spec.rooms:
            cfg = self.rules_engine.catalog.get(req.type)
            if cfg.requires_access and req.id not in reachable:
                unreachable.append(req.id)
                report.add_error(
                    "ROOM_UNREACHABLE",
                    f"Room '{req.id}' has no door or arch path from the entrance, so you cannot walk into it "
                    "(for example: add a 'lobby' or 'hall', or connect it via a doorway).",
                    [req.id],
                )

        plan = TopologyPlan(
            full_graph=full_graph,
            walkable_graph=walkable_graph,
            relationships=relationships,
            entry_room_ids=entry_ids,
            unreachable_room_ids=unreachable,
        )
        return plan, report
