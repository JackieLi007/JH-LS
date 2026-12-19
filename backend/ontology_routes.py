"""Manage named ontology definitions and their JSON snapshots."""

import json
import os
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

from flask import Blueprint, jsonify, request

if os.name == 'nt':
    import msvcrt
else:
    import fcntl


ontology_api = Blueprint('ontologies', __name__, url_prefix='/api/ontologies')
DEFAULT_ONTOLOGY_DIR = Path(__file__).resolve().parent.parent / 'artifacts' / 'ontologies'
VERSION_LIMIT = 5


class OntologyError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


@ontology_api.errorhandler(OntologyError)
def handle_ontology_error(error):
    return jsonify(message=str(error)), error.status


@contextmanager
def locked_ontology_dir():
    directory = Path(os.environ.get('ONTOLOGY_STORAGE_DIR') or DEFAULT_ONTOLOGY_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    # Serialize naming checks and version writes across Flask workers.
    with (directory / '.lock').open('a+b') as lock:
        lock.seek(0)
        if os.name == 'nt':
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            yield directory
        finally:
            if os.name == 'nt':
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def read_record(path):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError as error:
        raise OntologyError('本体不存在。', 404) from error


def write_record(path, record):
    temporary_path = None
    try:
        with NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as output:
            temporary_path = Path(output.name)
            json.dump(record, output, ensure_ascii=False, indent=2)
            output.write('\n')
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def text_field(item, key, label):
    value = item.get(key)
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 120:
        raise OntologyError(f'{label}须为 1 至 120 个字符。')
    return value.strip()


def graph_items(payload, key, label, fields):
    items = payload.get(key)
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise OntologyError(f'{label}必须是对象列表。')
    normalized = [
        {field: text_field(item, field, title) for field, title in fields.items()}
        for item in items
    ]
    if len({item['id'] for item in normalized}) != len(normalized):
        raise OntologyError(f'{label}的 ID 不能重复。')
    return normalized


def read_attributes(node_type):
    items = node_type.get('attributes', [])
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise OntologyError('节点属性必须是对象列表。')
    attributes = [
        {'name': text_field(item, 'name', '属性名称'), 'type': text_field(item, 'type', '属性类型')}
        for item in items
    ]
    if len({attribute['name'].casefold() for attribute in attributes}) != len(attributes):
        raise OntologyError('同一节点类型的属性名称不能重复。')
    return attributes


def read_definition():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        raise OntologyError('请提交 JSON 对象。')
    name = text_field(payload, 'name', '本体名称')
    node_types = graph_items(payload, 'nodeTypes', '节点类型', {'id': '节点类型 ID', 'name': '节点类型名称'})
    for node_type, raw_node_type in zip(node_types, payload['nodeTypes']):
        attributes = read_attributes(raw_node_type)
        if attributes:
            node_type['attributes'] = attributes
    relation_types = graph_items(payload, 'relationTypes', '关系类型', {
        'id': '关系类型 ID', 'name': '关系类型名称', 'sourceType': '起点类型 ID', 'targetType': '终点类型 ID',
    })
    if len({node_type['name'].casefold() for node_type in node_types}) != len(node_types):
        raise OntologyError('节点类型名称不能重复。')
    type_ids = {node_type['id'] for node_type in node_types}
    if any(edge['sourceType'] not in type_ids or edge['targetType'] not in type_ids for edge in relation_types):
        raise OntologyError('关系类型的起点和终点均须引用当前本体的节点类型。')
    relation_keys = {(edge['sourceType'], edge['targetType'], edge['name']) for edge in relation_types}
    if len(relation_keys) != len(relation_types):
        raise OntologyError('相同起点类型、终点类型和名称的关系已存在。')
    return payload, name, {'nodeTypes': node_types, 'relationTypes': relation_types}


def ensure_unique_name(directory, name, current_id=None):
    for path in directory.glob('*.json'):
        if path.stem != current_id and read_record(path)['name'].casefold() == name.casefold():
            raise OntologyError('该本体名称已存在。请打开已有本体或换一个名称。', 409)


def add_version(record, definition):
    versions = record['versions']
    number = versions[0]['number'] + 1 if versions else 1
    snapshot = {
        'number': number,
        'savedAt': datetime.now(timezone.utc).isoformat(),
        **definition,
    }
    record['versions'] = [snapshot, *versions][:VERSION_LIMIT]


def summary(record):
    latest = record['versions'][0]
    return {
        'id': record['id'],
        'name': record['name'],
        'latestVersion': latest['number'],
        'updatedAt': latest['savedAt'],
    }


def detail(record, number=None):
    versions = record['versions']
    selected = versions[0] if number is None else next(
        (version for version in versions if version['number'] == number), None,
    )
    if selected is None:
        raise OntologyError('此版本已不存在，请重新打开本体。', 404)
    return {
        **summary(record),
        'versions': [{'number': version['number'], 'savedAt': version['savedAt']} for version in versions],
        'version': selected,
    }


@ontology_api.get('')
def list_ontologies():
    with locked_ontology_dir() as directory:
        records = [summary(read_record(path)) for path in directory.glob('*.json')]
    return jsonify(ontologies=sorted(records, key=lambda record: record['updatedAt'], reverse=True))


@ontology_api.post('')
def create_ontology():
    _, name, definition = read_definition()
    with locked_ontology_dir() as directory:
        ensure_unique_name(directory, name)
        record = {'id': str(uuid4()), 'name': name, 'versions': []}
        add_version(record, definition)
        write_record(directory / f"{record['id']}.json", record)
    return jsonify(detail(record)), 201


@ontology_api.get('/<uuid:ontology_id>')
def get_ontology(ontology_id):
    version = request.args.get('version')
    if version is not None and (not version.isascii() or not version.isdecimal() or len(version) > 12):
        raise OntologyError('版本号无效。')
    with locked_ontology_dir() as directory:
        record = read_record(directory / f'{ontology_id}.json')
    return jsonify(detail(record, int(version) if version is not None else None))


@ontology_api.put('/<uuid:ontology_id>')
def update_ontology(ontology_id):
    payload, name, definition = read_definition()
    expected_version = payload.get('expectedVersion')
    if type(expected_version) is not int or expected_version < 1:
        raise OntologyError('缺少有效的当前版本号，请重新打开本体。')
    with locked_ontology_dir() as directory:
        path = directory / f'{ontology_id}.json'
        record = read_record(path)
        latest = record['versions'][0]
        if latest['number'] != expected_version:
            raise OntologyError('本体已有更新，请重新打开后再保存。', 409)
        if record['name'] != name or any(latest[key] != value for key, value in definition.items()):
            ensure_unique_name(directory, name, record['id'])
            record['name'] = name
            add_version(record, definition)
            write_record(path, record)
    return jsonify(detail(record))
