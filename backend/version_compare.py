"""Read-only comparison of two saved graph states, using the existing undo journal."""
from __future__ import annotations

from functools import lru_cache

from backend.graph_registry import graph_operation_lock, graph_version_history_path, request_graph_database
from kg_tool.versioning import VersionHistoryConflict, list_triple_versions


PAGE_SIZE = 20
_INTERNAL = {
    'id', 'key', 'searchText', 'created_at', 'updated_at', 'updated_by', 'created_from',
    'source_file', 'source_sheet', 'source_type', 'source_rows', 'ontology_id',
    'ontology_version', 'ontology_type_id', 'ontology_relation_id',
}
_FIELDS = {
    'name': '名称', 'owner': '所属对象', 'description': '描述', 'aliases': '别名',
    'similarity_score': '相似度', 'strong_similarity_score': '强相似度',
    'structure_score': '结构得分', 'name_score': '名称得分', 'semantic_score': '语义得分',
    'graph_score': '图向量得分', 'attribute_score': '属性得分', 'evidence_count': '证据数',
}


def _props(snapshot):
    return (snapshot or {}).get('properties') or {}


def _labels(snapshot):
    return '、'.join(sorted((snapshot or {}).get('labels') or []))


def _name(snapshot, fallback):
    props = _props(snapshot)
    name = props.get('name') or props.get('名称') or fallback
    return f"{name}（{props['owner']}）" if props.get('owner') else str(name)


def _fields(before, after):
    fields = []
    if before is not None and after is not None and _labels(before) != _labels(after):
        fields.append({'field': '节点类型', 'before': _labels(before), 'after': _labels(after)})
    left, right = _props(before), _props(after)
    for key in sorted((left.keys() | right.keys()) - _INTERNAL):
        a, b = left.get(key), right.get(key)
        if a == b and type(a) is type(b):
            continue
        if key == 'name' and (before is None or after is None):
            continue
        fields.append({'field': _FIELDS.get(key, key.removeprefix('属性.')), 'before': a, 'after': b})
    return fields


def _matches(row, term):
    for key in ('type', 'name', 'source', 'target'):
        if term in str(row.get(key, '')).casefold():
            return True
    return any(term in str(value).casefold() for change in row['fields']
               for value in change.values() if value is not None)


def _changes(records, start, end):
    # Import records identify nodes by business ID. Graph edits and inferred
    # links use Neo4j element IDs. Resolve both before combining their changes.
    aliases, names, original_names = {}, {}, {}
    nodes, edges = {}, {}
    incomplete = []

    def fold(bucket, key, before, after):
        if key in bucket:
            before = bucket[key][0]
        bucket[key] = before, after

    for index, record in enumerate(records[:end + 1]):
        write = record.get('write_summary') or {}
        edit = write.get('graph_edit') or {}
        active = index > start
        if active and not edit:
            for collection, counts in (
                ('entity_changes', ('created_nodes', 'matched_nodes')),
                ('relationship_changes', ('created_relationships', 'matched_relationships')),
            ):
                if len(write.get(collection, [])) < sum(write.get(k, 0) for k in counts):
                    incomplete.append(f"V{record['version_number']}")
                    break
            if not any(key in write for key in ('entity_changes', 'relationship_changes', 'link_relationship_changes')):
                incomplete.append(f"V{record['version_number']}")

        element_ids = write.get('entity_element_ids') or {}
        for entity_id, element_id in element_ids.items():
            aliases[element_id] = entity_id
        for item in [*write.get('entity_changes', []), *edit.get('nodes', [])]:
            before, after = item.get('before'), item.get('after')
            snapshot = after or before or {}
            element = (element_ids.get(item.get('entity_id')) or item.get('element_id')
                       or item.get('id') or snapshot.get('element_id'))
            key = item.get('entity_id') or _props(snapshot).get('id') or aliases.get(element, element)
            if element:
                aliases[element] = key
            if active:
                if before is not None:
                    original_names.setdefault(key, _name(before, key))
                fold(nodes, key, before, after)
            names[key] = _name(snapshot, key)
        if index == start:
            original_names = names.copy()
        if not active:
            continue

        # One directed relationship per (source, type, target), as in the
        # importer's MERGE. A delete followed by a recreation may cancel out.
        for collection in ('relationship_changes', 'link_relationship_changes'):
            for item in write.get(collection, []):
                if collection == 'relationship_changes':
                    key = item.get('source_entity_id'), item.get('relation_name'), item.get('target_entity_id')
                else:
                    source, target = item.get('source_element_id'), item.get('target_element_id')
                    key = aliases.get(source, source), item.get('relation_name') or '相似', aliases.get(target, target)
                if not all(key) or ('after' not in item and not item.get('created')):
                    incomplete.append(f"V{record['version_number']}")
                    continue
                fold(edges, key, item.get('before'), item.get('after', {}))
        for edge in sorted(edit.get('relationships', []), key=lambda row: row['created']):
            source = aliases.get(edge['source'], edge['source'])
            target = aliases.get(edge['target'], edge['target'])
            names.setdefault(source, edge.get('sourceName') or source)
            names.setdefault(target, edge.get('targetName') or target)
            state = {'properties': edge.get('properties') or {}}
            key = source, edge['relation'], target
            fold(edges, key, None if edge['created'] else state, state if edge['created'] else None)

    rows = []
    for kind, changes in [('node', nodes), ('relationship', edges)]:
        for key, (before, after) in changes.items():
            if before is None and after is None:
                continue
            action = 'added' if before is None else 'deleted' if after is None else 'modified'
            fields = _fields(before, after)
            if action == 'modified' and not fields:
                continue
            row = {'kind': kind, 'action': action, 'fields': fields}
            if kind == 'node':
                snapshot = after or before
                row.update(name=_name(snapshot, key), type=_labels(snapshot) or '未分类', id=key)
            else:
                source, relation, target = key
                labels = original_names if action == 'deleted' else names
                row.update(source=labels.get(source, names.get(source, source)),
                           target=labels.get(target, names.get(target, target)), type=relation,
                           sourceId=source, targetId=target)
            rows.append(row)
    return rows, list(dict.fromkeys(incomplete))


