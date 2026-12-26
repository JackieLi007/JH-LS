from __future__ import annotations

from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Mapping

from kg_tool.progress import report_stage
from table_audit.recall import verify_sample
from backend.system_log import log
from backend.graph_registry import (
    create_registered_graph,
    delete_registered_graph,
    graph_index_dir,
    graph_operation_lock,
    graph_report_dir,
    graph_summary,
    graph_version_history_path,
    neo4j_password,
    neo4j_uri,
    neo4j_user,
    request_graph_database,
    touch_graph,
    validate_database_name,
)
from kg_tool.neo4j_graph import Neo4jConfig, _import_driver
from kg_tool.versioning import (
    DEFAULT_MAX_VERSIONS,
    list_triple_versions,
    remap_version_nodes,
    rollback_triple_version_record,
    save_cloned_history,
)


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ARTIFACT_DIR = PROJECT_ROOT / 'artifacts' / 'neo4j_index'
DEFAULT_REPORT_DIR = PROJECT_ROOT / 'artifacts' / 'kg_build_reports'
ATTRIBUTE_TYPES = {'属性值', '属性', 'Attribute', 'ATTRIBUTE'}
ATTRIBUTE_RELATION_NAMES = {'发生阶段', '是否单点', '严酷度等级', '发生概率', '设计措施'}


def _env_bool(name: str, default: bool = True) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() not in {'0', 'false', 'no', 'off', '否'}


def kg_auto_build_enabled() -> bool:
    return _env_bool('KG_AUTO_BUILD', False)


def get_neo4j_config(
    overrides: Mapping[str, Any] | None = None,
    *,
    database: str | None = None,
) -> Neo4jConfig:
    overrides = {} if os.environ.get('NEO4J_INSTANCE', '').strip() else (overrides or {})
    requested_database = database or overrides.get('database') or request_graph_database()
    return Neo4jConfig(
        uri=str(overrides.get('uri') or neo4j_uri()),
        user=str(overrides.get('user') or neo4j_user()),
        password=str(overrides.get('password') or neo4j_password()),
        database=validate_database_name(requested_database),
    )


def _stable_id(prefix: str, *parts: object) -> str:
    raw = '\n'.join(str(part or '').strip() for part in parts)
    digest = hashlib.sha1(raw.encode('utf-8')).hexdigest()[:16]
    return f'{prefix}_{digest}'


def _quote_identifier(value: object) -> str:
    return f"`{str(value or '').replace('`', '``')}`"


def _clone_neo4j_database_contents(source_database: str, target_database: str) -> dict[str, Any]:
    """Copy all nodes and relationships while retaining a source-to-target elementId map."""
    graph_db = _import_driver()
    config = get_neo4j_config(database=source_database)
    driver = graph_db.driver(config.uri, auth=(config.user, config.password))
    element_id_map: dict[str, str] = {}
    try:
        with driver.session(database=source_database) as source_session:
            node_records = source_session.run(
                'MATCH (n) RETURN elementId(n) AS id, labels(n) AS labels, properties(n) AS props ORDER BY elementId(n)'
            ).data()
            relationship_records = source_session.run(
                'MATCH (s)-[r]->(o) '
                'RETURN elementId(s) AS source, type(r) AS relation, elementId(o) AS target, properties(r) AS props '
                'ORDER BY elementId(r)'
            ).data()

        with driver.session(database=target_database) as target_session:
            tx = target_session.begin_transaction()
            try:
                for record in node_records:
                    labels = [str(label) for label in record.get('labels', []) if str(label)]
                    label_clause = ''.join(f':{_quote_identifier(label)}' for label in labels)
                    created = tx.run(
                        f'CREATE (n{label_clause}) SET n = $props RETURN elementId(n) AS id',
                        props=dict(record.get('props') or {}),
                    ).single()
                    element_id_map[str(record.get('id') or '')] = str(created['id'])

                for record in relationship_records:
                    source_id = element_id_map.get(str(record.get('source') or ''))
                    target_id = element_id_map.get(str(record.get('target') or ''))
                    if not source_id or not target_id:
                        continue
                    relation = _quote_identifier(record.get('relation'))
                    tx.run(
                        'MATCH (s) WHERE elementId(s) = $source '
                        'MATCH (o) WHERE elementId(o) = $target '
                        f'CREATE (s)-[r:{relation}]->(o) SET r = $props',
                        source=source_id,
                        target=target_id,
                        props=dict(record.get('props') or {}),
                    ).consume()
                tx.commit()
            except Exception:
                tx.rollback()
                raise
    finally:
        driver.close()
    return {
        'nodeCount': len(node_records),
        'relationshipCount': len(relationship_records),
        'elementIdMap': element_id_map,
    }


