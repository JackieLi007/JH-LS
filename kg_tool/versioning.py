from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Callable, Mapping
from uuid import uuid4

from kg_tool.neo4j_graph import Neo4jConfig, _import_driver, restore_properties


DEFAULT_VERSION_HISTORY_PATH = Path("artifacts/kg_versions/history.json")
DEFAULT_MAX_VERSIONS = 10


class VersionHistoryConflict(ValueError):
    pass


def _quote_identifier(value: str) -> str:
    return f"`{value.replace('`', '``')}`"


def _quote_relation_type(value: str) -> str:
    return f"`{value.replace('`', '``')}`"


def _jsonable(value: Any) -> Any:
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def _load_history(path: str | Path) -> dict[str, Any]:
    history_path = Path(path)
    if not history_path.exists():
        return {"schema_version": 1, "versions": []}
    data = json.loads(history_path.read_text(encoding="utf-8"))
    if not isinstance(data, Mapping):
        raise ValueError("version history must be a JSON object")
    versions = data.get("versions")
    if not isinstance(versions, list):
        raise ValueError("version history must include a versions list")
    # Old files only have opaque IDs. Number them in their original order without
    # changing the IDs used by rollback requests and historical copies.
    number = 0
    for record in versions:
        if not isinstance(record, dict):
            raise ValueError("invalid graph version record")
        number = max(number + 1, int(record.get("version_number") or 0))
        record["version_number"] = number
    data["last_version_number"] = max(number, int(data.get("last_version_number") or 0))
    return data


def _save_history(path: str | Path, history: Mapping[str, Any]) -> None:
    history_path = Path(path)
    history_path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(history, ensure_ascii=False, separators=(",", ":")) + "\n"
    with NamedTemporaryFile("w", dir=history_path.parent, encoding="utf-8", delete=False) as temp:
        temp_path = Path(temp.name)
        try:
            temp.write(content)
            temp.close()
            temp_path.replace(history_path)
        finally:
            temp.close()
            temp_path.unlink(missing_ok=True)


def save_cloned_history(path: Path, versions: list[dict[str, Any]]) -> None:
    _save_history(path, {
        "schema_version": 1,
        "last_version_number": versions[-1]["version_number"],
        "versions": versions,
    })


def _publish_history(path, previous, history, commit):
    """Abort the open graph transaction on file errors, undo the file on commit errors."""
    existed = Path(path).exists()
    _save_history(path, history)
    if commit is not None:
        try:
            commit()
        except Exception:
            if existed:
                _save_history(path, previous)
            else:
                Path(path).unlink(missing_ok=True)
            raise


def record_triple_version(
    payload: Any,
    write_summary: Mapping[str, Any],
    *,
    history_path: str | Path = DEFAULT_VERSION_HISTORY_PATH,
    max_versions: int | None = DEFAULT_MAX_VERSIONS,
    commit: Callable[[], None] | None = None,
) -> dict[str, Any]:
    history = _load_history(history_path)
    now = datetime.now(timezone.utc).isoformat()
    record = {
        "version_id": f"{now}-{uuid4().hex[:8]}",
        "version_number": history.get("last_version_number", 0) + 1,
        "created_at": now,
        "payload": _jsonable(payload),
        "write_summary": _jsonable(write_summary),
    }
    versions = [*history["versions"], record]
    updated = {
        **history, "last_version_number": record["version_number"],
        "versions": versions[-max_versions:] if max_versions else versions,
    }
    _publish_history(history_path, history, updated, commit)
    return record


def list_triple_versions(
    *,
    history_path: str | Path = DEFAULT_VERSION_HISTORY_PATH,
) -> list[dict[str, Any]]:
    return list(_load_history(history_path)["versions"])


def _delete_relationship(tx: Any, change: Mapping[str, Any]) -> int:
    relation_type = _quote_relation_type(str(change["relation_name"]))
    result = tx.run(
        "MATCH (s {id: $source_entity_id})-[r:"
        f"{relation_type}"
        "]->(o {id: $target_entity_id}) "
        "WITH r LIMIT 1 "
        "WITH collect(r) AS relationships "
        "FOREACH (item IN relationships | DELETE item) "
        "RETURN size(relationships) AS count",
        source_entity_id=change["source_entity_id"],
        target_entity_id=change["target_entity_id"],
    )
    record = result.single()
    return int(record["count"] if record else 0)


