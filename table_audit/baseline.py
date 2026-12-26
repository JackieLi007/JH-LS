"""从原表独立构造标准，不依赖系统抽取结果。"""

import csv
import hashlib
import io
import json
import random
import re
from collections import Counter, defaultdict

from .matching import Plan


def save(p, data):
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def export(p, titles, rows):
    with p.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        from itertools import chain

        for row in chain([titles.split() if isinstance(titles, str) else titles], rows):
            # 防止用电子表格软件查看原文时被当作公式。
            w.writerow(
                [
                    "'" + v if isinstance(v, str) and v.startswith(("=", "+", "-", "@", "\t", "\r")) else v
                    for v in row
                ]
            )


def read_table(p, sheet, header, depth, encoding="utf-8-sig", *, content=None):
    if header < 1 or not 1 <= depth <= 10:
        raise ValueError("起始行至少为 1，表头行数为 1 到 10")
    if p.suffix.lower() == ".csv":
        sheet = "CSV"
        grid = {}
        raw = content if content is not None else p.read_bytes()
        try:
            text = raw.decode(encoding)
        except UnicodeDecodeError:
            if encoding != "utf-8-sig":
                raise
            text = raw.decode("gb18030")
        with io.StringIO(text, newline="") as stream:
            try:
                dialect = csv.Sniffer().sniff(stream.read(8192), delimiters=",;\t")
            except csv.Error:
                dialect = csv.excel
            stream.seek(0)
            reader = csv.reader(stream, dialect)
            for k, values in enumerate(reader, 1):
                grid[k] = [v.strip() for v in values]
    elif p.suffix.lower() == ".xlsx":
        from openpyxl import load_workbook

        book = load_workbook(io.BytesIO(content) if content is not None else p, data_only=True)
        ws = book[sheet] if sheet else book.worksheets[0]
        sheet = ws.title
        grid = {i: ["" if v is None else str(v).strip() for v in row] for i, row in enumerate(ws.values, 1)}
        for span in ws.merged_cells.ranges:
            for r, c in span.cells:
                if header <= span.min_row <= r < header + depth:
                    grid[r][c - 1] = grid[span.min_row][span.min_col - 1]
        book.close()
    else:
        raise ValueError("支持 .csv / .xlsx")
    if any(n not in grid for n in range(header, header + depth)):
        raise ValueError("表头超出数据范围")
    heads = [grid[n] for n in range(header, header + depth)]
    cols = [
        " / ".join(dict.fromkeys(row[c] for row in heads if c < len(row) and row[c]))
        for c in range(max(map(len, heads)))
    ]
    records = {}
    for n, values in grid.items():
        if n < header + depth or not any(values):
            continue
        if any(values[len(cols) :]):
            raise ValueError(f"第 {n} 行超过表头列数")
        if any(h and val for h, val in zip(cols, values)):
            records[n] = values[: len(cols)] + [""] * (len(cols) - len(values))
    if not records or not any(cols):
        raise ValueError("没有有效数据或表头")
    return sheet, cols, records


def ontology_rules(cols, ontology, mapping):
    nodes = {x["id"]: x["name"] for x in ontology["nodeTypes"]}
    rels = {x["id"]: x for x in ontology["relationTypes"]}
    slots, pairs, rules = {}, {}, []
    for m in mapping.get("appliedMappings", mapping.get("mappings", [])):
        col, key = m["columnId"], m.get("targetKey", "")
        if not key or key.startswith("attr:"):
            continue
        if not re.fullmatch(r"c\d+", col) or int(col[1:]) >= len(cols) or col in slots:
            raise ValueError(f"无效列 {col}")
        slots[col] = key.removeprefix("node:")
        if m.get("mode", "value") == "pair":
            pairs[col] = m["ownerTypeId"]
            slots[col + ":owner"] = pairs[col]
        elif m.get("mode", "value") != "value":
            raise ValueError("未知列映射方式")
    for b in mapping["relationMappings"]:
        rules.append((rels[b["relationId"]], b["sourceColumnId"], b["targetColumnId"]))
    if not rules:
        raise ValueError("没有可核对的关系")
    for r, a, b in rules:
        if a == b or slots[a] != r["sourceType"] or slots[b] != r["targetType"]:
            raise ValueError(f"关系端点与本体不符 {r['name']}")

    def build(row, issues):
        values = defaultdict(list)
        for c, t in slots.items():
            if c.endswith(":owner"):
                continue
            raw = row[int(c[1:])]
            if not raw:
                continue
            if c not in pairs:
                values[c].append((nodes[t], raw, ""))
                continue
            for part in re.split(r"[；;。\n]|[，,](?=[^，,；;：:]+[:：])", raw):
                part = re.sub(r"^\s*\d+[.、:：]\s*", "", part).strip()
                if not part:
                    continue
                sides = re.split(r"[:：]", part, 1)
                if len(sides) != 2 or not all(x.strip() for x in sides):
                    issues.append(f"{c} 拆分待核对 {part}")
                    continue
                owner, mode = (x.strip() for x in sides)
                values[c + ":owner"].append((nodes[pairs[c]], owner, ""))
                values[c].append((nodes[t], mode, owner))

        def failure(label):
            return "故障" in label or "现象" in label

        for c in list(values):
            if c not in pairs and not c.endswith(":owner") and failure(nodes[slots[c]]):
                owners = {n for _, a, b in rules if b == c for label, n, _ in values[a] if not failure(label)}
                values[c] = [(t, n, " / ".join(sorted(owners))) for t, n, _ in values[c]]
        for r, a, b in rules:
            left, right = set(values[a]), set(values[b])
            if len(left) > 1 and len(right) > 1 and a.split(":")[0] != b.split(":")[0]:
                issues.append(f"{a} → {b} 多对多，请核对配对")
                continue
            for x in left:
                for y in right:
                    if (a + ":owner" == b and x[2] != y[1]) or (b + ":owner" == a and y[2] != x[1]):
                        continue
                    if x != y:
                        yield (*x, r["name"], *y)

    return build