def _append_property(properties: dict[str, Any], key: str, value: str) -> None:
    prop_name = str(key or '').strip()
    text = str(value or '').strip()
    if not prop_name or not text:
        return
    existing = properties.get(prop_name)
    if existing is None:
        properties[prop_name] = text
    elif isinstance(existing, list):
        if text not in existing:
            existing.append(text)
    elif existing != text:
        properties[prop_name] = [existing, text]


def _is_canonical_triple_payload(payload: Mapping[str, Any]) -> bool:
    triples = payload.get('triples')
    return (
        isinstance(payload.get('entities'), list)
        and isinstance(payload.get('relations'), list)
        and isinstance(triples, list)
        and all(isinstance(item, Mapping) and 'subject_id' in item for item in triples)
    )


def _safe_mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def normalize_extraction_result_to_triple_payload(extraction_result: Mapping[str, Any]) -> dict[str, Any]:
    """Convert frontend/backend extraction output into the canonical KG pipeline payload."""
    if _is_canonical_triple_payload(extraction_result):
        return {
            **dict(extraction_result),
            'generatedAt': extraction_result.get('generatedAt') or datetime.now().isoformat(timespec='seconds'),
        }

    legacy_triples = extraction_result.get('triples')
    legacy_entities = extraction_result.get('entities')
    if isinstance(legacy_entities, list) and isinstance(legacy_triples, list) and legacy_triples:
        first_triple = legacy_triples[0]
        if isinstance(first_triple, Mapping) and {'subject', 'predicate', 'object'}.issubset(first_triple.keys()):
            entity_by_id = {
                str(item.get('id') or '').strip(): dict(item)
                for item in legacy_entities
                if isinstance(item, Mapping) and str(item.get('id') or '').strip()
            }
            relations: dict[tuple[str, str, str], dict[str, Any]] = {}
            triples: list[dict[str, Any]] = []
            for index, row in enumerate(legacy_triples):
                if not isinstance(row, Mapping):
                    continue
                subject_id = str(row.get('subject') or '').strip()
                predicate = str(row.get('predicate') or '').strip()
                object_id = str(row.get('object') or '').strip()
                subject = entity_by_id.get(subject_id)
                obj = entity_by_id.get(object_id)
                if not subject or not obj or not predicate:
                    continue
                subject_type = str(subject.get('type') or '').strip()
                object_type = str(obj.get('type') or '').strip()
                relation_key = (predicate, subject_type, object_type)
                if relation_key not in relations:
                    relations[relation_key] = {
                        'id': _stable_id('R', *relation_key),
                        'name': predicate,
                        'subject_type': subject_type,
                        'object_type': object_type,
                    }
                relation_id = relations[relation_key]['id']
                triples.append(
                    {
                        'id': str(row.get('id') or '') or _stable_id('T', subject_id, relation_id, object_id, index),
                        'subject_id': subject_id,
                        'predicate_id': relation_id,
                        'object_id': object_id,
                        'properties': _safe_mapping(row.get('properties') or row.get('attributes') or {}),
                    }
                )
            return {
                **{key: value for key, value in dict(extraction_result).items() if key not in {'relations', 'triples'}},
                'generatedAt': extraction_result.get('generatedAt') or datetime.now().isoformat(timespec='seconds'),
                'entities': [
                    {
                        **dict(item),
                        'properties': _safe_mapping(item.get('properties') or item.get('attributes') or {}),
                    }
                    for item in legacy_entities
                    if isinstance(item, Mapping)
                ],
                'relations': list(relations.values()),
                'triples': triples,
            }

    triple_rows = extraction_result.get('tripleRows')
    if not isinstance(triple_rows, list):
        raise ValueError('抽取结果中没有可导入的 tripleRows。')

    file_name = str(extraction_result.get('fileName') or '').strip()
    source_type = str(extraction_result.get('sourceType') or '').strip()
    entity_index: dict[tuple[str, str], dict[str, Any]] = {}
    relation_index: dict[tuple[str, str, str], dict[str, Any]] = {}
    triples: list[dict[str, Any]] = []
    seen_triples: set[tuple[str, str, str]] = set()
    skipped_rows = 0

    def ensure_entity(name: str, entity_type: str, scope: str = '') -> str:
        clean_name = str(name or '').strip()
        clean_type = str(entity_type or '').strip() or '未知类型'
        if not clean_name:
            return ''
        clean_scope = str(scope or '').strip()
        key = (clean_type, clean_name, clean_scope)
        if key not in entity_index:
            entity_index[key] = {
                'id': _stable_id('E', clean_type, clean_name, clean_scope),
                'name': clean_name,
                'type': clean_type,
                'properties': {
                    'source_file': file_name,
                    'source_type': source_type,
                },
            }
        return str(entity_index[key]['id'])

    def ensure_relation(name: str, subject_type: str, object_type: str) -> str:
        clean_name = str(name or '').strip()
        clean_subject_type = str(subject_type or '').strip() or '未知类型'
        clean_object_type = str(object_type or '').strip() or '未知类型'
        if not clean_name:
            return ''
        key = (clean_name, clean_subject_type, clean_object_type)
        if key not in relation_index:
            relation_index[key] = {
                'id': _stable_id('R', clean_name, clean_subject_type, clean_object_type),
                'name': clean_name,
                'subject_type': clean_subject_type,
                'object_type': clean_object_type,
                'properties': {
                    'source_file': file_name,
                    'source_type': source_type,
                },
            }
        return str(relation_index[key]['id'])

    attribute_groups: dict[tuple[str, str, str, str, str], list[str]] = {}
    normal_rows: list[tuple[str, str, str, str, str, str, str]] = []

    # Preserve standalone facts; attribute nodes are rebuilt below with
    # their existing grouping semantics.
    if source_type in {'table', 'image'}:
        for entity in extraction_result.get('entities', []):
            entity_type = str(entity.get('type') or '')
            if entity_type not in ATTRIBUTE_TYPES and entity_type not in ATTRIBUTE_RELATION_NAMES:
                ensure_entity(entity.get('name', ''), entity_type, entity.get('scope', ''))

    for row in triple_rows:
        if not isinstance(row, Mapping):
            skipped_rows += 1
            continue
        subject = str(row.get('subject') or '').strip()
        predicate = str(row.get('predicate') or '').strip()
        obj = str(row.get('object') or '').strip()
        subject_type = str(row.get('subjectType') or row.get('subject_type') or '').strip()
        object_type = str(row.get('objectType') or row.get('object_type') or '').strip()
        subject_scope = str(row.get('subjectScope') or row.get('subject_scope') or '').strip()
        object_scope = str(row.get('objectScope') or row.get('object_scope') or '').strip()
        if not subject or not predicate or not obj:
            skipped_rows += 1
            continue

        if object_type in ATTRIBUTE_TYPES or predicate in ATTRIBUTE_RELATION_NAMES or object_type in ATTRIBUTE_RELATION_NAMES:
            grouped_type = object_type if object_type not in ATTRIBUTE_TYPES else predicate
            grouped_type = grouped_type if grouped_type in ATTRIBUTE_RELATION_NAMES else object_type
            group_key = (subject_type, subject, subject_scope, predicate, grouped_type)
            values = attribute_groups.setdefault(group_key, [])
            if obj not in values:
                values.append(obj)
            continue

        normal_rows.append((subject, subject_type, subject_scope, predicate, obj, object_type, object_scope))

    for subject, subject_type, subject_scope, predicate, obj, object_type, object_scope in normal_rows:
        subject_id = ensure_entity(subject, subject_type, subject_scope)
        object_id = ensure_entity(obj, object_type, object_scope)
        relation_id = ensure_relation(predicate, subject_type, object_type)
        triple_key = (subject_id, relation_id, object_id)
        if not subject_id or not object_id or not relation_id or triple_key in seen_triples:
            continue
        seen_triples.add(triple_key)
        triples.append(
            {
                'id': _stable_id('T', *triple_key),
                'subject_id': subject_id,
                'predicate_id': relation_id,
                'object_id': object_id,
                'properties': {
                    'source_file': file_name,
                    'source_type': source_type,
                },
            }
        )

    for (subject_type, subject, subject_scope, predicate, object_type), values in attribute_groups.items():
        clean_values = [value for value in values if value]
        if not clean_values:
            continue
        obj = ' / '.join(clean_values)
        scope = f'{subject_type}:{subject}:{predicate}'
        subject_id = ensure_entity(subject, subject_type, subject_scope)
        object_id = ensure_entity(obj, object_type, scope=scope)
        relation_id = ensure_relation(predicate, subject_type, object_type)
        triple_key = (subject_id, relation_id, object_id)
        if not subject_id or not object_id or not relation_id or triple_key in seen_triples:
            continue
        seen_triples.add(triple_key)
        triples.append(
            {
                'id': _stable_id('T', *triple_key),
                'subject_id': subject_id,
                'predicate_id': relation_id,
                'object_id': object_id,
                'properties': {
                    'source_file': file_name,
                    'source_type': source_type,
                },
            }
        )

    payload = {
        'fileName': file_name,
        'sourceType': source_type,
        'generatedAt': datetime.now().isoformat(timespec='seconds'),
        'entities': list(entity_index.values()),
        'relations': list(relation_index.values()),
        'triples': triples,
        'metadata': {
            'source': 'backend_extraction',
            'input_triple_rows': len(triple_rows),
            'skipped_rows': skipped_rows,
        },
    }
    return payload


