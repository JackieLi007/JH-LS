"""Ontology-driven table preview and extraction. Preview never writes graph data."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import posixpath
import re
import secrets
import unicodedata
import zipfile
from contextlib import contextmanager
from difflib import SequenceMatcher
from pathlib import Path
from uuid import UUID
from xml.etree import ElementTree as ET

from itsdangerous import BadSignature, URLSafeTimedSerializer

from backend.ontology_attributes import attribute_property_key, convert_attribute_value
from backend.ontology_routes import detail, locked_ontology_dir, read_record, write_record
from backend.table_extract_service import _load_rocket_fault_namespace, _parse_component_reasons
from kg_tool.progress import tracked

PROJECT_ROOT = Path(__file__).resolve().parents[1]
RESULT_DIR = PROJECT_ROOT / 'artifacts' / 'table_extractions'
RUNTIME_SECRET = secrets.token_urlsafe(32)
NS = {'s': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
REL_NS = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'


def _serializer():
    return URLSafeTimedSerializer(os.environ.get('AUTH_SECRET_KEY') or RUNTIME_SECRET, salt='ontology-table-preview')


def load_ontology(ontology_id: str, version=None) -> dict:
    try:
        identifier = str(UUID(str(ontology_id)))
        number = int(version) if version not in (None, '') else None
    except (ValueError, TypeError) as exc:
        raise ValueError('请选择有效的本体及版本。') from exc
    with locked_ontology_dir() as directory:
        record = read_record(directory / f'{identifier}.json')
    selected = detail(record, number)
    snapshot = selected['version']
    if not snapshot['nodeTypes']:
        raise ValueError('所选本体没有节点类型，请先在本体构建中定义并保存。')
    return {'id': identifier, 'name': selected['name'], 'version': snapshot['number'],
            'nodeTypes': snapshot['nodeTypes'], 'relationTypes': snapshot['relationTypes']}


def _column_index(reference):
    number = 0
    for letter in re.match(r'[A-Za-z]+', reference)[0].upper():
        number = number * 26 + ord(letter) - 64
    return number - 1


def read_table(file_name: str, content: bytes, sheet='', header_row=1, header_depth=1) -> dict:
    try:
        header_row, header_depth = int(header_row), int(header_depth)
    except (ValueError, TypeError) as exc:
        raise ValueError('表头起始行和行数必须是整数。') from exc
    if header_row < 1 or not 1 <= header_depth <= 10:
        raise ValueError('表头起始行须大于 0，表头行数须为 1 至 10。')
    suffix = Path(file_name).suffix.lower()
    grid, merges, sheets = {}, [], []
    if suffix == '.csv':
        try:
            text = content.decode('utf-8-sig')
        except UnicodeDecodeError:
            text = content.decode('gb18030')
        try:
            dialect = csv.Sniffer().sniff(text[:8192], delimiters=',;\t')
        except csv.Error:
            dialect = csv.excel
        grid = {i: {j: value.strip() for j, value in enumerate(row)}
                for i, row in enumerate(csv.reader(io.StringIO(text), dialect), 1)}
        sheet = ''
    elif suffix == '.xlsx':
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as workbook:
                root = ET.fromstring(workbook.read('xl/workbook.xml'))
                links = {item.attrib['Id']: item.attrib['Target'] for item in
                         ET.fromstring(workbook.read('xl/_rels/workbook.xml.rels'))}
                definitions = root.findall('s:sheets/s:sheet', NS)
                sheets = [item.attrib['name'] for item in definitions]
                sheet = sheet or (sheets[0] if sheets else '')
                selected = next((item for item in definitions if item.attrib['name'] == sheet), None)
                if selected is None:
                    raise ValueError('所选工作表不存在。')
                target = links[selected.attrib[f'{{{REL_NS}}}id']]
                target = target.lstrip('/') if target.startswith('/') else posixpath.normpath('xl/' + target)
                strings = []
                if 'xl/sharedStrings.xml' in workbook.namelist():
                    strings = [''.join(item.itertext()) for item in
                               ET.fromstring(workbook.read('xl/sharedStrings.xml')).findall('s:si', NS)]
                worksheet = ET.fromstring(workbook.read(target))
                for row in worksheet.findall('s:sheetData/s:row', NS):
                    cells = {}
                    for cell in row.findall('s:c', NS):
                        raw = cell.findtext('s:v', '', NS)
                        kind = cell.attrib.get('t')
                        if kind == 's':
                            raw = strings[int(raw)] if raw else ''
                        elif kind == 'inlineStr':
                            raw = ''.join(item.text or '' for item in cell.findall('.//s:t', NS))
                        cells[_column_index(cell.attrib['r'])] = raw.strip()
                    grid[int(row.attrib['r'])] = cells
                merges = [item.attrib['ref'] for item in worksheet.findall('s:mergeCells/s:mergeCell', NS)]
        except (zipfile.BadZipFile, KeyError, ET.ParseError) as exc:
            raise ValueError('无法读取 Excel，请用 Excel 另存为标准 .xlsx 文件。') from exc
    else:
        raise ValueError('本体表格抽取支持 .xlsx 和 .csv；旧版 .xls 请先另存为 .xlsx。')
    last_header = header_row + header_depth - 1
    # Fill merged header cells only; never propagate data values between records.
    for span in merges:
        start, end = span.split(':') if ':' in span else (span, span)
        r1, r2 = int(re.search(r'\d+', start)[0]), int(re.search(r'\d+', end)[0])
        if not header_row <= r1 <= last_header:
            continue
        c1, c2 = _column_index(start), _column_index(end)
        value = grid.get(r1, {}).get(c1, '')
        for row_number in range(r1, min(r2, last_header) + 1):
            for column in range(c1, c2 + 1):
                grid.setdefault(row_number, {})[column] = value
    columns = sorted({column for row in range(header_row, last_header + 1)
                      for column, value in grid.get(row, {}).items() if value})
    headers = []
    for column in columns:
        parts = list(dict.fromkeys(grid.get(row, {}).get(column, '')
                                  for row in range(header_row, last_header + 1)))
        headers.append({'columnId': f'c{column}', 'columnIndex': column,
                        'header': ' / '.join(part for part in parts if part)})
    if not headers:
        raise ValueError('所选表头行为空，请调整表头起始行。')
    rows = [{'rowNumber': number, 'values': {f'c{column}': values.get(column, '') for column in columns}}
            for number, values in sorted(grid.items()) if number > last_header
            and any(values.get(column, '') for column in columns)]
    return {'headers': headers, 'rows': rows, 'sheets': sheets, 'sheet': sheet,
            'headerRow': header_row, 'headerDepth': header_depth}


def _normal(value):
    return re.sub(r'[\W_]+', '', unicodedata.normalize('NFKC', value).casefold())


def _level(value):
    for level, names in [('组件', ('零部组件', '零部件', '组件')), ('单机', ('单机',)),
                         ('系统', ('系统',)), ('总体', ('总体',))]:
        if any(name in value for name in names):
            return level
    return ''


def _score(header, name):
    left, right = _normal(header), _normal(name)
    if left == right:
        return 1.0, '精确匹配'
    if {left, right} == {'高一层次影响', '高一层级影响'}:
        return .99, '模糊匹配'
    aliases = {'系统树节点': '单机', '功能': '单机功能', '故障模式名称': '单机级故障模式',
               '故障原因': '组件级故障模式', '高一层级影响': '系统级故障模式',
               '高一层次影响': '系统级故障模式', '最终影响': '总体级故障模式',
               '任务阶段': '发生阶段', '发生概率等级': '发生概率', '严重度等级': '严酷度等级'}
    if aliases.get(left) == right:
        return .96, '领域别名'
    if _level(left) and _level(right) and _level(left) != _level(right):
        return 0, '层级不同'
    left = re.sub(r'(组件|单机|系统|总体)级', r'\1', left)
    right = re.sub(r'(组件|单机|系统|总体)级', r'\1', right)
    if left == right:
        return .99, '模糊匹配'
    left, right = left.replace('零部组件', '组件'), right.replace('零部组件', '组件')
    if left == right:
        return .95, '名称规范化'
    return round(SequenceMatcher(None, left, right).ratio() * .9, 3), '模糊匹配'


def targets_for(ontology):
    targets = []
    for node in ontology['nodeTypes']:
        targets.append({'key': f"node:{node['id']}", 'kind': 'node', 'nodeTypeId': node['id'],
                        'name': node['name'], 'label': node['name']})
        for index, attribute in enumerate(node.get('attributes', [])):
            targets.append({'key': f"attr:{node['id']}:{index}", 'kind': 'attribute',
                            'nodeTypeId': node['id'], 'attributeName': attribute['name'],
                            'attributeType': attribute['type'], 'name': attribute['name'],
                            'label': f"{node['name']} · 属性：{attribute['name']}"})
    return targets


def split_cell(value, type_name):
    if _normal(type_name).replace('级', '') == '组件故障模式':
        facts, unresolved = _parse_component_reasons(value)
        pairs = [(fact['owner'], fact['mode']) for fact in facts if not fact['alternative']]
        if any(fact['alternative'] for fact in facts):
            unresolved.append(value)
        return list(dict.fromkeys(pairs)), unresolved
    raw_pairs = _load_rocket_fault_namespace()['split_prefixed_texts'](value)
    return (list(dict.fromkeys((owner, name) for owner, name in raw_pairs if owner and name)),
            [name or owner for owner, name in raw_pairs if not owner or not name])


def preview_table(file_name, content, ontology_id, graph_database, *, version=None,
                  sheet='', header_row=1, header_depth=1):
    ontology = load_ontology(ontology_id, version)
    table = read_table(file_name, content, sheet, header_row, header_depth)
    targets = targets_for(ontology)
    for column in table['headers']:
        scored = []
        for target in targets:
            options = [_score(column['header'], target['name']), _score(column['header'].split(' / ')[-1], target['name'])]
            score, reason = max(options)
            if score >= .55:
                scored.append({'targetKey': target['key'], 'score': score, 'reason': reason})
        scored.sort(key=lambda item: item['score'], reverse=True)
        best = scored[0] if scored else None
        unambiguous = best and best['score'] >= .78 and (len(scored) == 1 or best['score'] - scored[1]['score'] >= .08)
        selected = next((target for target in targets if unambiguous and target['key'] == best['targetKey']), None)
        owner_name = {'故障原因': '零部组件', '高一层级影响': '系统', '高一层次影响': '系统'}.get(column['header'])
        owner = next((node for node in ontology['nodeTypes'] if node['name'] == owner_name), None)
        samples = list(dict.fromkeys(row['values'][column['columnId']] for row in table['rows']
                                    if row['values'][column['columnId']]))[:3]
        pair_previews = {}
        for kind, type_name in [('component', '组件级故障模式'), ('generic', '')]:
            pairs, warnings = [], []
            for sample in samples:
                parsed, unresolved = split_cell(sample, type_name)
                pairs.extend({'owner': name, 'value': value} for name, value in parsed)
                warnings.extend(unresolved)
            pair_previews[kind] = {'samples': pairs, 'warnings': warnings}
        pair_kind = 'component' if selected and _normal(selected['name']).replace('级', '') == '组件故障模式' else 'generic'
        pair_preview = pair_previews[pair_kind]
        column.update(targetKey=best['targetKey'] if unambiguous else '', candidates=scored[:5],
                      matchReason=best['reason'] if unambiguous else ('存在多个候选，请选择' if best else '未匹配，请选择或忽略'),
                      samples=samples, pairSamples=pair_preview['samples'], pairWarnings=pair_preview['warnings'],
                      pairPreviews=pair_previews,
                      mode='pair' if selected and selected['kind'] == 'node' and owner else 'value',
                      ownerTypeId=owner['id'] if owner else '')
    snapshot = {'ontology': ontology, 'fileName': file_name, 'fileHash': hashlib.sha256(content).hexdigest(),
                'graphDatabase': graph_database, 'sheet': table['sheet'], 'headerRow': table['headerRow'],
                'headerDepth': table['headerDepth'], 'nonce': secrets.token_hex(16)}
    return {'sourceType': 'table', 'fileName': file_name, 'ontology': ontology, 'targets': targets,
            'headers': table['headers'], 'sheets': table['sheets'], 'sheet': table['sheet'],
            'headerRow': table['headerRow'], 'headerDepth': table['headerDepth'], 'rowCount': len(table['rows']),
            'previewToken': _serializer().dumps(snapshot)}


def verify_preview(token, file_name, content, graph_database):
    try:
        snapshot = _serializer().loads(token, max_age=7200)
    except (BadSignature, TypeError) as exc:
        raise ValueError('表头预览已失效，请重新识别表头并确认。') from exc
    if (snapshot['fileName'] != file_name or snapshot['fileHash'] != hashlib.sha256(content).hexdigest()
            or snapshot['graphDatabase'] != graph_database):
        raise ValueError('文件或目标图谱已改变，请重新识别表头并确认。')
    return snapshot


def _id(prefix, *parts):
    return prefix + hashlib.sha256(json.dumps(parts, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:28]


def extract_table(snapshot, content, mappings, relation_mappings):
    ontology = snapshot['ontology']
    table = read_table(snapshot['fileName'], content, snapshot['sheet'], snapshot['headerRow'], snapshot['headerDepth'])
    targets = {item['key']: item for item in targets_for(ontology)}
    types = {item['id']: item for item in ontology['nodeTypes']}
    columns = {item['columnId']: item for item in table['headers']}
    relations = {item['id']: item for item in ontology['relationTypes']}
    if not isinstance(mappings, list) or not isinstance(relation_mappings, list):
        raise ValueError('请提交确认后的列映射和关系映射列表。')
    active, mapping_ids, slots = [], set(), {}
    for item in mappings:
        if not isinstance(item, dict) or item.get('columnId') not in columns or item['columnId'] in mapping_ids:
            raise ValueError('列映射无效或重复，请重新识别表头。')
        mapping_ids.add(item['columnId'])
        if not item.get('targetKey'):
            continue
        if item['targetKey'] not in targets:
            raise ValueError('映射目标不属于本次确认的本体。')
        target = targets[item['targetKey']]
        mode = item.get('mode', 'value')
        if mode not in {'value', 'pair'} or mode == 'pair' and target['kind'] != 'node':
            raise ValueError('复合单元格拆分仅支持节点列。')
        if mode == 'pair' and (item.get('ownerTypeId') not in types or item['ownerTypeId'] == target['nodeTypeId']):
            raise ValueError('请为复合单元格选择不同的所属对象类型。')
        active.append({**item, 'mode': mode, 'target': target})
        if target['kind'] == 'node':
            slots[item['columnId']] = target['nodeTypeId']
            if mode == 'pair':
                slots[item['columnId'] + ':owner'] = item['ownerTypeId']
    if not slots:
        raise ValueError('至少需要选择一个节点列。')
    bindings, binding_seen = [], set()
    for binding in relation_mappings:
        if not isinstance(binding, dict):
            raise ValueError('关系映射无效。')
        relation = relations.get(binding.get('relationId'))
        source, target = binding.get('sourceColumnId'), binding.get('targetColumnId')
        if (not relation or slots.get(source) != relation['sourceType'] or slots.get(target) != relation['targetType']
                or source == target):
            raise ValueError('关系的起终点与本体定义不一致。')
        key = (relation['id'], source, target)
        if key in binding_seen:
            raise ValueError('关系映射不能重复。')
        binding_seen.add(key)
        bindings.append((relation, source, target))
    for item in active:
        if item['target']['kind'] == 'attribute' and slots.get(item.get('ownerColumnId')) != item['target']['nodeTypeId']:
            raise ValueError('请为属性列选择对应的所属节点列。')

    entities, triples, relation_rows, triple_rows, issues = {}, {}, {}, [], []
    def entity(name, type_id, owner='', source=None):
        identifier = _id('E', ontology['id'], type_id, name, owner)
        if identifier not in entities:
            entities[identifier] = {'id': identifier, 'name': name, 'type': types[type_id]['name'], 'scope': owner,
                                    'properties': {'ontology_id': ontology['id'], 'ontology_version': ontology['version'],
                                                   'ontology_type_id': type_id, 'source_file': snapshot['fileName'],
                                                   'source_sheet': snapshot['sheet'], 'source_type': 'table',
                                                   'owner': ' / '.join(entities[key]['name'] for key in owner.split('|') if key in entities),
                                                   'source_rows': []}}
        rows = entities[identifier]['properties']['source_rows']
        if source not in rows:
            rows.append(source)
        return identifier

    retained = 0
    for row in tracked(table['rows'], '行'):
        values, number, row_slots, omissions = row['values'], row['rowNumber'], {}, []
        def omit(column_id, reason):
            omissions.append({'field': columns[column_id]['header'], 'rawText': values[column_id], 'reason': reason})
        # Read ordinary nodes first, so failure nodes can be scoped to their owner.
        for item in sorted(active, key=lambda item: 1 if item['mode'] == 'pair' else
                           2 if any(word in item['target']['name'] for word in ('故障', '现象')) else 0):
            target, column_id = item['target'], item['columnId']
            if target['kind'] != 'node':
                continue
            value = values[column_id]
            row_slots[column_id] = []
            if not value:
                omit(column_id, '单元格为空，未生成节点')
                continue
            if item['mode'] == 'pair':
                pairs, unresolved = split_cell(value, target['name'])
                if unresolved or not pairs:
                    omit(column_id, '部分内容不明确或含“或”候选，未作为确定关系抽取；未猜测所属对象')
                owners = []
                for owner, name in pairs:
                    owner_id = entity(owner, item['ownerTypeId'], source=number)
                    owners.append(owner_id)
                    row_slots[column_id].append(entity(name, target['nodeTypeId'], owner_id, number))
                row_slots[column_id + ':owner'] = list(dict.fromkeys(owners))
            else:
                owner_values = []
                for relation, source, dest in bindings:
                    source_name = types[slots[source]]['name']
                    if (dest == column_id and source in row_slots
                            and any(word in target['name'] for word in ('故障', '现象'))
                            and not any(word in source_name for word in ('故障', '现象'))):
                        owner_values.extend(row_slots[source])
                owner = '|'.join(sorted(set(owner_values)))
                row_slots[column_id] = [entity(value, target['nodeTypeId'], owner, number)]
        for item in active:
            target, column_id = item['target'], item['columnId']
            if target['kind'] != 'attribute' or not values[column_id]:
                continue
            owners = row_slots.get(item.get('ownerColumnId'), [])
            if len(owners) != 1:
                omit(column_id, '所属节点为空或不唯一，未写入属性')
                continue
            try:
                value = convert_attribute_value(values[column_id], target['attributeType'])
            except ValueError:
                omit(column_id, f"属性值不符合本体类型：{target['attributeType']}")
                continue
            name = attribute_property_key(target['attributeName'])
            properties = entities[owners[0]]['properties']
            if name not in properties:
                properties[name] = value
            elif properties[name] != value:
                omit(column_id, '同一节点存在冲突属性值，保留首次值，请核对')
        for relation, source, dest in bindings:
            left, right = row_slots.get(source, []), row_slots.get(dest, [])
            pairs = []
            if len(left) == 1 or len(right) == 1:
                pairs = [(s, t) for s in left for t in right]
            elif left and right and source.removesuffix(':owner') == dest.removesuffix(':owner'):
                pairs = [(s, t) for s in left for t in right
                         if entities[s]['scope'] == t or entities[t]['scope'] == s]
            elif left and right:
                omit(dest.removesuffix(':owner'), '关系两端均包含多个实体，未生成笛卡尔积关系')
            for s, t in pairs:
                if s == t:
                    continue
                relation_id = _id('R', ontology['id'], relation['id'])
                relation_rows[relation_id] = {'id': relation_id, 'name': relation['name'],
                                              'subject_type': types[relation['sourceType']]['name'],
                                              'object_type': types[relation['targetType']]['name']}
                triple_id = _id('T', s, relation_id, t)
                if triple_id not in triples:
                    triples[triple_id] = {'id': triple_id, 'subject_id': s, 'predicate_id': relation_id, 'object_id': t,
                                          'properties': {'source_file': snapshot['fileName'], 'source_rows': [],
                                                         'ontology_relation_id': relation['id']}}
                    triple_rows.append({'subject': entities[s]['name'], 'subjectType': entities[s]['type'],
                                        'predicate': relation['name'], 'object': entities[t]['name'],
                                        'objectType': entities[t]['type']})
                triples[triple_id]['properties']['source_rows'].append(number)
        has_facts = any(row_slots.values())
        retained += int(has_facts)
        if omissions or not has_facts:
            issues.append({'rowNumber': number, 'machineName': '', 'status': 'partial' if has_facts else 'skipped',
                           'omissions': omissions, 'sourceRow': values})
    return {'sourceType': 'table', 'fileName': snapshot['fileName'], 'ontology': ontology,
            'ontologyConstrained': True, 'entities': list(entities.values()), 'relations': list(relation_rows.values()),
            'triples': list(triples.values()), 'tripleRows': triple_rows, 'appliedMappings': mappings,
            'relationMappings': relation_mappings, 'counts': {'entities': len(entities), 'relations': len(relation_rows),
                                                            'triples': len(triples)},
            'rowReport': {'inputRows': len(table['rows']), 'retainedRows': retained,
                          'skippedRows': len(table['rows']) - retained, 'issueRows': len(issues), 'rows': issues}}


@contextmanager
def confirmed_operation(token, mappings, relations, link_knowledge):
    """Serialize retries of a confirmed preview across workers; keep a durable receipt."""
    identifier = _id('', token, mappings, relations, link_knowledge)
    RESULT_DIR.mkdir(parents=True, exist_ok=True)
    with (RESULT_DIR / f'{identifier}.lock').open('a+b') as lock:
        lock.seek(0)
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            yield RESULT_DIR / f'{identifier}.json'
        finally:
            lock.seek(0)
            if os.name == 'nt':
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def save_result(path, result):
    write_record(path, result)
