"""独立的平面 FMEA 解析器；CSV/XLSX -> 项目三元组 JSON -> Neo4j。

python import_flat_fmea.py FMEA.xlsx --dry-run
python import_flat_fmea.py FMEA.xlsx --database kg-example
复用 kg_tool.triple_ingest 的节点写入、关系写入和版本记录，不增加依赖。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import posixpath
import re
from datetime import datetime
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parent
NS = {'a': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
ATTRIBUTES = ('功能', '故障原因', '任务阶段', '严酷度等级', '是否单点', '发生概率等级', '设计措施')
HEADERS = ('系统树节点', '故障模式名称', '高一层级影响', '最终影响', *ATTRIBUTES)
ALIASES = {
    '故障模式': '故障模式名称', '失效模式': '故障模式名称',
    '高一层次影响': '高一层级影响', '高一层影响': '高一层级影响',
    '高一层次': '高一层级影响', '高一层级': '高一层级影响',
    '严酷都等级': '严酷度等级', '严酷等级': '严酷度等级', '严重度等级': '严酷度等级',
    '发生概率': '发生概率等级', '发生阶段': '任务阶段',
    '是否单点故障': '是否单点', '单机名称': '系统树节点', '设备名称': '系统树节点',
}


def canonical(value: str) -> str:
    key = re.sub(r'\s+', '', str(value or '')).strip('：:')
    return ALIASES.get(key, key)


def stable_id(prefix: str, *parts: str) -> str:
    # Namespace separates this attribute-based model from the legacy expanded model.
    text = json.dumps(['flat_fmea_v1', *parts], ensure_ascii=False)
    return prefix + '_' + hashlib.sha256(text.encode('utf-8')).hexdigest()[:24]


def coordinate(reference: str) -> tuple[int, int]:
    match = re.fullmatch(r'([A-Z]+)(\d+)', reference.upper().replace('$', ''))
    if not match:
        raise ValueError(f'无效单元格坐标：{reference}')
    column = 0
    for char in match[1]:
        column = column * 26 + ord(char) - ord('A') + 1
    return int(match[2]), column


def read_grids(path: Path, sheet_name: str | None, encoding: str):
    """Yield (sheet, [(physical_row_number, cells)]), expanding actual XLSX merges."""
    if path.suffix.lower() == '.csv':
        with path.open(encoding=encoding, newline='') as stream:
            reader = csv.reader(stream)
            rows = []
            while True:
                line = reader.line_num + 1
                try:
                    rows.append((line, next(reader)))
                except StopIteration:
                    break
        yield 'CSV', rows
        return
    if path.suffix.lower() != '.xlsx':
        raise ValueError('只支持 .csv 和 .xlsx；旧 .xls 请先另存为 .xlsx。')
    with ZipFile(path) as archive:
        strings = []
        if 'xl/sharedStrings.xml' in archive.namelist():
            strings = [''.join(n.text or '' for n in item.iterfind('.//a:t', NS))
                       for item in ET.fromstring(archive.read('xl/sharedStrings.xml'))]
        rels = {r.attrib['Id']: r.attrib['Target'] for r in
                ET.fromstring(archive.read('xl/_rels/workbook.xml.rels'))}
        sheets = ET.fromstring(archive.read('xl/workbook.xml')).findall('a:sheets/a:sheet', NS)
        selected = [s for s in sheets if sheet_name is None or s.attrib['name'] == sheet_name]
        if not selected:
            raise ValueError(f'找不到工作表：{sheet_name}')
        for sheet in selected:
            rid = sheet.attrib['{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id']
            target = rels[rid]
            part = target.lstrip('/') if target.startswith('/') else posixpath.normpath('xl/' + target)
            xml = ET.fromstring(archive.read(part))
            cells, row_numbers = {}, set()
            width = 0
            for row in xml.findall('a:sheetData/a:row', NS):
                row_numbers.add(int(row.attrib['r']))
                for cell in row.findall('a:c', NS):
                    r, c = coordinate(cell.attrib['r'])
                    value = cell.findtext('a:v', default='', namespaces=NS)
                    if cell.attrib.get('t') == 's':
                        value = strings[int(value)] if value else ''
                    elif cell.attrib.get('t') == 'inlineStr':
                        value = ''.join(n.text or '' for n in cell.iterfind('.//a:t', NS))
                    if cell.find('a:f', NS) is not None and not value:
                        raise ValueError(f'{sheet.attrib["name"]}!{cell.attrib["r"]}公式没有缓存值，请用Excel重新计算保存。')
                    cells[r, c] = value
                    width = max(width, c)
            for merged in xml.findall('a:mergeCells/a:mergeCell', NS):
                first, last = merged.attrib['ref'].split(':')
                r1, c1 = coordinate(first)
                r2, c2 = coordinate(last)
                for r in range(r1, r2 + 1):
                    row_numbers.add(r)
                    for c in range(c1, c2 + 1):
                        cells[r, c] = cells.get((r1, c1), '')
                width = max(width, c2)
            yield sheet.attrib['name'], [(r, [cells.get((r, c), '') for c in range(1, width + 1)])
                                        for r in sorted(row_numbers)]


def read_records(path: Path, *, sheet: str | None = None, encoding: str = 'utf-8-sig',
                 fill_down: bool = False) -> tuple[list[dict], list[dict]]:
    records, notices = [], []
    for name, rows in read_grids(path, sheet, encoding):
        start = next((i for i, (_, row) in enumerate(rows)
                      if {'系统树节点', '故障模式名称'} <= {canonical(x) for x in row}), None)
        if start is None:
            notices.append({'sheet': name, 'reason': '未找到系统树节点和故障模式名称表头，未导出此表'})
            continue
        headers = [canonical(x) for x in rows[start][1]]
        known = [h for h in headers if h in HEADERS]
        if len(known) != len(set(known)):
            raise ValueError(f'{name}存在重复FMEA列名，请整理表头后重试。')
        if start:
            notices.append({'sheet': name, 'reason': f'表头前{start}行未作为数据处理'})
        missing = [h for h in HEADERS if h not in headers]
        if missing:
            notices.append({'sheet': name, 'reason': '缺少列：' + '、'.join(missing)})
        last_machine, last_function = '', ''
        for number, values in rows[start + 1:]:
            if not any(str(v).strip() for v in values):
                last_machine, last_function = '', ''
                continue
            if [canonical(v) for v in values] == headers:
                continue
            if len(values) > len(headers) and any(v.strip() for v in values[len(headers):]):
                raise ValueError(f'{name}第{number}行列数多于表头，可能存在未转义的CSV逗号。')
            raw = {h: str(v).strip() for h, v in zip(headers, values) if h}
            original = dict(raw)
            if fill_down:
                machine = raw.get('系统树节点', '')
                if machine and machine != last_machine:
                    last_function = ''
                if not machine:
                    raw['系统树节点'] = last_machine
                if not raw.get('功能'):
                    raw['功能'] = last_function
                last_machine = raw.get('系统树节点', '')
                last_function = raw.get('功能', '')
            records.append({'sheet': name, 'row': number, 'values': raw, 'original': original})
    if not records:
        raise ValueError('没有找到可处理的FMEA数据行；请检查表头和输入文件。')
    return records, notices


def split_final_effects(value: str) -> list[str]:
    """Split separate effects only outside parentheses, preserving system pairing."""
    parts, start, depth = [], 0, 0
    for index, char in enumerate(value):
        if char in '(（':
            depth += 1
        elif char in ')）':
            depth -= 1
        elif char in ';；\n' and depth == 0:
            if value[start:index].strip():
                parts.append(value[start:index].strip())
            start = index + 1
    if depth != 0:
        return [value]
    if value[start:].strip():
        parts.append(value[start:].strip())
    return parts


def final_effect(value: str) -> tuple[str, list[str], list[str]]:
    """Extract balanced top-level parentheses, retaining additional qualifiers."""
    spans, stack, warnings = [], [], []
    for index, char in enumerate(value):
        if char in '(（':
            stack.append(index)
        elif char in ')）':
            if not stack:
                return value, [], ['最终影响括号不配对，保留原文，未猜测系统']
            start = stack.pop()
            if not stack:
                spans.append((start, index + 1, value[start + 1:index].strip()))
    if stack:
        return value, [], ['最终影响括号不配对，保留原文，未猜测系统']
    candidates = [span for span in spans if '系统' in span[2]]
    if not candidates and len(spans) == 1 and spans[0][2]:
        candidates = spans
    if not candidates:
        return value, [], ['最终影响未明确标出系统，已保留系统级故障模式原文']
    if len(candidates) != len(spans):
        warnings.append('其他括号内容作为故障模式限定说明保留，请核对')
    systems = list(dict.fromkeys(s.strip() for _, _, name in candidates
                                for s in re.split(r'[、,，;；]', name) if s.strip()))
    mode = value
    for start, end, _ in reversed(candidates):
        mode = mode[:start] + mode[end:]
    mode = mode.strip().strip('；;，,').strip()
    return mode, systems, warnings


def build_payload(records: list[dict], source: str) -> tuple[dict, dict]:
    entities, relations, triples = {}, {}, {}
    issues = []
    retained = 0

    def entity(label, name, scope=''):
        if not name:
            return None
        key = stable_id('E', label, name, scope)
        entities.setdefault(key, {'id': key, 'name': name, 'type': label,
                                  'properties': {'source_file': source, 'source_type': 'flat_fmea',
                                                 'scope': scope, 'owner': scope}})
        return entities[key]

    def append(node, field, value):
        if node and value:
            values = node['properties'].setdefault(field, [])
            if value not in values:
                values.append(value)

    def edge(subject, relation, obj, row_ref):
        if not subject or not obj:
            return
        rid = stable_id('R', relation, subject['type'], obj['type'])
        relations.setdefault(rid, {'id': rid, 'name': relation,
                                  'subject_type': subject['type'], 'object_type': obj['type']})
        tid = stable_id('T', subject['id'], rid, obj['id'])
        triple = triples.setdefault(tid, {'id': tid, 'subject_id': subject['id'],
                                         'predicate_id': rid, 'object_id': obj['id'],
                                         'properties': {'source_rows': []}})
        if row_ref not in triple['properties']['source_rows']:
            triple['properties']['source_rows'].append(row_ref)

    for record in records:
        raw = record['values']
        ref = f'{source}::{record["sheet"]}::{record["row"]}'
        warnings = []
        name = raw.get('系统树节点', '')
        if not name:
            issues.append({**record, 'status': 'skipped', 'warnings': ['缺少单机名称，未猜测所属单机']})
            continue
        retained += 1
        machine = entity('单机', name)
        for field in ATTRIBUTES:
            append(machine, field, raw.get(field, ''))
        append(machine, 'source_rows', ref)
        append(machine, 'FMEA原始行', json.dumps(record, ensure_ascii=False, sort_keys=True))
        fault = entity('单机级故障模式', raw.get('故障模式名称', ''), name)
        # Scope the intermediate effect to its source fault to avoid false cross-row paths.
        higher = entity('高一层级影响', raw.get('高一层级影响', ''),
                        (fault or machine)['id'])
        edge(machine, '存在故障', fault, ref)
        edge(fault, '导致', higher, ref)
        if not fault:
            warnings.append('故障模式为空，未建立单机到故障模式的关系')
        if not higher:
            warnings.append('高一层级影响为空，未建立经过该节点的传播关系')
        final = raw.get('最终影响', '')
        if final:
            for effect in split_final_effects(final):
                mode, systems, final_warnings = final_effect(effect)
                warnings.extend(final_warnings)
                for system_name in systems or ['']:
                    system = entity('系统', system_name)
                    system_fault = entity('系统级故障模式', mode, system_name or name)
                    edge(system, '存在故障', system_fault, ref)
                    edge(higher, '导致', system_fault, ref)
                    append(system_fault, '最终影响原文', final)
                    if not mode:
                        warnings.append('最终影响只有系统名称，未生成空故障模式')
        else:
            warnings.append('最终影响为空')
        if record.get('original') != raw:
            warnings.append('已按 --fill-down 补齐单机或功能，原值保留在original中')
        if warnings:
            issues.append({**record, 'status': 'partial', 'warnings': warnings})
    payload = {'fileName': source, 'sourceType': 'flat_fmea', 'schemaVersion': 1,
               'entities': list(entities.values()), 'relations': list(relations.values()),
               'triples': list(triples.values())}
    report = {'inputRows': len(records), 'retainedRows': retained,
              'skippedRows': len(records) - retained, 'issueRows': len(issues), 'rows': issues,
              'counts': {key: len(payload[key]) for key in ('entities', 'relations', 'triples')}}
    return payload, report


def load_environment():
    # Same precedence as backend.app.load_local_env, without starting Flask.
    for path in (ROOT / 'backend/.env', ROOT / '.env'):
        if path.exists():
            for line in path.read_text(encoding='utf-8-sig').splitlines():
                if not line.strip() or line.lstrip().startswith('#') or '=' not in line:
                    continue
                key, value = line.split('=', 1)
                os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def write_to_graph(payload: dict, database: str | None, uri: str | None = None,
                   user: str | None = None) -> dict:
    from backend.graph_registry import (default_graph, graph_report_dir,
                                        graph_version_history_path, touch_graph)
    from backend.kg_pipeline_service import get_neo4j_config
    from kg_tool.triple_ingest import ingest_triples_json
    selected = database or default_graph()['database']
    overrides = {k: v for k, v in {'uri': uri, 'user': user}.items() if v}
    config = get_neo4j_config(overrides, database=selected)
    report = graph_report_dir(config.database) / ('flat_fmea_' + datetime.now().strftime('%Y%m%d_%H%M%S_%f') + '.json')
    # The existing writer preserves the project's native labels, searchText,
    # property conversion, snapshots, and database-specific version history.
    summary = ingest_triples_json(payload, config, run_linking=False,
                                  record_version=True, version_history_path=graph_version_history_path(config.database),
                                  report_path=report)
    touch_graph(config.database)
    return {'graphDatabase': config.database, 'reportPath': str(report),
            'write': {k: v for k, v in summary['write'].items()
                      if k in {'created_nodes', 'matched_nodes', 'created_relationships',
                               'matched_relationships', 'version', 'warnings'}}}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path)
    parser.add_argument('--sheet', help='工作表名称；默认处理所有具有FMEA表头的工作表')
    parser.add_argument('--encoding', default='utf-8-sig', help='CSV编码，如gb18030')
    parser.add_argument('--fill-down', action='store_true', help='仅在确认空白代表重复时，向下填充单机和功能')
    parser.add_argument('--database', help='实际Neo4j数据库名；默认使用项目登记的默认图谱')
    parser.add_argument('--uri')
    parser.add_argument('--user')
    parser.add_argument('--dry-run', action='store_true', help='仅解析导出，不连接数据库')
    parser.add_argument('--output-dir', type=Path, default=ROOT / 'artifacts/flat_fmea')
    args = parser.parse_args()
    try:
        load_environment()
        records, notices = read_records(args.input, sheet=args.sheet, encoding=args.encoding,
                                        fill_down=args.fill_down)
        payload, report = build_payload(records, args.input.name)
        report['sheetNotices'] = notices
        args.output_dir.mkdir(parents=True, exist_ok=True)
        stem = args.input.stem + '_' + datetime.now().strftime('%Y%m%d_%H%M%S_%f')
        json_path = args.output_dir / (stem + '.json')
        report_path = args.output_dir / (stem + '.report.json')
        json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(f'输入{len(records)}行，保留{report["retainedRows"]}行，跳过{report["skippedRows"]}行；需核对{report["issueRows"]}行。')
        print(f'三元组文件：{json_path}\n解析报告：{report_path}')
        for notice in notices:
            print(f'注意：{notice["sheet"]}：{notice["reason"]}')
        if not args.dry_run:
            if not payload['entities']:
                raise ValueError('没有可入库节点，已保留解析报告。')
            result = write_to_graph(payload, args.database, args.uri, args.user)
            print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        parser.exit(1, f'处理失败：{exc}\n')


if __name__ == '__main__':
    raise SystemExit(main())
