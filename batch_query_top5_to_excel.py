from __future__ import annotations

import argparse
import codecs
import csv
import io
import json
import random
import re
import runpy
import sys
import zipfile
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple
from urllib import error as urlerror
from urllib import parse as urlparse
from urllib import request as urlrequest
from xml.sax.saxutils import escape


# 在引号内填写 .xlsx、.csv 或 .txt 路径，也可运行时传入。
INPUT_FILE = r''
# auto 自动识别，系统与单机故障表抽样测试，普通清单和 FMEA 表按列查询。
# device 查设备，symptom 查故障现象或故障模式，txt 每行一条。
INPUT_MODE = 'auto'
# 留空使用后端默认图谱。运行 --list-graphs 可查看各图谱的数据库名。
GRAPH_DATABASE = ''
TABLE_COLUMNS = {'device': '设备名称', 'symptom': '故障现象'}
FMEA_COLUMNS = {'device': '系统树节点', 'symptom': '故障模式名称'}
ONTOLOGY_COLUMNS = (
    '系统', '系统级故障模式', '系统级故障现象',
    '单机', '单机级故障模式', '单机级故障现象',
)
DEFAULT_SAMPLE_SIZE = 200
INPUT_LABELS = {**TABLE_COLUMNS, 'txt': '输入内容', 'ontology': '抽样查询内容'}
PROJECT_ROOT = Path(__file__).resolve().parent
TOP_COUNT = 5
DEFAULT_API_URL = 'http://127.0.0.1:5001/api/query'