def _safe_file_stem(file_name: str) -> str:
    stem = Path(file_name or 'kg_build').stem.strip() or 'kg_build'
    safe = []
    for ch in stem:
        if ch.isalnum() or ch in {'-', '_'} or '\u4e00' <= ch <= '\u9fff':
            safe.append(ch)
        else:
            safe.append('_')
    return ''.join(safe).strip('_') or 'kg_build'


def _compact_pipeline_summary(summary: Mapping[str, Any]) -> dict[str, Any]:
    write = summary.get('write') if isinstance(summary.get('write'), Mapping) else {}
    linking = summary.get('linking') if isinstance(summary.get('linking'), Mapping) else {}
    index = summary.get('index') if isinstance(summary.get('index'), Mapping) else {}
    postprocess = summary.get('postprocess') if isinstance(summary.get('postprocess'), Mapping) else {}
    writeback = linking.get('writeback') if isinstance(linking.get('writeback'), Mapping) else {}
    return {
        'write': {
            'input_entities': write.get('input_entities', 0),
            'input_relations': write.get('input_relations', 0),
            'input_triples': write.get('input_triples', 0),
            'created_nodes': write.get('created_nodes', 0),
            'matched_nodes': write.get('matched_nodes', 0),
            'created_relationships': write.get('created_relationships', 0),
            'matched_relationships': write.get('matched_relationships', 0),
            'version': write.get('version'),
            'warnings': write.get('warnings', []),
        },
        'linking': {
            'mode': linking.get('mode', 'ml'),
            'status': linking.get('status'),
            'input_nodes': linking.get('input_nodes', 0),
            'output_nodes': linking.get('output_nodes', 0),
            'input_edges': linking.get('input_edges', 0),
            'output_edges': linking.get('output_edges', 0),
            'merge_edge_count': linking.get('merge_edge_count', 0),
            'added_edge_count': linking.get('added_edge_count', 0),
            'writeback': writeback,
        },
        'index': {
            'node_count': index.get('node_count', 0),
            'artifact_dir': index.get('artifact_dir'),
        },
        'postprocess': {
            'status': postprocess.get('status'),
            'error': postprocess.get('error'),
        } if postprocess else None,
    }


