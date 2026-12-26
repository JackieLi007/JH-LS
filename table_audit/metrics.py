"""表格抽取指标。只使用本次提交的原表、本体快照、确认映射与抽取结果。"""

from collections import Counter, defaultdict
from pathlib import Path

from .baseline import expected_rows, read_table


def extraction_rows(payload):
    nodes = {n["id"]: (n["type"], n["name"], n["properties"].get("owner", "")) for n in payload["entities"]}
    rels = {r["id"]: r["name"] for r in payload["relations"]}
    for t in payload["triples"]:
        yield (
            (*nodes[t["subject_id"]], rels[t["predicate_id"]], *nodes[t["object_id"]]),
            t["properties"].get("source_rows", []),
        )


def measure(expected, actual):
    """同一文件内按有向三元组去重。未抽取到三元组时没有精确率分母。"""
    hits = len(expected & actual)
    return {
        "expected": len(expected),
        "actual": len(actual),
        "matched": hits,
        "missing": len(expected) - hits,
        "extra": len(actual) - hits,
        "precision": hits / len(actual) if actual else None,
        "recall": hits / len(expected) if expected else None,
    }


def evaluate_upload(snapshot, content, mappings, relations, result):
    if not relations:
        return {"status": "no_relations", "precision": None}, None
    _, cols, records = read_table(
        Path(snapshot["fileName"]),
        snapshot["sheet"],
        int(snapshot["headerRow"]),
        int(snapshot["headerDepth"]),
        content=content,
    )
    refs, notes = expected_rows(
        cols,
        records,
        snapshot["ontology"],
        {"appliedMappings": mappings, "relationMappings": relations},
    )
    actual = {triple for triple, _ in extraction_rows(result)}
    scores = measure(refs.keys(), actual)
    review = {row for row, reason in notes if reason != "该行无预期三元组"}
    metrics = {
        **scores,
        "status": "review" if review else "ok",
        "reviewRows": len(review),
    }
    # 保留全部原表行号，包括抽取程序完全漏掉的行。入库成功后再随机抽样。
    return metrics, (tuple(records), refs)


def stored_rows(records):
    for labels1, name1, owner1, rel, labels2, name2, owner2, rows in records:
        yield (
            (
                "|".join(sorted(labels1)),
                name1 or "",
                owner1 or "",
                rel,
                "|".join(sorted(labels2)),
                name2 or "",
                owner2 or "",
            ),
            rows or [],
        )


def group(rows):
    refs = defaultdict(set)
    counts = Counter()
    for key, source in rows:
        counts[key] += 1
        refs[key].update(int(i) for i in source if str(i).isdigit())
    return refs, counts