@lru_cache(maxsize=1)
def _read_comparison(path, revision, version_ids, pair):
    # The file is atomically replaced when a version is saved or rolled back.
    # Keep only the most recent delta for paging and filtering large imports.
    records = list_triple_versions(history_path=path)
    selected = [i for i, record in enumerate(records) if record.get('version_id') in version_ids]
    if len(selected) != len(version_ids):
        raise VersionHistoryConflict('所选版本已不存在或不属于当前图谱，请刷新版本列表。')
    pairs = [(selected[0], selected[-1])]
    if len(selected) == 3:
        pairs.extend(zip(selected, selected[1:]))
    rows, incomplete = _changes(records, *pairs[pair])
    labels = [[f"V{records[i]['version_number']}" for i in span] for span in pairs]
    counts = {kind: dict(added=0, deleted=0, modified=0) for kind in ('node', 'relationship')}
    types = {kind: set() for kind in counts}
    for row in rows:
        counts[row['kind']][row['action']] += 1
        types[row['kind']].add(row['type'])
    return rows, labels, counts, {k: sorted(v) for k, v in types.items()}, incomplete


def compare_kg_versions(payload):
    if not isinstance(payload, dict):
        raise ValueError('无效的版本比较请求。')
    ids = payload.get('versionIds')
    if (not isinstance(ids, list) or len(ids) not in (2, 3)
            or not all(isinstance(i, str) and i.strip() for i in ids) or len(set(ids)) != len(ids)):
        raise ValueError('请选择 2 至 3 个不同的图谱版本。')
    pair, page = payload.get('pair', 0), payload.get('page', 1)
    if type(pair) is not int or pair not in range(1 if len(ids) == 2 else 3):
        raise ValueError('无效的比较区间。')
    if type(page) is not int or page < 1:
        raise ValueError('无效的页码。')
    kind, action = payload.get('kind', ''), payload.get('action', '')
    category, query = payload.get('type', ''), payload.get('query', '')
    if (kind not in ('', 'node', 'relationship') or action not in ('', 'added', 'deleted', 'modified')
            or not isinstance(category, str) or not isinstance(query, str) or len(query) > 200):
        raise ValueError('无效的筛选条件。')
    database = request_graph_database()
    path = graph_version_history_path(database)
    with graph_operation_lock(database):
        if not path.exists():
            raise VersionHistoryConflict('该图谱没有可比较的历史版本，请刷新版本列表。')
        stat = path.stat()
        revision = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
        rows, pairs, counts, types, incomplete = _read_comparison(path, revision, tuple(sorted(ids)), pair)

    term = query.strip().casefold()
    matches = [row for row in rows
               if (not kind or row['kind'] == kind) and (not action or row['action'] == action)
               and (not category or row['type'] == category)
               and (not term or _matches(row, term))]
    page = min(page, max(1, (len(matches) + PAGE_SIZE - 1) // PAGE_SIZE))
    offset = (page - 1) * PAGE_SIZE
    return {
        'graphDatabase': database, 'pairs': pairs, 'pair': pair, 'counts': counts, 'types': types,
        'incompleteVersions': incomplete, 'total': len(rows), 'filtered': len(matches),
        'page': page, 'pageSize': PAGE_SIZE, 'rows': matches[offset:offset + PAGE_SIZE],
    }