def _restore_relationship(tx: Any, change: Mapping[str, Any]) -> int:
    before = change.get("before")
    if not before:
        return _delete_relationship(tx, change)
    relation_type = _quote_relation_type(str(change["relation_name"]))
    result = tx.run(
        "MATCH (s {id: $source_entity_id})-[r:"
        f"{relation_type}"
        "]->(o {id: $target_entity_id}) "
        "SET r = $properties "
        "RETURN count(r) AS count",
        source_entity_id=change["source_entity_id"],
        target_entity_id=change["target_entity_id"],
        properties=restore_properties(before.get("properties", {})),
    )
    record = result.single()
    return int(record["count"] if record else 0)


def _delete_link_relationship(tx: Any, change: Mapping[str, Any]) -> int:
    relation_type = _quote_relation_type(str(change["relation_name"]))
    result = tx.run(
        "MATCH (s) WHERE elementId(s) = $source_element_id "
        "MATCH (o) WHERE elementId(o) = $target_element_id "
        f"MATCH (s)-[r:{relation_type}]->(o) "
        "WITH collect(r) AS relationships "
        "FOREACH (item IN relationships | DELETE item) "
        "RETURN size(relationships) AS count",
        source_element_id=change["source_element_id"],
        target_element_id=change["target_element_id"],
    )
    record = result.single()
    return int(record["count"] if record else 0)


def _restore_link_relationship(tx: Any, change: Mapping[str, Any]) -> int:
    before = change.get("before")
    if not before:
        return _delete_link_relationship(tx, change)
    relation_type = _quote_relation_type(str(change["relation_name"]))
    result = tx.run(
        "MATCH (s) WHERE elementId(s) = $source_element_id "
        "MATCH (o) WHERE elementId(o) = $target_element_id "
        f"MERGE (s)-[r:{relation_type}]->(o) "
        "SET r = $properties "
        "RETURN count(r) AS count",
        source_element_id=change["source_element_id"],
        target_element_id=change["target_element_id"],
        properties=restore_properties(before.get("properties", {})),
    )
    record = result.single()
    return int(record["count"] if record else 0)


def _delete_node(tx: Any, change: Mapping[str, Any]) -> int:
    result = tx.run(
        "MATCH (n {id: $entity_id}) "
        "WITH collect(n) AS nodes "
        "FOREACH (item IN nodes | DETACH DELETE item) "
        "RETURN size(nodes) AS count",
        entity_id=change["entity_id"],
    )
    record = result.single()
    return int(record["count"] if record else 0)


def _restore_node(tx: Any, change: Mapping[str, Any]) -> int:
    before = change.get("before")
    if not before:
        return _delete_node(tx, change)
    labels = [str(label) for label in before.get("labels", []) if str(label)]
    after_labels = [str(label) for label in change.get("after", {}).get("labels", []) if str(label)]
    labels_to_remove = [label for label in after_labels if label not in set(labels)]
    remove_labels = "".join(f":{_quote_identifier(label)}" for label in labels_to_remove)
    set_labels = "".join(f":{_quote_identifier(label)}" for label in labels)
    query = "MATCH (n {id: $entity_id}) "
    if remove_labels:
        query += f"REMOVE n{remove_labels} "
    query += "SET n = $properties "
    if set_labels:
        query += f"SET n{set_labels} "
    query += "RETURN count(n) AS count"
    result = tx.run(
        query,
        entity_id=change["entity_id"],
        properties=restore_properties(before.get("properties", {})),
    )
    record = result.single()
    return int(record["count"] if record else 0)


def rollback_latest_triple_version(
    config: Neo4jConfig,
    *,
    history_path: str | Path = DEFAULT_VERSION_HISTORY_PATH,
) -> dict[str, Any]:
    return rollback_triple_versions(config, history_path=history_path)


def rollback_triple_versions(
    config: Neo4jConfig,
    *,
    history_path: str | Path = DEFAULT_VERSION_HISTORY_PATH,
    target_version_id: str | None = None,
    expected_latest_version_id: str | None = None,
) -> dict[str, Any]:
    history = _load_history(history_path)
    versions = history["versions"]
    latest_id = versions[-1].get("version_id") if versions else None
    if expected_latest_version_id is not None and expected_latest_version_id != latest_id:
        raise VersionHistoryConflict("当前图谱的版本已变更，请刷新后重新选择。")
    cutoff = len(versions) - 1
    if target_version_id is not None:
        cutoff = next(
            (index + 1 for index, record in enumerate(versions) if record.get("version_id") == target_version_id),
            0,
        )
        if not cutoff:
            raise VersionHistoryConflict("指定版本不在当前图谱的历史记录中，请刷新后重新选择。")
    if not versions:
        return {"rolled_back": False, "reason": "no version history"}
    if cutoff == len(versions):
        return {"rolled_back": False, "reason": "already at requested version"}

    def finish(tx, identities):
        retained = [remap_version_nodes(item, identities) for item in versions[:cutoff]]
        _publish_history(history_path, history, {**history, "versions": retained}, tx.commit)

    result = _rollback_records(config, list(reversed(versions[cutoff:])), finish=finish)
    return {
        **result,
        "remaining_versions": cutoff,
        "target_version_id": target_version_id,
    }


