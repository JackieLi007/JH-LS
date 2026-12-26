"""入库后的独立抽样核验。用写入回执限定范围，判定只看 Neo4j 实际读回的边。"""

import secrets

from .baseline import sample_rows, sample_expected
from .metrics import group, stored_rows


def read_back(config, write, payload, expected):
    from neo4j import GraphDatabase, READ_ACCESS

    # 包含新建和本次 MERGE 匹配的关系，排除其他批次与知识连接生成的边。
    heads = {key[1] for key in expected}
    candidates = {item["id"] for item in payload["entities"] if item["name"] in heads}
    ids = [c["element_id"] for c in write["relationship_changes"] if c["source_entity_id"] in candidates]
    if not ids:
        return
    query = """
        MATCH (a)-[r]->(b)
        WHERE elementId(r) IN $ids AND r.source_file = $file
          AND a.ontology_id = $ontology AND b.ontology_id = $ontology
          AND a.ontology_version = $version AND b.ontology_version = $version
        RETURN labels(a), a.name, a.owner, type(r), labels(b), b.name, b.owner, r.source_rows
    """
    with GraphDatabase.driver(
        config.uri, auth=(config.user, config.password), connection_timeout=6
    ) as driver:
        with driver.session(database=config.database, default_access_mode=READ_ACCESS) as session:
            with session.begin_transaction(timeout=30) as tx:
                for start in range(0, len(ids), 1000):
                    records = tx.run(
                        query,
                        ids=ids[start : start + 1000],
                        file=payload["fileName"],
                        ontology=payload["ontology"]["id"],
                        version=payload["ontology"]["version"],
                    )
                    yield from stored_rows(record.values() for record in records)


def verify_sample(config, reference, write, payload):
    rows, refs = reference
    seed = secrets.randbits(32)
    selected = sample_rows(rows, seed)
    expected = sample_expected(refs, selected)
    metrics = dict(seed=seed, rowNumbers=selected, totalRows=len(rows), expected=len(expected), recall=None)
    if not expected:
        return dict(metrics, status="empty")
    try:
        actual, _ = group(read_back(config, write, payload, expected))
    except Exception:
        # 保留抽样凭据，不能把查询失败误报为零命中。
        from backend.system_log import log

        log.exception("import.sample_query_failed")
        return dict(metrics, status="unavailable")
    hits = expected.keys() & actual.keys()
    missing = expected.keys() - hits
    return dict(
        metrics,
        status="ok",
        matched=len(hits),
        missing=len(missing),
        recall=len(hits) / len(expected),
        sourceMismatches=sum(not expected[key] <= actual[key] for key in hits),
        missingExamples=[
            dict(rows=sorted(expected[t]), subject=t[1], predicate=t[3], object=t[5])
            for t in sorted(missing)[:10]
        ],
    )