def build_kg_from_extraction_result(
    extraction_result: Mapping[str, Any],
    *,
    neo4j_overrides: Mapping[str, Any] | None = None,
    artifact_dir: str | Path | None = None,
    report_dir: str | Path | None = None,
    record_version: bool = True,
    link_knowledge: bool = True,
    graph_database: str | None = None,
    table_reference: tuple | None = None,
) -> dict[str, Any]:
    report_stage('prepare')
    payload = normalize_extraction_result_to_triple_payload(extraction_result)
    payload['linkKnowledge'] = link_knowledge
    if not payload.get('triples') and not payload.get('entities'):
        log.info('import.no_data')
        return {
            'status': 'skipped',
            'reason': '没有可写入知识图谱的节点或关系。',
            'payloadCounts': {'entities': 0, 'relations': 0, 'triples': 0},
        }

    from kg_tool.pipeline import ingest_triples_link_and_index

    database = validate_database_name(graph_database or request_graph_database())
    # Keep non-Neo4j artifacts segregated as well: a version rollback or an
    # embedding rebuild for one product model must never affect another one.
    target_artifact_dir = Path(artifact_dir or graph_index_dir(database))
    target_report_dir = Path(report_dir or graph_report_dir(database))
    target_report_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    report_path = target_report_dir / f'{_safe_file_stem(str(payload.get("fileName") or ""))}_{timestamp}.json'

    report_stage('wait')
    sample = None
    with graph_operation_lock(database):
        config = get_neo4j_config(neo4j_overrides, database=database)
        summary = ingest_triples_link_and_index(
            payload,
            neo4j_config=config,
            artifact_dir=target_artifact_dir,
            report_path=report_path,
            record_version=record_version,
            version_history_path=graph_version_history_path(database),
            max_versions=None,  # Keep ontology snapshots and undo records across pages.
            link_knowledge=link_knowledge,
        )
        touch_graph(database)
        if table_reference is not None:
            # 保持同一图谱的写锁直到读回结束，避免下一批导入改写来源行号。
            try:
                report_stage('sampleRecall')
                sample = verify_sample(config, table_reference, summary['write'], payload)
            except Exception:
                log.exception('import.sample_recall_failed')
                sample = {'status': 'unavailable', 'recall': None}
    write = summary['write']
    linking = summary.get('linking') or {}
    log.info('import.finished', extra={'details': {
        'outcome': 'partial' if summary.get('postprocess') else 'ok',
        'nodes_created': write.get('created_nodes'), 'relationships_created': write.get('created_relationships'),
        'link_status': linking.get('status'), 'links_created': (linking.get('writeback') or {}).get('created_relationships'),
        'version': (write.get('version') or {}).get('versionLabel'),
    }})
    return {
        'status': 'ok',
        'graphDatabase': database,
        **({'sampleMetrics': sample} if sample is not None else {}),
        'reportPath': str(report_path.relative_to(PROJECT_ROOT)).replace('\\', '/'),
        'payloadCounts': {
            'entities': len(payload.get('entities', [])),
            'relations': len(payload.get('relations', [])),
            'triples': len(payload.get('triples', [])),
        },
        'summary': _compact_pipeline_summary(summary),
    }