class QueryCase(NamedTuple):
    text: str
    expected_level: str = ''


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description='从系统与单机故障表抽样或从普通清单、FMEA 表和 TXT 读取查询，逐条调用 /api/query 并导出 Top5 到 Excel。',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            '示例\n'
            '  %(prog)s 故障表.xlsx --seed 42\n'
            '  %(prog)s 故障表.xlsx --mode 单机级故障现象 --sample-size 20\n'
            '  %(prog)s 清单.xlsx --mode device\n'
            '  %(prog)s 清单.xlsx --mode symptom\n'
            '  %(prog)s FMEA.xlsx --mode 系统树节点\n'
            '  %(prog)s FMEA.xlsx --mode 故障模式名称\n'
            '  %(prog)s --txt 查询.txt\n'
            '  %(prog)s --device "1号泵"\n'
            '  %(prog)s --symptom "通电后阀门打不开"\n'
        ),
    )
    parser.add_argument(
        'input',
        nargs='?',
        help='输入 .xlsx、.csv 或 .txt 路径，省略时使用脚本顶部的 INPUT_FILE。传入 - 从标准输入逐行读取。',
    )
    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        '--mode', default=INPUT_MODE, metavar='模式或列名',
        help='auto 自动识别，ontology 从系统与单机故障表抽样，device 查设备，symptom 查现象或故障模式，txt 每行一条。也可填中文列名。',
    )
    source.add_argument('--device', action='append', metavar='名称', help='直接查询设备名称，可重复传入。')
    source.add_argument('--symptom', action='append', metavar='描述', help='直接查询故障现象，可重复传入。')
    source.add_argument('--txt', metavar='路径', help='读取 TXT 文件，每行一条查询。')
    parser.add_argument('--sheet', help='Excel 工作表名称，默认读取第一张工作表。')
    parser.add_argument('--sample-size', type=int, help=f'系统与单机故障表合计抽样条数，默认 {DEFAULT_SAMPLE_SIZE}。')
    parser.add_argument('--seed', type=int, help='指定抽样随机种子，在同一份故障表上复现抽样。')
    parser.add_argument(
        '--graph', '--database', dest='graph_database', default=GRAPH_DATABASE,
        help='要查询的图谱数据库名，默认使用 GRAPH_DATABASE，留空使用后端默认图谱。',
    )
    parser.add_argument('--list-graphs', action='store_true', help='列出图谱和数据库名后退出，无需提供输入文件。')
    parser.add_argument(
        '-o',
        '--output',
        default='',
        help='Top5 结果 .xlsx 路径。故障表默认在原文件旁生成 <文件名>_top5.xlsx，抽样数据不单独保存。',
    )
    parser.add_argument(
        '--api-url',
        default=DEFAULT_API_URL,
        help=f'当前查询接口地址，默认 {DEFAULT_API_URL}。如果只传服务根地址，会自动补全 /api/query。',
    )
    parser.add_argument(
        '--api-timeout',
        type=float,
        default=60.0,
        help='每条查询的超时时间，单位秒，默认 60。',
    )
    parser.add_argument(
        '--detail',
        action='store_true',
        help='Top1-Top5 单元格中追加节点 ID、匹配方式、层级、所属对象、分数、置信度和命中关键词。',
    )

    # 兼容旧脚本参数。当前脚本统一走后端 /api/query，以下参数不再改变行为。
    parser.add_argument('--use-llm', action='store_true', default=None, help=argparse.SUPPRESS)
    parser.add_argument('--no-llm', action='store_true', default=None, help=argparse.SUPPRESS)
    parser.add_argument('--fault-chain', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--all-nodes', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.device or args.symptom or args.txt is not None:
        if args.input is not None or args.sheet:
            parser.error('--device、--symptom、--txt 不能与位置参数中的文件路径或 --sheet 同时使用。')
        if args.txt is not None:
            args.input, args.mode = args.txt, 'txt'
    elif args.input is None:
        args.input = INPUT_FILE
    return args


def sample_ontology_cases(
    rows: Iterable[dict[Any, str]], headers: dict[Any, str], labels: tuple[str, ...],
    sample_size: int, seed: int | None,
) -> list[QueryCase]:
    # 按列名定位，忽略排故流程和所有附加列。
    columns = {}
    for key, label in headers.items():
        if label not in labels:
            continue
        if label in columns:
            raise ValueError(f'表格中有多个“{label}”列，请指定唯一的列名。')
        columns[label] = key

    # 在同一列内去重，保持首次出现的顺序以便按种子复现。
    unique = dict.fromkeys(
        QueryCase(text, label)
        for entry in rows
        for label in labels
        if (text := entry.get(columns[label], '').strip()) and ''.join(text.split()) != label
    )
    cases = list(unique)
    if len(cases) > sample_size:
        cases = random.Random(seed).sample(cases, sample_size)
    print(f'从{"、".join(labels)}提取 {len(unique)} 条去重数据，选取 {len(cases)} 条测试。')
    return cases


def read_query_cases(
    input_arg: str, sheet_name: str | None = None, mode: str = 'auto',
    *, sample_size: int = DEFAULT_SAMPLE_SIZE, seed: int | None = None,
) -> tuple[str, list[QueryCase]]:
    """保留抽样查询的来源列，用于核对接口返回的节点层级。"""
    if sample_size <= 0:
        raise ValueError('--sample-size 必须是正整数。')
    mode = mode.strip().lower()
    mode = {'设备': 'device', '设备名称': 'device', '故障现象': 'symptom'}.get(mode, mode)
    if mode == '排故流程':
        raise ValueError('排故流程不参与查询测试。')
    sample_labels = ONTOLOGY_COLUMNS if mode in ('auto', 'ontology') else ()
    if mode in ONTOLOGY_COLUMNS:
        sample_labels = (mode,)
    # 在普通清单和 FMEA 表头之间优先选普通表头。
    wanted = [
        (key, label)
        for schema in (TABLE_COLUMNS, FMEA_COLUMNS)
        for key, label in schema.items()
        if mode in ('auto', key, label)
    ]
    if mode != 'txt' and not wanted and not sample_labels:
        raise ValueError('请选择 auto、ontology、device、symptom、txt，或指定支持的中文列名。')

    path = Path(input_arg)
    if input_arg != '-' and not path.is_file():
        raise FileNotFoundError(f'输入文件不存在：{path}')

    suffix = path.suffix.lower()
    if input_arg == '-' or suffix == '.txt':
        if mode not in ('auto', 'txt'):
            raise ValueError('TXT 每行一条查询，请使用 auto 或 txt 模式。')
        content = sys.stdin.read() if input_arg == '-' else read_text_with_fallback(path)
        return 'txt', [QueryCase(line.strip()) for line in content.splitlines() if line.strip()]
    if mode == 'txt':
        raise ValueError('txt 模式需要 .txt 文件。')

    if suffix == '.xlsx':
        # 复用项目的 Excel 解析器，按列标读取，避免空单元格导致列错位。
        parser = runpy.run_path(str(PROJECT_ROOT / 'Rocket Fault' / 'import_fault_graph.py'))
        rows = parser['read_xlsx_rows'](path, sheet_name)
    elif suffix == '.csv':
        reader = csv.reader(io.StringIO(read_text_with_fallback(path), newline=None))
        rows = (dict(enumerate(row)) for row in reader)
    else:
        raise ValueError('请使用 .xlsx、.csv 或 .txt 文件。')

    for row in rows:
        headers = {key: ''.join(value.split()) for key, value in row.items()}
        if sample_labels and all(label in headers.values() for label in sample_labels):
            return 'ontology', sample_ontology_cases(rows, headers, sample_labels, sample_size, seed)
        for selected, label in wanted:
            columns = [key for key, value in headers.items() if value == label]
            if len(columns) > 1:
                raise ValueError(f'表格中有多个“{label}”列，请指定唯一的列名。')
            if columns:
                if label == FMEA_COLUMNS[selected]:
                    print(f'从 FMEA 表的“{label}”列读取查询内容。')
                values = (entry.get(columns[0], '').strip() for entry in rows)
                return selected, [QueryCase(value) for value in values if value]
    expected = [f'“{label}”列' for _, label in wanted]
    if sample_labels:
        expected.append('、'.join(sample_labels) + '列')
    raise ValueError(f'表格中未找到{"或".join(expected)}，请检查表头或工作表。')


def read_query_source(
    input_arg: str, sheet_name: str | None = None, mode: str = 'auto',
    *, sample_size: int = DEFAULT_SAMPLE_SIZE, seed: int | None = None,
) -> tuple[str, list[str]]:
    selected, cases = read_query_cases(input_arg, sheet_name, mode, sample_size=sample_size, seed=seed)
    return selected, [case.text for case in cases]


def read_queries(
    input_arg: str, sheet_name: str | None = None, mode: str = 'auto',
    *, sample_size: int = DEFAULT_SAMPLE_SIZE, seed: int | None = None,
) -> list[str]:
    return read_query_source(input_arg, sheet_name, mode, sample_size=sample_size, seed=seed)[1]


def read_text_with_fallback(path: Path) -> str:
    data = path.read_bytes()
    # Windows 生成的 Unicode 文本可带 UTF-16 字节序标记。
    is_utf16 = data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE))
    encodings = ('utf-16',) if is_utf16 else ('utf-8-sig', 'gb18030')
    for encoding in encodings:
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError(f'无法读取 {path}，请将文本保存为 UTF-8、带 BOM 的 UTF-16 或 GB18030。')