def rollback_triple_version_record(
    config: Neo4jConfig,
    record: Mapping[str, Any],
    *,
    element_id_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Reverse one version without mutating a history file."""
    return _rollback_records(config, [record], element_id_map=element_id_map)


def remap_version_nodes(record, identities):
    """Carry recreated nodes and cloned database IDs into earlier undo records."""
    write = record.get("write_summary", {})
    if not identities or not (write.get("graph_edit") or write.get("link_relationship_changes")
                              or write.get("entity_element_ids")):
        return record
    # Keep import identities in sync with inferred links after a clone or undo.
    # Copy only the fields affected by the remapping, not the full import.
    summary = dict(write)
    result = {**record, "write_summary": summary}
    if write.get("entity_element_ids"):
        summary["entity_element_ids"] = {
            key: identities.get(element, element) for key, element in write["entity_element_ids"].items()
        }
    for field in ("link_relationship_changes", "graph_edit"):
        if write.get(field):
            summary[field] = deepcopy(write[field])
    for edge in summary.get("link_relationship_changes", []):
        for key in ("source_element_id", "target_element_id"):
            if edge.get(key) in identities:
                edge[key] = identities[edge[key]]
    edit = summary.get("graph_edit")
    if edit:
        for node in edit["nodes"]:
            node["id"] = identities.get(node["id"], node["id"])
        for edge in edit["relationships"]:
            for key in ("source", "target"):
                edge[key] = identities.get(edge[key], edge[key])
    return result


def _rollback_record_changes(
    tx: Any,
    record: Mapping[str, Any],
    counts: dict[str, int],
    element_id_map: dict[str, str],
) -> None:
    write_summary = record.get("write_summary", {})
    if "graph_edit" in write_summary:
        from kg_tool.graph_edits import undo_graph_edit
        undo_graph_edit(tx, write_summary["graph_edit"], counts, element_id_map)
        return
    link_relationship_changes = deepcopy(list(write_summary.get("link_relationship_changes", [])))
    if element_id_map:
        for change in link_relationship_changes:
            source = str(change.get("source_element_id") or "")
            target = str(change.get("target_element_id") or "")
            if source in element_id_map:
                change["source_element_id"] = element_id_map[source]
            if target in element_id_map:
                change["target_element_id"] = element_id_map[target]
    relationship_changes = list(write_summary.get("relationship_changes", []))
    entity_changes = list(write_summary.get("entity_changes", []))

    for change in reversed(link_relationship_changes):
        if change.get("created"):
            counts["deleted_link_relationships"] += _delete_link_relationship(tx, change)
        else:
            counts["restored_link_relationships"] += _restore_link_relationship(tx, change)

    for change in reversed(relationship_changes):
        if change.get("created"):
            counts["deleted_relationships"] += _delete_relationship(tx, change)
        else:
            counts["restored_relationships"] += _restore_relationship(tx, change)

    for change in reversed(entity_changes):
        if change.get("created"):
            counts["deleted_nodes"] += _delete_node(tx, change)
        else:
            counts["restored_nodes"] += _restore_node(tx, change)


def _rollback_records(
    config: Neo4jConfig,
    records: list[Mapping[str, Any]],
    *,
    element_id_map: dict[str, str] | None = None,
    finish: Callable | None = None,
) -> dict[str, Any]:
    identities = element_id_map if element_id_map is not None else {}
    counts = {
        "deleted_relationships": 0,
        "restored_relationships": 0,
        "deleted_link_relationships": 0,
        "restored_link_relationships": 0,
        "deleted_nodes": 0,
        "restored_nodes": 0,
    }
    graph_db = _import_driver()
    driver = graph_db.driver(config.uri, auth=(config.user, config.password))
    try:
        with driver.session(database=config.database) as session:
            tx = session.begin_transaction()
            try:
                for record in records:
                    _rollback_record_changes(tx, record, counts, identities)
                if finish:
                    finish(tx, identities)
                else:
                    tx.commit()
            except Exception:
                tx.rollback()
                raise
    finally:
        driver.close()

    return {
        "rolled_back": True,
        "version_id": records[0].get("version_id"),
        "created_at": records[0].get("created_at"),
        "rolled_back_versions": len(records),
        **counts,
    }