def build_kg_from_extraction_result_safe(
    extraction_result: Mapping[str, Any],
    **kwargs: Any,
) -> dict[str, Any]:
    try:
        return build_kg_from_extraction_result(extraction_result, **kwargs)
    except Exception as exc:
        log.exception('import.build_failed')
        try:
            payload_counts = _payload_counts(normalize_extraction_result_to_triple_payload(extraction_result))
        except Exception:
            payload_counts = {'entities': 0, 'relations': 0, 'triples': 0}
        return {
            'status': 'failed',
            'error': str(exc),
            'payloadCounts': payload_counts,
        }


def _payload_counts(payload: Any) -> dict[str, int]:
    if not isinstance(payload, Mapping):
        return {'entities': 0, 'relations': 0, 'triples': 0}
    return {
        'entities': len(payload.get('entities', []) if isinstance(payload.get('entities'), list) else []),
        'relations': len(payload.get('relations', []) if isinstance(payload.get('relations'), list) else []),
        'triples': len(payload.get('triples', []) if isinstance(payload.get('triples'), list) else []),
    }


def _edit_details(edit):
    fields = []
    for item in edit['nodes']:
        before = (item['before'] or {}).get('properties', {})
        after = (item['after'] or {}).get('properties', {})
        for key in sorted(before.keys() | after.keys()):
            if key in {'searchText', 'updated_at', 'created_at', 'id', 'created_from',
                       'source_file', 'source_type', 'source_rows', 'source_sheet', 'key',
                       'ontology_id', 'ontology_version', 'ontology_type_id'}:
                continue
            if before.get(key) != after.get(key) or type(before.get(key)) != type(after.get(key)):
                fields.append({
                    'node': before.get('name') or after.get('name', ''),
                    'field': '节点名称' if key == 'name' else key.removeprefix('属性.'),
                    'before': before.get(key), 'after': after.get(key),
                })
    return {
        'fields': fields,
        'relationships': [
            {key: edge[key] for key in ('sourceName', 'targetName', 'relation', 'created')}
            for edge in edit['relationships']
        ],
    }


