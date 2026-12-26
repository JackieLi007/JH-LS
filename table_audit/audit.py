"""独立预期、项目实际抽取、数据库读回三份数据始终分开。"""

from datetime import datetime
from pathlib import Path

from .baseline import calculate, export, save, stats, titles, sample_rows, sample_expected
from .database import imported_session, read_all, test_database
from .metrics import extraction_rows, group, measure, stored_rows


def extract(meta, version, content, mapping):
    from backend.kg_pipeline_service import (
        normalize_extraction_result_to_triple_payload,
    )
    from backend.ontology_table_service import extract_table

    ontology = dict(
        id=meta["本体ID"],
        name=meta["本体名称"],
        version=meta["版本"],
        nodeTypes=version["nodeTypes"],
        relationTypes=version["relationTypes"],
    )
    snapshot = dict(
        ontology=ontology,
        fileName=meta["文件"],
        sheet="" if meta["文件"].lower().endswith(".csv") else meta["工作表"],
        headerRow=meta["表头起始行"],
        headerDepth=meta["表头行数"],
    )
    result = extract_table(snapshot, content, mapping["appliedMappings"], mapping["relationMappings"])
    return normalize_extraction_result_to_triple_payload(result)


def ratio(n, d):
    return n / d if d else None


def percent(value):
    return f"{value:.2%}" if value is not None else "无分母，未计算"


def nums(ns):
    return ",".join(map(str, sorted(ns)))


def compare(refs, rows, sample, out, stage):
    actual, counts = group(rows)
    keys, found = set(refs), set(actual)
    scores = measure(keys, found)
    common = keys & found
    wrong_rows = {t for t in common if set(refs[t]) != actual[t]}
    by_ends = {(t[:3], t[4:]) for t in found}

    def verdict(t):
        if t not in keys:
            return "多余"
        if t in found:
            if t in wrong_rows:
                return "来源行不符"
            return "重复边" if counts[t] > 1 else "命中"
        if (*t[4:], t[3], *t[:3]) in found:
            return "方向相反"
        if (t[:3], t[4:]) in by_ends:
            return "关系名错误"
        return "遗漏"

    export(
        out / f"{stage}三元组.csv",
        "来源行号 边数 " + titles,
        ((nums(actual[t]), counts[t], *t) for t in sorted(found)),
    )
    export(
        out / f"{stage}差异.csv",
        "判定 预期行号 实际行号 实际边数 " + titles,
        (
            (verdict(t), nums(refs.get(t, [])), nums(actual.get(t, [])), counts[t], *t)
            for t in sorted(keys | found)
            if verdict(t) != "命中"
        ),
    )
    result = dict(
        stats(found),
        关系边数=sum(counts.values()),
        重复边=sum(counts.values()) - len(found),
        命中=scores["matched"],
        多余=scores["extra"],
        遗漏=scores["missing"],
        来源行不符=len(wrong_rows),
        精确率=scores["precision"],
        全量召回率=scores["recall"],
    )
    if stage == "入库":
        expected = sample_expected(refs, sample)
        hits = set(expected) & found
        valid = {t for t in hits if expected[t] <= actual[t]}
        result.update(
            抽样预期=len(expected),
            抽样命中=len(hits),
            抽样召回率=ratio(len(hits), len(expected)),
            抽样来源一致命中=len(valid),
            抽样含来源召回率=ratio(len(valid), len(expected)),
        )
        export(
            out / "抽样核验.csv",
            "抽样行号 判定 " + titles + " 库内行号",
            (
                (nums(expected[t]), verdict(t), *t, nums(actual.get(t, [])))
                for t in sorted(expected, key=lambda t: (min(expected[t]), t))
            ),
        )
    return result


