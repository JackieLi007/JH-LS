"""将 DOCX 中的 FMEA 表格转换为 UTF-8 BOM CSV（仅依赖 Python 标准库）。

示例：python word_fmea_to_csv.py "FMEA.docx" -o "fmea_output.csv"
非标准表头：--table 2 --header-row 3 --header-rows 2
旧版 .doc 请先用 Word 另存为 .docx；图片型表格需要先做 OCR。
"""
from __future__ import annotations

import argparse
import csv
import json
import re
from pathlib import Path
from zipfile import ZipFile, BadZipFile
import xml.etree.ElementTree as ET

NS = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
W = '{' + NS['w'] + '}'
ALIASES = {
    '系统树节点': ['系统树节点', '单机名称', '设备名称', '产品名称', '对象名称'],
    '功能': ['功能', '功能描述'],
    '故障模式名称': ['故障模式名称', '故障模式', '失效模式', '失效模式名称'],
    '任务阶段': ['任务阶段', '发生阶段'],
    '故障原因': ['故障原因', '失效原因', '可能原因'],
    '高一层级影响': ['高一层级影响', '高一层次影响', '高一层影响'],
    '最终影响': ['最终影响'],
    '是否单点': ['是否单点', '是否单点故障'],
    '严酷度等级': ['严酷度等级', '严酷度', '严重度等级'],
    '发生概率等级': ['发生概率等级', '发生概率', '故障概率等级'],
    '设计措施': ['设计措施', '改进措施'],
    '序号': ['序号'],
}


def compact(value: str) -> str:
    return re.sub(r'\s+', '', value).strip('：:')


LOOKUP = {compact(alias): name for name, aliases in ALIASES.items() for alias in aliases}


def cell_text(cell: ET.Element) -> str:
    paragraphs = []
    # Preserve explicit line breaks and paragraph boundaries inside CSV cells.
    for paragraph in cell.findall('w:p', NS):
        parts = []
        for item in paragraph.iter():
            if item.tag == W + 't':
                parts.append(item.text or '')
            elif item.tag in {W + 'br', W + 'cr'}:
                parts.append('\n')
            elif item.tag == W + 'tab':
                parts.append('\t')
        paragraphs.append(''.join(parts))
    return '\n'.join(paragraphs).strip()


def number(element: ET.Element, path: str, default: int = 0) -> int:
    item = element.find(path, NS)
    return int(item.get(W + 'val', str(default))) if item is not None else default


def table_rows(table: ET.Element, warnings: list[str]) -> list[list[str]]:
    result = []
    previous_merges: dict[int, str] = {}
    width = len(table.findall('w:tblGrid/w:gridCol', NS))
    for row_index, row in enumerate(table.findall('w:tr', NS), 1):
        values = [''] * number(row, 'w:trPr/w:gridBefore')
        active_merges = {}
        for cell in row.findall('w:tc', NS):
            if cell.find('w:tbl', NS) is not None:
                raise ValueError(f'第{row_index}行含嵌套表格，请先整理为普通表格，避免丢失内容。')
            text = cell_text(cell)
            span = number(cell, 'w:tcPr/w:gridSpan', 1)
            merge = cell.find('w:tcPr/w:vMerge', NS)
            start = len(values)
            for column in range(start, start + span):
                value = text
                if merge is not None:
                    if merge.get(W + 'val', 'continue') != 'restart' and not text:
                        value = previous_merges.get(column, '')
                        if column not in previous_merges:
                            warnings.append(f'第{row_index}行第{column + 1}列的纵向合并缺少起始单元格。')
                    active_merges[column] = value
                values.append(value)
        values.extend([''] * number(row, 'w:trPr/w:gridAfter'))
        previous_merges = active_merges
        width = max(width, len(values))
        result.append(values)
    return [row + [''] * (width - len(row)) for row in result]


def header_score(row: list[str]) -> int:
    return len({LOOKUP[compact(x)] for x in row if compact(x) in LOOKUP} - {'序号'})


def column_names(rows: list[list[str]]) -> list[str]:
    names, seen = [], {}
    for column in zip(*rows):
        parts = list(dict.fromkeys(compact(x) for x in column if compact(x)))
        known = [LOOKUP[x] for x in parts if x in LOOKUP]
        name = known[-1] if known else '/'.join(parts)
        name = name or f'未命名列{len(names) + 1}'
        seen[name] = seen.get(name, 0) + 1
        names.append(name if seen[name] == 1 else f'{name}_{seen[name]}')
    return names