def _updated_count(summary, changes_key, matched_key):
    if changes_key not in summary:
        return summary.get(matched_key, 0)
    return sum(not item.get('created') and item.get('before') != item.get('after')
               for item in summary[changes_key])


def version_record_summary(record: Mapping[str, Any], *, details=True) -> dict[str, Any]:
    payload = record.get('payload') if isinstance(record.get('payload'), Mapping) else {}
    write_summary = record.get('write_summary') if isinstance(record.get('write_summary'), Mapping) else {}
    edit = write_summary.get('graph_edit')
    ontology = payload.get('ontology') if isinstance(payload.get('ontology'), Mapping) else {}
    number = record.get('version_number', 1)
    result = {
        'versionId': record.get('version_id', ''),
        'versionNumber': number,
        'versionLabel': f'V{number}',
        'title': payload.get('title', '图谱编辑') if edit else '图谱构建',
        'ontologyId': ontology.get('id') or payload.get('ontologyId'),
        'ontologyName': ontology.get('name', ''),
        'ontologyVersion': ontology.get('version') or payload.get('ontologyVersion'),
        'createdAt': record.get('created_at', ''),
        'fileName': payload.get('fileName') or payload.get('file_name') or '',
        'sourceType': payload.get('sourceType') or payload.get('source_type') or '',
        'counts': _payload_counts(payload),
        'write': {
            'createdNodes': write_summary.get('created_nodes', 0),
            'matchedNodes': write_summary.get('matched_nodes', 0),
            'createdRelationships': write_summary.get('created_relationships', 0) + sum(
                bool(change.get('created')) for change in write_summary.get('link_relationship_changes', [])
            ),
            'matchedRelationships': write_summary.get('matched_relationships', 0),
            'updatedNodes': _updated_count(write_summary, 'entity_changes', 'matched_nodes'),
            'updatedRelationships': _updated_count(write_summary, 'relationship_changes', 'matched_relationships'),
            'warnings': write_summary.get('warnings', []),
        },
    }
    if edit:
        nodes, edges = edit['nodes'], edit['relationships']
        result['action'] = payload.get('action')
        result['write'].update(
            createdNodes=sum(n['before'] is None for n in nodes),
            deletedNodes=sum(n['after'] is None for n in nodes),
            updatedNodes=sum(n['before'] is not None and n['after'] is not None for n in nodes),
            createdRelationships=sum(edge['created'] for edge in edges),
            deletedRelationships=sum(not edge['created'] for edge in edges),
        )
        if details:
            result['changes'] = _edit_details(edit)
            result['operator'] = payload.get('operator', '')
    return result


def list_kg_versions(
    limit: int = DEFAULT_MAX_VERSIONS,
    *,
    graph_database: str | None = None,
    offset: int = 0,
) -> dict[str, Any]:
    database = validate_database_name(graph_database or request_graph_database())
    versions = list_triple_versions(history_path=graph_version_history_path(database))
    limited = list(reversed(versions))[offset:offset + limit]
    names = {}
    for record in versions:
        payload = record.get('payload')
        ontology = payload.get('ontology') if isinstance(payload, Mapping) else None
        if isinstance(ontology, Mapping):
            names[ontology.get('id'), ontology.get('version')] = ontology.get('name', '')
    summaries = [version_record_summary(item) for item in limited]
    for item in summaries:
        if not item['ontologyName']:
            item['ontologyName'] = names.get((item['ontologyId'], item['ontologyVersion']), '')
    return {
        'status': 'ok',
        'graphDatabase': database,
        'limit': limit,
        'total': len(versions),
        'latestVersionId': versions[-1]['version_id'] if versions else None,
        'versions': summaries,
    }