def render(report):
    m = report["表格"]
    exp = m["预期"]
    ext = report.get("抽取", {})
    db = report.get("入库", {})
    lines = [
        f"# 表格抽取与入库测试 · 三元组核验{report['判定']}",
        "",
        f"{m['文件']}　{m['工作表']}　{m['数据行']} 行　{m['本体名称']} V{m['版本']}",
        f"测试目标为{report['目标']}。只评估已确认的本体关系，不添加后续知识连接。",
        "",
    ]
    if ext:
        lines += [
            f"- 抽取准确率（精确率）为 {percent(ext['精确率'])}，正确 {ext['命中']} 条，实际抽取去重后 {ext['去重三元组']} 条。",
            f"- 全量抽取召回率为 {percent(ext['全量召回率'])}，遗漏 {ext['遗漏']} 条，多余 {ext['多余']} 条。",
        ]
    if db:
        lines += [
            f"- Neo4j 抽样召回率为 {percent(db['抽样召回率'])}，样本预期 {db['抽样预期']} 条，命中 {db['抽样命中']} 条。",
            f"- 要求抽样来源行号同时正确时，召回率为 {percent(db['抽样含来源召回率'])}。",
            f"- 库中共 {db['节点数']} 个节点，遗漏 {db['遗漏']} 条，多余 {db['多余']} 条，重复关系 {db['重复边']} 条，来源不符 {db['来源行不符']} 条。",
        ]
    else:
        lines.append("- 未完成 Neo4j 读回，抽样召回率未计算。")
    lines += ["", "| 指标 | 表格预期 | 程序抽取 | Neo4j 读回 |", "|---|---:|---:|---:|"]

    def line(k, values):
        lines.append(
            "| " + str(k).replace("|", "／").replace("\n", " ") + " | " + " | ".join(map(str, values)) + " |"
        )

    groups = [exp, ext, db]
    for k in ("去重三元组", "关系边数", "关系名称数", "关系定义数"):
        line(k, [g.get(k, "—") for g in groups])
    for key in ("分关系", "分类型"):
        for name in sorted(set().union(*(g.get(key, {}) for g in groups))):
            line(name, [g[key].get(name, 0) if g else "—" for g in groups])
    if "抽样行号" in m:
        lines += [
            "",
            f"抽样按原始非空行的 30% 向上取整，随机种子为 {m['随机种子']}，共 {len(m['抽样行号'])} 行。",
            f"原表行号为 {nums(m['抽样行号'])}。",
        ]
    lines += [
        "",
        f"基准待核对提示 {m['待核对数']} 条。确认的关系定义共 {m['启用关系定义数']} 项。",
    ]
    if ext:
        lines.append(
            f"程序原始输出包含 {ext['原始关系定义数']} 项关系定义，抽取行报告有 {ext['提示行数']} 行提示，详见抽取提示.csv。"
        )
        if ext["属性冲突行数"]:
            lines.append(
                f"共有 {ext['属性冲突行数']} 行发生属性冲突，同一节点的同名属性仅保留首次值。属性完整性不计入三元组指标。"
            )
    lines += [
        "",
        "按头尾名称、类型、归属与关系方向逐条匹配。相同三元组只计一次，来源行单独核验。"
        "关系定义按起点类型、关系名、终点类型区分。表格基准由独立规则生成，业务含义需人工复核。",
    ]
    return "\n".join(lines) + "\n"


def run(a, snapshot, mapping, progress=print):
    meta, _, version, _ = snapshot
    if a.out is None:
        a.out = (
            Path(__file__).resolve().parents[1]
            / "test-results"
            / "table-audit"
            / (a.table.stem + "_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
        )
    if a.out.exists() and any(a.out.iterdir()):
        raise ValueError("输出目录非空，请换一个目录，以免混入其他测试结果。")
    progress("1/3　从原表独立生成预期三元组…")
    content, refs = calculate(a, snapshot, mapping)
    report = {
        "表格": meta,
        "目标": "独立空库 " + a.database if a.database else "本机临时 Neo4j 空库",
        "判定": "未完成",
    }

    def write():
        save(a.out / "测试结果.json", report)
        (a.out / "测试报告.md").write_text(render(report), encoding="utf8")

    write()
    progress(f"2/3　表格预期 {len(refs)} 条。正在运行项目的本体表格抽取程序…")
    payload = extract(meta, version, content, mapping)
    save(a.out / "实际抽取.json", payload)
    ext = compare(refs, extraction_rows(payload), None, a.out, "抽取")
    issues = payload["rowReport"]["rows"]
    export(
        a.out / "抽取提示.csv",
        "行号 状态 列名 原文 提示",
        (
            (row["rowNumber"], row["status"], item["field"], item["rawText"], item["reason"])
            for row in issues
            for item in row["omissions"]
        ),
    )
    conflicts = sum(any("冲突属性" in item["reason"] for item in row["omissions"]) for row in issues)
    ext.update(原始关系定义数=len(payload["relations"]), 提示行数=len(issues), 属性冲突行数=conflicts)
    report["抽取"] = ext
    write()
    progress(f"3/3　抽取 {ext['去重三元组']} 条，准确率 {percent(ext['精确率'])}。正在连接{report['目标']}…")
    with test_database(a) as config, imported_session(config, payload, progress) as session:
        progress("入库完成，正在从原表随机抽取 30% 的数据行并查询 Neo4j…")
        raw = snapshot[1]
        sample = sample_rows(raw, a.seed)
        meta["抽样行号"] = sample
        export(a.out / "抽样原文.csv", ["来源行号", *meta["表头"]], [[n, *raw[n]] for n in sample])
        write()
        node_count, records = read_all(session)
        db = compare(refs, stored_rows(records), meta["抽样行号"], a.out, "入库")
        db["节点数"] = node_count
        report["入库"] = db
    if any(g[k] for g in (ext, db) for k in ("遗漏", "多余", "来源行不符", "重复边")):
        report["判定"] = "不通过"
    elif not db["抽样预期"] or meta["待核对数"]:
        report["判定"] = "待复核"
    else:
        report["判定"] = "通过"
    write()
    return report
