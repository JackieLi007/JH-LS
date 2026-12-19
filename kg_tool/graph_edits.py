"""Capture and reverse graph-view edits without assumptions about ontology names."""
from __future__ import annotations

from typing import Any

from kg_tool.neo4j_graph import restore_properties, snapshot_properties
from kg_tool.versioning import VersionHistoryConflict, _quote_identifier


def _snapshot(tx, node_id):
    row = tx.run(
        "MATCH (n) WHERE elementId(n) = $id RETURN labels(n) AS labels, properties(n) AS props",
        id=node_id,
    ).single()
    if row is None:
        return None
    return {"labels": row["labels"], "properties": snapshot_properties(row["props"])}


def _relationships(tx, node_id):
    rows = tx.run(
        "MATCH (n)-[r]-(m) WHERE elementId(n) = $id "
        "WITH DISTINCT r, startNode(r) AS s, endNode(r) AS t "
        "RETURN elementId(r) AS id, type(r) AS relation, properties(r) AS props, "
        "elementId(s) AS source, elementId(t) AS target, s.name AS sourceName, t.name AS targetName",
        id=node_id,
    )
    return {row["id"]: {
        "relation": row["relation"], "source": row["source"], "target": row["target"],
        "sourceName": row["sourceName"], "targetName": row["targetName"],
        "properties": snapshot_properties(row["props"]),
    } for row in rows}


class GraphEdit:
    """Watch just the edited nodes, including any indirectly modified parents."""

    def __init__(self, tx: Any):
        self.tx = tx
        self.before = {}
        self.edges = {}
        self.watch_edges = set()
        self.ontology = None

    def watch(self, node_id, *, relationships=False, created=False):
        if node_id not in self.before:
            self.before[node_id] = None if created else _snapshot(self.tx, node_id)
            if not created and self.before[node_id] is None:
                raise ValueError("未找到所选节点，请刷新后重试。")
        if relationships and node_id not in self.watch_edges:
            self.watch_edges.add(node_id)
            if not created:
                self.edges.update(_relationships(self.tx, node_id))

    def changes(self):
        nodes = []
        edges = {}
        for node_id, before in self.before.items():
            after = _snapshot(self.tx, node_id)
            if before != after:
                nodes.append({"id": node_id, "before": before, "after": after})
            if after and node_id in self.watch_edges:
                edges.update(_relationships(self.tx, node_id))
        relationships = [
            {**edge, "created": True} for key, edge in edges.items() if key not in self.edges
        ] + [
            {**edge, "created": False} for key, edge in self.edges.items() if key not in edges
        ]
        return {"nodes": nodes, "relationships": relationships}


def _require_one(row):
    if not row or row["count"] != 1:
        raise VersionHistoryConflict("图谱中的节点或关系与历史记录不一致，已取消本次恢复。")


def undo_graph_edit(tx, edit, counts, identities):
    """Recreate nodes before edges. A recreated elementId is local to this database."""
    def current(key):
        return identities.get(key, key)

    for node in edit["nodes"]:
        before, after = node["before"], node["after"]
        if before is None:
            continue
        props = restore_properties(before["properties"])
        if after is None:
            labels = "".join(":" + _quote_identifier(label) for label in before["labels"])
            row = tx.run(
                f"CREATE (n{labels}) SET n = $props RETURN elementId(n) AS id", props=props,
            ).single()
            identities[node["id"]] = row["id"]
        else:
            _require_one(tx.run(
                "MATCH (n) WHERE elementId(n) = $id AND ($key IS NULL OR n.id = $key) "
                "SET n = $props RETURN count(n) AS count",
                id=current(node["id"]), key=after["properties"].get("id"), props=props,
            ).single())
        counts["restored_nodes"] += 1

    for edge in edit["relationships"]:
        endpoints = "MATCH (s) WHERE elementId(s) = $source MATCH (t) WHERE elementId(t) = $target "
        relation = _quote_identifier(edge["relation"])
        if edge["created"]:
            query = (f"MATCH (s)-[r:{relation}]->(t) WHERE properties(r) = $props "
                     "WITH r LIMIT 1 DELETE r RETURN count(*) AS count")
            counter = "deleted_relationships"
        else:
            query = f"CREATE (s)-[r:{relation}]->(t) SET r = $props RETURN count(r) AS count"
            counter = "restored_relationships"
        _require_one(tx.run(
            endpoints + query, source=current(edge["source"]), target=current(edge["target"]),
            props=restore_properties(edge["properties"]),
        ).single())
        counts[counter] += 1

    for node in edit["nodes"]:
        if node["before"] is None:
            # Never detach any unrelated relationships that appeared outside this history.
            _require_one(tx.run(
                "MATCH (n) WHERE elementId(n) = $id AND ($key IS NULL OR n.id = $key) "
                "DELETE n RETURN count(*) AS count",
                id=current(node["id"]), key=node["after"]["properties"].get("id"),
            ).single())
            counts["deleted_nodes"] += 1