def default_output_path(input_arg: str | None, mode: str = 'device') -> Path:
    if input_arg is None:
        return Path(f'{INPUT_LABELS[mode]}_top5.xlsx')
    if input_arg == '-':
        return PROJECT_ROOT / 'query_top5_results.xlsx'
    input_path = Path(input_arg)
    suffix = '_故障现象' if mode == 'symptom' else ''
    return input_path.with_name(f'{input_path.stem}{suffix}_top5.xlsx')


def normalize_api_url(raw_url: str) -> str:
    value = str(raw_url or '').strip()
    if not value:
        raise ValueError('api-url 不能为空')

    parsed = urlparse.urlsplit(value)
    path = parsed.path.rstrip('/')
    if path.endswith('/api/query'):
        new_path = path
    elif path.endswith('/api'):
        new_path = f'{path}/query'
    else:
        new_path = f'{path}/api/query'
    return parsed._replace(path=new_path).geturl()


def list_graphs(api_url: str, timeout: float) -> None:
    payload = request_json(urlparse.urljoin(api_url, 'graphs'), None, timeout)
    graphs = payload.get('graphs')
    if not isinstance(graphs, list):
        raise RuntimeError('图谱列表响应缺少 graphs，请检查后端地址和版本。')
    if not graphs:
        print('暂无已登记图谱，请先在图谱构建页面创建图谱。')
        return
    print('数据库名（--graph）\t图谱名称\t状态')
    for graph in graphs:
        database = graph['database']
        status = '不可用' if graph.get('available') is False else '可用'
        if database == payload.get('defaultDatabase'):
            status += '（默认）'
        print(f"{database}\t{graph.get('name') or database}\t{status}")