def rollback_latest_kg_version(
    *,
    graph_database: str | None = None,
    target_version_id: str | None = None,
    expected_latest_version_id: str | None = None,
) -> dict[str, Any]:
    from kg_tool.pipeline import rollback_latest_version_and_reindex

    database = validate_database_name(graph_database or request_graph_database())
    with graph_operation_lock(database):
        summary = rollback_latest_version_and_reindex(
            get_neo4j_config(database=database),
            artifact_dir=graph_index_dir(database),
            version_history_path=graph_version_history_path(database),
            target_version_id=target_version_id,
            expected_latest_version_id=expected_latest_version_id,
        )
        if summary.get('rollback', {}).get('rolled_back'):
            touch_graph(database)
        log.info('version.rollback_finished', extra={'details': {
            'rolled_back': bool(summary.get('rollback', {}).get('rolled_back')),
            'index_failed': bool(summary.get('postprocess')),
        }})
        history = list_kg_versions(graph_database=database)
    return {
        'status': 'ok',
        'graphDatabase': database,
        'summary': json.loads(json.dumps(summary, ensure_ascii=False, default=str)),
        'history': history,
    }


def save_kg_version_as_new_graph(
    version_id: object,
    graph_name: object,
    *,
    source_database: str | None = None,
) -> dict[str, Any]:
    """Rebuild the cumulative state at one recorded version in a new database."""
    source = validate_database_name(source_database or request_graph_database())
    requested_version = str(version_id or '').strip()
    requested_name = str(graph_name or '').strip()
    if not requested_version:
        raise ValueError('请选择需要另存的历史版本。')
    if not requested_name:
        raise ValueError('请输入新图谱名称。')

    with graph_operation_lock(source):
        return _save_kg_version_as_new_graph(source, requested_version, requested_name)


def _save_kg_version_as_new_graph(source: str, requested_version: str, requested_name: str) -> dict[str, Any]:
    versions = list_triple_versions(history_path=graph_version_history_path(source))
    target_index = next(
        (
            index
            for index, record in enumerate(versions)
            if isinstance(record, Mapping) and str(record.get('version_id') or '') == requested_version
        ),
        -1,
    )
    if target_index < 0:
        raise ValueError('指定历史版本不存在，请刷新版本列表后重试。')

    selected_versions = [
        dict(record)
        for record in versions[:target_index + 1]
        if isinstance(record, Mapping)
    ]
    newer_versions = [
        dict(record)
        for record in versions[target_index + 1:]
        if isinstance(record, Mapping)
    ]
    created_graph = create_registered_graph(
        requested_name,
        f"由图谱 {source} 的历史版本 V{selected_versions[-1]['version_number']} 另存",
    )
    target_database = str(created_graph['database'])
    try:
        target_config = get_neo4j_config(database=target_database)
        clone_summary = _clone_neo4j_database_contents(source, target_database)
        rollback_summaries = [
            rollback_triple_version_record(
                target_config,
                record,
                element_id_map=clone_summary['elementIdMap'],
            )
            for record in reversed(newer_versions)
        ]

        target_versions = [
            remap_version_nodes(record, clone_summary['elementIdMap'])
            for record in selected_versions
        ]

        save_cloned_history(graph_version_history_path(target_database), target_versions)

        index_summary: dict[str, Any]
        try:
            from kg_tool.indexing import build_semantic_index
            from kg_tool.neo4j_graph import load_graph_from_neo4j

            snapshot = load_graph_from_neo4j(target_config)
            index_artifacts = build_semantic_index(snapshot, artifact_dir=graph_index_dir(target_database))
            index_summary = {
                'status': 'ok',
                'nodeCount': len(index_artifacts.node_order),
                'artifactDir': str(graph_index_dir(target_database)),
            }
        except Exception as exc:
            log.exception('version.save_as_index_failed', extra={'details': {'target_graph': target_database}})
            index_summary = {'status': 'skipped', 'error': str(exc)}

        touch_graph(target_database)
        log.info('version.saved_as', extra={'details': {
            'target_graph': target_database, 'versions': len(selected_versions), 'index': index_summary['status'],
        }})
        return {
            'status': 'ok',
            'message': '历史版本已另存为新图谱。',
            'sourceDatabase': source,
            'sourceVersionId': requested_version,
            'copiedVersions': len(selected_versions),
            'rolledBackVersions': len(newer_versions),
            'graph': graph_summary(created_graph),
            'copy': {
                'nodes': clone_summary['nodeCount'],
                'relationships': clone_summary['relationshipCount'],
                'rollback': rollback_summaries,
            },
            'index': index_summary,
        }
    except Exception:
        try:
            delete_registered_graph(target_database)
        except Exception:
            log.exception('version.cleanup_failed', extra={'details': {'target_graph': target_database}})
        raise
