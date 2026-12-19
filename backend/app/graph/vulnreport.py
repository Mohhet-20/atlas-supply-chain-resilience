"""Builds the network vulnerability report from stored relationships (read-only, computed at request time)."""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from app.graph import vulnerability as vul
from app.graph.rules import LIMITS
from app.graph.stats import active_pairs
from app.graph.store import NodeKey, NodeRec, load_nodes

LIMITATIONS = [
    "Only CONFIRMED relationships in effect on the analysis date are used; proposed or expired ones are ignored.",
    "The analysis is structural: capacity, volumes, inventory, lead times and recorded supply shares are not used, so a "
    "supplier with a second, tiny-capacity alternative is not a structural single point of failure even though it may be "
    "one in practice.",
    "Relationships that are not recorded do not exist for this analysis. Missing sub-tier data makes the network look "
    "more concentrated (or less) than it really is.",
    "Scores are indicators for ranking and investigation, not probabilities and not loss estimates.",
]

DEFINITIONS = {
    "origin": "A node with no inbound flow relationship (normally a supplier): where recorded supply begins.",
    "single_point_of_failure": "Node X is a single point of failure for node T when every recorded flow path from any "
    "origin to T passes through X (X dominates T).",
    "alternative_origins": "The number of distinct origins from which a node can be reached along recorded flows.",
    "betweenness": "Share of shortest directed flow paths between pairs of other nodes that pass through the node "
    "(Brandes 2001, normalised by (n-1)(n-2)).",
    "unrooted": "A node that no origin reaches, for example a loop of transfers with no supplier feeding it.",
}


def _ref(k: NodeKey, nodes: dict[NodeKey, NodeRec]) -> dict[str, Any]:
    n = nodes.get(k)
    return {"type": k[0].value, "id": k[1], "code": n.code if n else None, "name": n.name if n else None,
            "lifecycle": n.lifecycle if n else None, "provenance": n.provenance if n else None}  # fmt: skip


def report(session: Session, day: date, weights: vul.Weights, limit: int) -> dict[str, Any]:
    w = weights.normalised()
    pairs, overflow = active_pairs(session, day, LIMITS.scan_cap_components)
    base: dict[str, Any] = {
        "as_of": day,
        "method_version": vul.METHOD_VERSION,
        "weights": w.__dict__,
        "definitions": DEFINITIONS,
        "limitations": LIMITATIONS,
    }
    if overflow:
        return base | {"computed": False,
                       "reason": f"more than {LIMITS.scan_cap_components} active relationships"}  # fmt: skip
    a = vul.analyse(pairs)
    sup = vul.supplier_scores(a, w)
    fac = vul.facility_scores(a, w)
    prods = vul.product_exposure(a)
    keys: set[NodeKey] = set(a.net.nodes)
    nodes = load_nodes(session, keys)

    def node(k: NodeKey) -> dict[str, Any]:
        return _ref(k, nodes)

    def scored(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {"node": node(r["node"]), "rank": i + 1, "score": r["score"], "components": r["components"],
             "single_point_of_failure_for": [node(p) for p in r["sole_dependency_products"]],
             "reached_products": r["reached_products"]}
            | ({"betweenness": r["betweenness"]} if "betweenness" in r else {})
            | ({"is_origin": r["is_origin"]} if "is_origin" in r else {})
            for i, r in enumerate(rows[:limit])
        ]  # fmt: skip

    spof = sorted(
        ((k, v) for k, v in a.dominated.items() if any(x[0] is vul.P for x in v)),
        key=lambda kv: (-sum(1 for x in kv[1] if x[0] is vul.P), vul._key(kv[0])),
    )
    exposed = [p for p in prods if p["single_points_of_failure"]]
    single_origin = [p for p in prods if p["origin_count"] == 1]
    return (
        base
        | {
            "computed": True,
            "network": {
                "nodes": len(a.net.nodes),
                "flow_edges": a.net.edge_count,
                "origins": len(a.origins),
                "unrooted": len(a.unrooted),
                "products": len(prods),
            },  # fmt: skip
            "headline": {
                "products_with_single_point_of_failure": len(exposed),
                "products_with_single_origin": len(single_origin),
                "nodes_that_are_single_points_of_failure": len(spof),
            },
            "suppliers": scored(sup),
            "facilities": scored(fac),
            "products": [
                {
                    "node": node(p["node"]),
                    "rooted": p["rooted"],
                    "origin_count": p["origin_count"],
                    "origins": [node(o) for o in p["origins"][:20]],
                    "single_points_of_failure": [node(x) for x in p["single_points_of_failure"]],
                }
                for p in prods[:limit]
            ],  # fmt: skip
            "single_points_of_failure": [
                {
                    "node": node(k),
                    "products": [node(x) for x in v if x[0] is vul.P],
                    "facilities": [node(x) for x in v if x[0] is vul.F],
                }
                for k, v in spof[:limit]
            ],  # fmt: skip
            "unrooted": [node(k) for k in a.unrooted[:limit]],
            "notes": a.notes,
        }
    )