def exact_match_rank(case: QueryCase, matches: list[dict[str, Any]]) -> int | None:
    """名称和层级同时相符才算命中，名称沿用后端忽略空白和大小写的规则。"""
    expected = ''.join(case.text.split()).lower()
    for match in matches:
        if match['level'] == case.expected_level and ''.join(match['name'].split()).lower() == expected:
            return match['rank']
    return None


def build_result_rows(
    queries: list[QueryCase] | list[str], api_url: str, timeout: float, detail: bool, graph_database: str = '',
    *, input_label: str = '设备名称',
) -> list[list[str]]:
    rows = [[input_label, 'top1', 'top2', 'top3', 'top4', 'top5']]
    total = len(queries)
    tested = with_results = top1_hits = top5_hits = 0
    for index, query in enumerate(queries, start=1):
        case = QueryCase(query) if isinstance(query, str) else query
        top_matches = query_current_api(api_url, case.text, timeout, graph_database)
        top_values = [format_match(match, detail) for match in top_matches]
        top_values.extend([''] * (TOP_COUNT - len(top_values)))
        rows.append([case.text, *top_values])

        top1 = top_values[0] or '未匹配'
        if case.expected_level:
            tested += 1
            with_results += bool(top_matches)
            rank = exact_match_rank(case, top_matches)
            top1_hits += rank == 1
            top5_hits += rank is not None
            verdict = f'Top{rank} 命中' if rank is not None else 'Top5 未命中'
            if top_matches and not detail:
                top1 += f'（{top_matches[0]["level"] or "层级未知"}）'
            print(f'[{index}/{total}] [{case.expected_level}] {case.text} -> {top1}，{verdict}', flush=True)
        else:
            print(f'[{index}/{total}] {case.text} -> {top1}', flush=True)
    if tested:
        print(f'共测试 {tested} 条，有候选 {with_results} 条，无候选 {tested - with_results} 条。'
              f'名称和层级均匹配的 Top1 命中 {top1_hits}/{tested}（{top1_hits / tested:.1%}），'
              f'Top5 命中 {top5_hits}/{tested}（{top5_hits / tested:.1%}）。')
    return rows


def query_current_api(api_url: str, query: str, timeout: float, graph_database: str = '') -> list[dict[str, Any]]:
    # 各行独立查询，没有前端已选中的节点，不传 preferredNodeId。
    payload = request_json(api_url, {'text': query}, timeout, graph_database)
    result = payload.get('result')
    if not isinstance(result, dict):
        raise RuntimeError(payload.get('message') or '查询响应缺少 result，请检查接口地址。')

    raw_matches = result.get('topMatches')
    if isinstance(raw_matches, list):
        return normalize_match_list(raw_matches)

    # 兼容异常兜底：如果后端只返回了当前命中节点，也输出为 top1。
    matched_node = str(result.get('matchedNode') or '').strip()
    if matched_node:
        return [{
            'rank': 1,
            'id': str(result.get('nodeId') or '').strip(),
            'name': matched_node,
            'level': str(result.get('matchedLabel') or '').strip(),
            'owner': '',
            'score': '',
            'confidence': '',
            'matchedKeywords': result.get('matchedKeywords') if isinstance(result.get('matchedKeywords'), list) else [],
        }]
    return []


