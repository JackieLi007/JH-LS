
"""Resolve the ontology definitions used by a knowledge graph."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from backend.ontology_routes import OntologyError, locked_ontology_dir, read_record
from backend.ontology_table_service import load_ontology


LEGACY_ONTOLOGY_NAME = '智能排故知识图谱本体'
OBSERVED_ONTOLOGY_ID = 'observed-graph-types'


def graph_ontology_catalog(graph, versions, *, is_default=False):
    nodes = graph['nodes']
    definitions = {}
    for record in reversed(versions):
        payload = record.get('payload') if isinstance(record, Mapping) else None
        snapshot = payload.get('ontology') if isinstance(payload, Mapping) else None
        if isinstance(snapshot, Mapping) and snapshot.get('id') and snapshot.get('nodeTypes'):
            definitions.setdefault(snapshot['id'], snapshot)

    known_versions = {}
    for node in nodes:
        ontology_id = node.get('ontologyId')
        version = node.get('ontologyVersion')
        if ontology_id and isinstance(version, int) and version > 0:
            known_versions[ontology_id] = max(version, known_versions.get(ontology_id, 0))

    for ontology_id, version in known_versions.items():
        if ontology_id in definitions:
            continue
        try:
            definitions[ontology_id] = load_ontology(ontology_id, version)
        except (OntologyError, OSError, ValueError):
            continue

    if definitions:
        catalog = list(definitions.values())
        if known_versions.keys() - definitions.keys():
            catalog.append(_observed_ontology(graph, [
                node for node in nodes if node.get('ontologyId') not in definitions
            ]))
        legacy = len(catalog) == 1 and catalog[0]['name'] == LEGACY_ONTOLOGY_NAME
        return catalog, 'legacy' if legacy else 'defined'

    looks_legacy = not known_versions if nodes else is_default
    if looks_legacy or not nodes:
        saved = _saved_definitions()
        if not nodes:
            return saved, 'legacy' if looks_legacy else 'unassigned'
        builtin = next((ontology for ontology in saved if ontology['name'] == LEGACY_ONTOLOGY_NAME), None)
        if builtin:
            return [builtin], 'legacy'

    return [_observed_ontology(graph, nodes)], 'legacy' if looks_legacy else 'defined'


def _saved_definitions():
    definitions = []
    with locked_ontology_dir() as directory:
        for path in sorted(directory.glob('*.json')):
            try:
                record = read_record(path)
                snapshot = record['versions'][0]
            except (OntologyError, OSError, ValueError, KeyError, IndexError):
                continue
            if snapshot['nodeTypes']:
                definitions.append({
                    'id': record['id'], 'name': record['name'], 'version': snapshot['number'],
                    'nodeTypes': snapshot['nodeTypes'], 'relationTypes': snapshot['relationTypes'],
                })
    return definitions


def _observed_ontology(graph, nodes):
    labels_by_node = {node['id']: node['label'] for node in nodes if node['label']}
    labels = sorted(set(labels_by_node.values()))
    triples = set()
    for edge in graph['edges']:
        source = labels_by_node.get(edge['from'])
        target = labels_by_node.get(edge['to'])
        name = edge.get('rawRelationType') or edge['label']
        if source and target and name:
            triples.add((source, name, target))
    return {
        'id': OBSERVED_ONTOLOGY_ID,
        'name': '图谱现有类型',
        'version': None,
        'nodeTypes': [{'id': label, 'name': label} for label in labels],
        'relationTypes': [
            {'id': json.dumps([source, name, target], ensure_ascii=False), 'name': name,
             'sourceType': source, 'targetType': target}
            for source, name, target in sorted(triples)
        ],
    }


def node_type_in_ontology(node: Mapping[str, Any], ontology: Mapping[str, Any]) -> str:
    node_types = ontology['nodeTypes']
    if ontology['id'] == OBSERVED_ONTOLOGY_ID:
        return node['label'] if any(item['id'] == node['label'] for item in node_types) else ''

    node_ontology_id = node.get('ontologyId')
    if node_ontology_id:
        type_id = node.get('ontologyTypeId')
        if node_ontology_id == ontology['id'] and any(item['id'] == type_id for item in node_types):
            return type_id
        return ''

    names = {node['label'], node['level']}
    if ontology['name'] == LEGACY_ONTOLOGY_NAME:
        if '组件' in names:
            names.add('零部组件')
        if node['level'] == '功能':
            context = f"{node['name']} {node.get('owner', '')}"
            if '总体' in context:
                names.add('总体功能')
            elif '系统' in context:
                names.add('系统功能')
            elif '单机' in context or '单体' in context:
                names.add('单机功能')
            else:
                names.add('零部组件功能')

    return next((item['id'] for item in node_types if item['name'] in names), '')


def graph_node_ontology_type(node, catalog):
    declared = []
    observed = None
    for ontology in catalog:
        type_id = node_type_in_ontology(node, ontology)
        if not type_id:
            continue
        if ontology['id'] == OBSERVED_ONTOLOGY_ID:
            observed = (ontology['id'], type_id)
        else:
            declared.append((ontology['id'], type_id))
    if len(declared) == 1:
        return declared[0]
    return observed if not declared else None


def graph_node_attribute_definitions(node, versions, catalog=()):
    ontology_id = node.get('ontologyId')
    version = node.get('ontologyVersion')
    if ontology_id and isinstance(version, int) and version > 0:
        ontology = None
        for record in reversed(versions):
            payload = record.get('payload') if isinstance(record, Mapping) else None
            snapshot = payload.get('ontology') if isinstance(payload, Mapping) else None
            if isinstance(snapshot, Mapping) and snapshot.get('id') == ontology_id and snapshot.get('version') == version:
                ontology = snapshot
                break
        if ontology is None:
            try:
                ontology = load_ontology(ontology_id, version)
            except (OntologyError, OSError, ValueError):
                return []
        type_id = node.get('ontologyTypeId')
    else:
        assigned = graph_node_ontology_type(node, catalog)
        if not assigned:
            return []
        ontology_id, type_id = assigned
        ontology = next(item for item in catalog if item['id'] == ontology_id)
    return next((item.get('attributes', []) for item in ontology['nodeTypes'] if item['id'] == type_id), [])
