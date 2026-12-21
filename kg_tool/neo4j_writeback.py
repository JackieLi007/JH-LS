from __future__ import annotations

from typing import Any

from kg_tool.models import Edge
from kg_tool.progress import report_work
from kg_tool.neo4j_graph import Neo4jConfig, _import_driver, snapshot_properties


SIMILAR_RELATION_MAP = {
    # 兼容历史输出和旧 Neo4j 关系；新的关系名称统一写为“相似”。
    "similar_to": {
        "neo4j_type": "相似",
        "zh": "相似",
    },
    "相似": {
        "neo4j_type": "相似",
        "zh": "相似",
    },
    "相似（SIMILAR_TO）": {
        "neo4j_type": "相似",
        "zh": "相似",
    },
    "merged_to": {
        "neo4j_type": "相似",
        "zh": "相似",
    },
    "融合": {
        "neo4j_type": "相似",
        "zh": "相似",
    },
    "融合（MERGED_TO）": {
        "neo4j_type": "相似",
        "zh": "相似",
    },
    "设备同义不同名（EQUIPMENT_SYNONYM_MERGED_TO）": {
        "neo4j_type": "相似",
        "zh": "相似",
    },
}


def _quote_relation_type(value: str) -> str:
    return f"`{value.replace('`', '``')}`"


WRITE_BATCH_SIZE = 500


def write_relationship_rows(tx: Any, relation_type: str, rows: list[dict[str, Any]], *, link: bool = False):
    """Write one relationship type and return the ordered snapshots needed for undo."""
    label = _quote_relation_type(relation_type)
    assignment = "SET r += row.properties REMOVE r.relation_type_en" if link else "SET r = row.properties"
    query = (
        "UNWIND $rows AS row "
        "MATCH (a) WHERE elementId(a) = row.source "
        "MATCH (b) WHERE elementId(b) = row.target "
        f"OPTIONAL MATCH (a)-[old:{label}]->(b) "
        "WITH a, b, row, elementId(old) AS before_id, properties(old) AS before_props "
        f"MERGE (a)-[r:{label}]->(b) {assignment} "
        "RETURN row.idx AS idx, before_id, before_props, "
        "       elementId(r) AS after_id, properties(r) AS after_props ORDER BY idx"
    )
    start = 0
    while start < len(rows):
        # Repeated updates of a pair must see the preceding write as their
        # before-image, even when the incoming payload contains duplicate facts.
        seen = set()
        batch = []
        for row in rows[start:start + WRITE_BATCH_SIZE]:
            pair = (row["source"], row["target"])
            if pair in seen:
                break
            seen.add(pair)
            batch.append(row)
        records = list(tx.run(query, rows=batch))
        if len(records) != len(batch):
            raise RuntimeError(f"关系“{relation_type}”写入数量异常，请检查节点和重复关系。")
        for row, record in zip(batch, records):
            if row["idx"] != record["idx"]:
                raise RuntimeError("无法核对关系写入结果。")
            yield {
                "relation_name": relation_type,
                "created": record["before_id"] is None,
                "before": None if record["before_id"] is None else {
                    "element_id": str(record["before_id"]),
                    "properties": snapshot_properties(record["before_props"] or {}),
                },
                "after": {
                    "element_id": str(record["after_id"]),
                    "properties": snapshot_properties(record["after_props"] or {}),
                },
            }
        start += len(batch)


def _write_similar_edges(
    session: Any,
    edges: list[Edge],
) -> tuple[int, dict[str, int], list[dict[str, Any]]]:
    # All historical link types map to the same relationship.
    rows = []
    for edge in edges:
        spec = SIMILAR_RELATION_MAP.get(edge.type)
        if spec:
            rows.append({
                "idx": len(rows), "source": edge.source, "target": edge.target,
                "properties": {**edge.attributes, "updated_by": "fkg_ml_linker", "name": spec["zh"],
                               "name_zh": spec["zh"], "display_name": spec["zh"]},
            })
    changes = []
    report_work(0, len(rows), '条关系')
    for row, change in zip(rows, write_relationship_rows(session, "相似", rows, link=True), strict=True):
        changes.append({**change, "source_element_id": row["source"], "target_element_id": row["target"]})
        if len(changes) % WRITE_BATCH_SIZE == 0 or len(changes) == len(rows):
            report_work(len(changes), len(rows), '条关系')
    return len(changes), {"相似": len(changes)} if changes else {}, changes


def write_link_results_to_neo4j(
    config: Neo4jConfig,
    merge_edges: list[Edge],
    added_edges: list[Edge],
) -> dict[str, Any]:
    graph_db = _import_driver()
    driver = graph_db.driver(config.uri, auth=(config.user, config.password))
    merge_count = 0
    added_count = 0
    merge_by_type: dict[str, int] = {}
    added_by_type: dict[str, int] = {}
    merge_changes: list[dict[str, Any]] = []
    added_changes: list[dict[str, Any]] = []
    try:
        with driver.session(database=config.database) as session:
            tx = session.begin_transaction()
            try:
                merge_count, merge_by_type, merge_changes = _write_similar_edges(tx, merge_edges)
                added_count, added_by_type, added_changes = _write_similar_edges(tx, added_edges)
                tx.commit()
            except Exception:
                tx.rollback()
                raise
    finally:
        driver.close()
    return {
        "created_relationships": sum(change["created"] for change in merge_changes + added_changes),
        "merge_relationships": merge_count,
        "merge_relationships_by_type": merge_by_type,
        "added_relationships": added_count,
        "added_relationships_by_type": added_by_type,
        "relationship_changes": [*merge_changes, *added_changes],
    }