def request_json(
    api_url: str, body: dict[str, Any] | None, timeout: float, graph_database: str = '',
) -> dict[str, Any]:
    req = urlrequest.Request(api_url)
    if body is not None:
        req.data = json.dumps(body, ensure_ascii=False).encode('utf-8')
        req.add_header('Content-Type', 'application/json')
    if graph_database:
        if not re.fullmatch(r'[A-Za-z][A-Za-z0-9._-]{0,62}', graph_database):
            raise ValueError('请使用 --list-graphs 列出的数据库名指定图谱。')
        req.add_header('X-KG-Database', graph_database)

    try:
        with urlrequest.urlopen(req, timeout=timeout) as response:
            payload = json.loads(response.read().decode('utf-8'))
            if not isinstance(payload, dict):
                raise RuntimeError('后端 API 未返回 JSON 对象。')
            if payload.get('success') is False:
                raise RuntimeError(payload.get('message') or payload.get('error') or '后端查询失败')
            return payload
    except urlerror.HTTPError as exc:
        raw = exc.read().decode('utf-8', errors='replace')
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            raise RuntimeError(f'后端 API 返回 HTTP {exc.code}: {raw}') from exc

        message = ''
        if isinstance(payload, dict):
            message = payload.get('message') or payload.get('error')
            result = payload.get('result')
            # 只有查询接口返回空候选的 404 表示未匹配，其他 404 应提示接口错误。
            if (body is not None and exc.code == 404 and payload.get('code') == 404
                    and isinstance(result, dict) and result.get('topMatches') == []):
                return payload
        raise RuntimeError(f'后端 API 返回 HTTP {exc.code}: {message or raw}') from exc
    except urlerror.URLError as exc:
        raise RuntimeError(f'无法连接后端 API：{exc.reason}') from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError('后端 API 返回内容不是合法 JSON') from exc


def normalize_match_list(raw_matches: list[Any]) -> list[dict[str, Any]]:
    matches: list[dict[str, Any]] = []
    for index, raw_match in enumerate(raw_matches[:TOP_COUNT], start=1):
        if not isinstance(raw_match, dict):
            continue

        name = str(raw_match.get('name') or raw_match.get('matchedNode') or '').strip()
        if not name:
            continue

        matches.append({
            'rank': safe_int(raw_match.get('rank'), index),
            'id': str(raw_match.get('id') or raw_match.get('nodeId') or '').strip(),
            'name': name,
            'level': str(raw_match.get('level') or raw_match.get('matchedLabel') or '').strip(),
            'owner': str(raw_match.get('owner') or '').strip(),
            'ranking': raw_match.get('ranking') if isinstance(raw_match.get('ranking'), dict) else {},
            'score': raw_match.get('score') if raw_match.get('score') not in (None, '') else '',
            'confidence': raw_match.get('confidence') if raw_match.get('confidence') not in (None, '') else '',
            'matchedKeywords': raw_match.get('matchedKeywords') if isinstance(raw_match.get('matchedKeywords'), list) else [],
        })
    return matches