def stats(items):
    return {
        "去重三元组": len(items),
        "关系名称数": len({t[3] for t in items}),
        "关系定义数": len({(t[0], t[3], t[4]) for t in items}),
        "分关系": dict(Counter(t[3] for t in sorted(items))),
        "分类型": dict(Counter(f"{t[0]} → {t[3]} → {t[4]}" for t in sorted(items))),
    }


titles = "头类型 头实体 头归属 关系 尾类型 尾实体 尾归属"


def digest(file):
    with file.open("rb") as stream:
        h = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1048576), b""):
            h.update(chunk)
        return h.hexdigest()


def preview(a):
    if not a.table.is_file():
        raise ValueError("请选择表格文件")
    file_hash = digest(a.table)
    sheet, cols, records = read_table(a.table, a.sheet, a.header, a.depth, a.encoding)
    meta = {
        "文件": a.table.name,
        "SHA256": file_hash,
        "工作表": sheet,
        "数据行": len(records),
        "随机种子": a.seed,
        "表头": cols,
        "表头起始行": a.header,
        "表头行数": a.depth,
    }
    if not a.ontology or not a.ontology.is_file():
        raise ValueError("请选择本体 JSON 文件")
    raw = a.ontology.read_bytes()
    obj = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(obj, dict):
        raise ValueError("本体文件顶层应为 JSON 对象")
    versions = obj.get("versions", [obj])
    v = next(
        (
            x
            for x in versions
            if a.version is None or str(x.get("number", x.get("version"))) == str(a.version)
        ),
        None,
    )
    if not v:
        raise ValueError("本体版本不存在")
    meta.update(
        规则="本体",
        本体ID=obj.get("id"),
        本体名称=obj.get("name") or a.ontology.stem,
        本体SHA256=hashlib.sha256(raw).hexdigest(),
        版本=v.get("number", v.get("version")),
    )
    if not meta["本体ID"] or meta["版本"] is None:
        raise ValueError("请选择包含本体 ID 和版本号的系统本体 JSON")
    return meta, records, v, Plan(cols, records, v)


def expected_rows(cols, records, ontology, mapping):
    """按原表和确认的映射建立去重基准，不读取程序抽取结果。"""
    build = ontology_rules(cols, ontology, mapping)
    refs, notes = defaultdict(list), []
    for n, row in records.items():
        issues = []
        triples = set(build(row, issues))
        for t in sorted(triples):
            refs[t].append(n)
        if not triples:
            issues.append("该行无预期三元组")
        notes.extend([n, note] for note in issues)
    return refs, notes


def sample_rows(row_numbers, seed):
    rows = sorted(row_numbers)
    return sorted(random.Random(seed).sample(rows, (len(rows) * 3 + 9) // 10))


def sample_expected(refs, sample):
    selected = set(sample)
    return {t: selected.intersection(ns) for t, ns in refs.items() if not selected.isdisjoint(ns)}


def calculate(a, snapshot, mapping):
    meta, records, v, plan = snapshot
    cols = meta["表头"]
    content = a.table.read_bytes()
    if meta["SHA256"] != hashlib.sha256(content).hexdigest() or meta["本体SHA256"] != digest(a.ontology):
        raise ValueError("文件已变更，请重新预览并确认")
    if mapping != plan.mapping():
        raise ValueError("匹配已变更，请重新确认")
    refs, notes = expected_rows(cols, records, v, mapping)
    config = dict(
        **mapping,
        本体名称=meta["本体名称"],
        版本=meta["版本"],
        表头=cols,
        列选择=[plan.targets[k] for k, o in plan.selection],
        关系选择=[plan.direction(r) + " · " + plan.state(r) for r in plan.rels],
    )
    meta["启用关系定义数"] = len(mapping["relationMappings"])
    meta.update(
        行内去重后累计=sum(map(len, refs.values())),
        待核对数=len(notes),
        预期=stats(refs),
    )
    meta["预期"]["关系边数"] = len(refs)
    a.out.mkdir(parents=True, exist_ok=True)
    save(a.out / "已确认匹配.json", config)
    save(
        a.out / "baseline.json",
        {"信息": meta, "标准": [[list(t), ns] for t, ns in refs.items()], "待核对": notes},
    )
    export(
        a.out / "预期三元组.csv",
        "来源行号 " + titles,
        ((",".join(map(str, ns)), *t) for t, ns in refs.items()),
    )
    export(a.out / "待核对.csv", "行号 原因", notes)
    return content, refs