def convert(source: Path, output: Path, *, table: int | None = None,
            header_row: int | None = None, header_rows: int | None = None,
            force: bool = False) -> dict:
    if source.suffix.lower() != '.docx':
        raise ValueError('仅支持 .docx；请将 .doc 文件在 Word 中另存为 .docx。')
    report_path = output.with_suffix('.report.json')
    if source.resolve() in {output.resolve(), report_path.resolve()}:
        raise ValueError('输出路径不能覆盖输入文档。')
    if not force and (output.exists() or report_path.exists()):
        raise ValueError('输出文件已存在；换一个输出路径，或使用 --force 覆盖。')
    with ZipFile(source) as archive:
        root = ET.fromstring(archive.read('word/document.xml'))
    body = root.find('w:body', NS)
    tables = body.findall('.//w:tbl', NS) if body is not None else []
    if table is not None and not 1 <= table <= len(tables):
        raise ValueError(f'表格编号超出范围；文档中共有{len(tables)}张表格。')
    records, columns = [], []
    report = {'source': str(source), 'output': str(output), 'tables': [], 'exportedRows': 0}
    prior_headers = None
    for index, element in enumerate(tables, 1):
        if table is not None and index != table:
            continue
        info = {'table': index, 'warnings': [], 'exportedRows': 0, 'repeatedHeaders': 0}
        report['tables'].append(info)
        rows = table_rows(element, info['warnings'])
        if not rows:
            info['status'] = '空表格'
            continue
        start = header_row - 1 if header_row is not None else next(
            (i for i, row in enumerate(rows[:20]) if header_score(row) >= 2), None)
        if start is None:
            # An identically sized table may be a continuation, but that is not
            # sufficient evidence to reuse a header automatically.
            info['status'] = '未识别表头，未导出'
            info['warnings'].append('如为续表或非标准表头，请指定 --table 与 --header-row；不得据列数猜测表头。')
            continue
        if start >= len(rows):
            raise ValueError(f'表{index}的表头行号超出范围。')
        depth = header_rows or 1
        if header_rows is None:
            while start + depth < len(rows) and depth < 4:
                following = rows[start + depth]
                nonempty = [compact(x) for x in following if compact(x)]
                if header_score(following) < 2 or not all(x in LOOKUP for x in nonempty):
                    break
                depth += 1
        if start + depth > len(rows):
            raise ValueError(f'表{index}的表头行数超出范围。')
        headers = column_names(rows[start:start + depth])
        info.update(status='已导出', headerRow=start + 1, headerRows=depth, columns=headers)
        if start:
            info['warnings'].append(f'表头前{start}行未作为数据导出，请核对是否为标题。')
        if prior_headers is not None and headers != prior_headers:
            info['warnings'].append('与上一表的列不同，CSV按列名合并，请核对表头识别。')
        prior_headers = headers
        for name in headers:
            if name not in columns:
                columns.append(name)
        header_signatures = {tuple(compact(x) for x in row) for row in rows[start:start + depth]}
        for row in rows[start + depth:]:
            if not any(x.strip() for x in row):
                continue
            if tuple(compact(x) for x in row) in header_signatures:
                info['repeatedHeaders'] += 1
                continue
            records.append(dict(zip(headers, row)))
            info['exportedRows'] += 1
    report['exportedRows'] = len(records)
    if not records:
        raise ValueError('没有识别到可导出的FMEA数据。请确认是文字表格，或指定表格编号及表头行。')
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        writer.writerows(records)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    return report


def positive(value: str) -> int:
    result = int(value)
    if result < 1:
        raise argparse.ArgumentTypeError('必须是大于0的整数')
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path, help='输入Word文档路径（.docx）')
    parser.add_argument('-o', '--output', type=Path, help='CSV输出路径，默认与Word同名')
    parser.add_argument('--table', type=positive, help='只处理指定表格，从1开始编号')
    parser.add_argument('--header-row', type=positive, help='表头起始行，从1开始编号')
    parser.add_argument('--header-rows', type=positive, help='表头占用的行数，例如两层表头填2')
    parser.add_argument('--force', action='store_true', help='覆盖已存在的输出文件')
    args = parser.parse_args()
    output = args.output or args.input.with_suffix('.csv')
    try:
        report = convert(args.input, output, table=args.table, header_row=args.header_row,
                         header_rows=args.header_rows, force=args.force)
    except (OSError, ValueError, BadZipFile, KeyError, ET.ParseError) as exc:
        parser.exit(1, f'转换失败：{exc}\n')
    print(f'已导出 {report["exportedRows"]} 行：{output}')
    print(f'转换报告：{output.with_suffix(".report.json")}')
    for item in report['tables']:
        print(f'表{item["table"]}：{item["status"]}，{item["exportedRows"]}行')
        for warning in item['warnings']:
            print(f'  注意：{warning}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