def safe_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def format_match(match: dict[str, Any], detail: bool) -> str:
    name = str(match.get('name') or match.get('id') or '').strip()
    if not detail:
        return name

    extras = []
    method = match.get('ranking', {}).get('method')
    if method:
        method_name = {'exact-name': '名称精确匹配', 'fault-chain': '故障链匹配'}.get(method, method)
        extras.append(f'匹配方式:{method_name}')
    for key, label in (
        ('id', '节点ID'),
        ('level', '层级'),
        ('owner', '所属'),
        ('score', '分数'),
        ('confidence', '置信度'),
    ):
        value = match.get(key)
        if value not in (None, ''):
            suffix = '%' if key == 'confidence' else ''
            extras.append(f'{label}:{value}{suffix}')

    keywords = match.get('matchedKeywords')
    if isinstance(keywords, list) and keywords:
        extras.append('关键词:' + '、'.join(str(item) for item in keywords[:6]))

    return f'{name}（{"；".join(extras)}）' if extras else name


def write_xlsx(rows: list[list[str]], output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

    files = {
        '[Content_Types].xml': build_content_types_xml(),
        '_rels/.rels': build_root_rels_xml(),
        'docProps/app.xml': build_app_props_xml(),
        'docProps/core.xml': build_core_props_xml(now),
        'xl/workbook.xml': build_workbook_xml(),
        'xl/_rels/workbook.xml.rels': build_workbook_rels_xml(),
        'xl/styles.xml': build_styles_xml(),
        'xl/worksheets/sheet1.xml': build_worksheet_xml(rows),
    }

    with zipfile.ZipFile(output_path, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)


def build_worksheet_xml(rows: list[list[str]]) -> str:
    row_count = max(1, len(rows))
    col_count = TOP_COUNT + 1
    dimension = f'A1:{excel_column_name(col_count)}{row_count}'
    columns_xml = (
        '<cols>'
        '<col min="1" max="1" width="52" customWidth="1"/>'
        '<col min="2" max="6" width="34" customWidth="1"/>'
        '</cols>'
    )
    sheet_data = ''.join(build_row_xml(row_index, row) for row_index, row in enumerate(rows, start=1))
    auto_filter = f'<autoFilter ref="{dimension}"/>' if row_count > 1 else ''
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<dimension ref="{dimension}"/>'
        '<sheetViews><sheetView workbookViewId="0">'
        '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
        '<selection pane="bottomLeft"/>'
        '</sheetView></sheetViews>'
        f'{columns_xml}'
        f'<sheetData>{sheet_data}</sheetData>'
        f'{auto_filter}'
        '<pageMargins left="0.7" right="0.7" top="0.75" bottom="0.75" header="0.3" footer="0.3"/>'
        '</worksheet>'
    )


def build_row_xml(row_index: int, values: list[str]) -> str:
    style = 1 if row_index == 1 else 2
    height = '24' if row_index == 1 else '42'
    cells = ''.join(
        build_cell_xml(row_index, col_index, values[col_index - 1] if col_index <= len(values) else '', style)
        for col_index in range(1, TOP_COUNT + 2)
    )
    return f'<row r="{row_index}" spans="1:{TOP_COUNT + 1}" ht="{height}" customHeight="1">{cells}</row>'


def build_cell_xml(row_index: int, col_index: int, value: str, style: int) -> str:
    ref = f'{excel_column_name(col_index)}{row_index}'
    text = '' if value is None else str(value)
    if not text:
        return f'<c r="{ref}" s="{style}"/>'
    space = ' xml:space="preserve"' if text != text.strip() else ''
    return f'<c r="{ref}" s="{style}" t="inlineStr"><is><t{space}>{escape(text)}</t></is></c>'


def excel_column_name(index: int) -> str:
    name = ''
    while index:
        index, remainder = divmod(index - 1, 26)
        name = chr(65 + remainder) + name
    return name


def build_content_types_xml() -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/>'
        '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '</Types>'
    )


def build_root_rels_xml() -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
        '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/>'
        '</Relationships>'
    )


def build_workbook_xml() -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="Top5" sheetId="1" r:id="rId1"/></sheets>'
        '</workbook>'
    )


def build_workbook_rels_xml() -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        '</Relationships>'
    )


def build_styles_xml() -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<fonts count="2">'
        '<font><sz val="11"/><name val="Microsoft YaHei"/></font>'
        '<font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Microsoft YaHei"/></font>'
        '</fonts>'
        '<fills count="3">'
        '<fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FF1F4E78"/><bgColor indexed="64"/></patternFill></fill>'
        '</fills>'
        '<borders count="2">'
        '<border><left/><right/><top/><bottom/><diagonal/></border>'
        '<border><left style="thin"><color rgb="FFD9E2F3"/></left><right style="thin"><color rgb="FFD9E2F3"/></right>'
        '<top style="thin"><color rgb="FFD9E2F3"/></top><bottom style="thin"><color rgb="FFD9E2F3"/></bottom><diagonal/></border>'
        '</borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="3">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1">'
        '<alignment horizontal="center" vertical="center"/></xf>'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1">'
        '<alignment vertical="top" wrapText="1"/></xf>'
        '</cellXfs>'
        '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
        '</styleSheet>'
    )


def build_app_props_xml() -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties" '
        'xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">'
        '<Application>Python</Application>'
        '</Properties>'
    )


def build_core_props_xml(timestamp: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:dcterms="http://purl.org/dc/terms/" '
        'xmlns:dcmitype="http://purl.org/dc/dcmitype/" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        '<dc:creator>batch_query_top5_to_excel.py</dc:creator>'
        '<cp:lastModifiedBy>batch_query_top5_to_excel.py</cp:lastModifiedBy>'
        f'<dcterms:created xsi:type="dcterms:W3CDTF">{timestamp}</dcterms:created>'
        f'<dcterms:modified xsi:type="dcterms:W3CDTF">{timestamp}</dcterms:modified>'
        '</cp:coreProperties>'
    )


def main() -> int:
    args = parse_args()
    try:
        api_url = normalize_api_url(args.api_url)
        if args.list_graphs:
            list_graphs(api_url, args.api_timeout)
            return 0
    except (ValueError, RuntimeError, OSError) as exc:
        print(f'接口错误：{exc}', file=sys.stderr)
        return 1

    try:
        if args.device or args.symptom:
            mode = 'device' if args.device else 'symptom'
            queries = [QueryCase(text.strip()) for text in (args.device or args.symptom) if text.strip()]
        else:
            if not args.input.strip():
                raise ValueError('请填写 INPUT_FILE 或传入文件路径，也可以用 --device 或 --symptom 直接查询。')
            mode, queries = read_query_cases(
                args.input, args.sheet, args.mode,
                sample_size=DEFAULT_SAMPLE_SIZE if args.sample_size is None else args.sample_size, seed=args.seed,
            )
        if mode != 'ontology' and (args.sample_size is not None or args.seed is not None):
            raise ValueError('--sample-size 和 --seed 仅用于系统与单机故障表抽样。')
        output_path = Path(args.output) if args.output else default_output_path(args.input, mode)
        if args.input and args.input != '-' and output_path.exists() and output_path.samefile(args.input):
            raise ValueError('输出路径与输入文件相同，请指定其他输出文件。')
    except Exception as exc:
        print(f'输入处理失败：{exc}', file=sys.stderr)
        return 1

    if not queries:
        print(f'{INPUT_LABELS[mode]}中没有可测试的非空内容。', file=sys.stderr)
        return 1

    try:
        database = args.graph_database.strip()
        print(f'已读取 {len(queries)} 条{INPUT_LABELS[mode]}，使用查询接口：{api_url}', flush=True)
        if database:
            print(f'查询图谱数据库：{database}', flush=True)
        rows = build_result_rows(queries, api_url, args.api_timeout, args.detail, database, input_label=INPUT_LABELS[mode])
        write_xlsx(rows, output_path)
    except Exception as exc:
        print(f'批量查询或写出失败：{exc}', file=sys.stderr)
        return 2

    print(f'已生成：{output_path.resolve()}', flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
