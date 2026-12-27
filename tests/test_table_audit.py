import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from run_table_audit import main
from table_audit.audit import compare, extract, extraction_rows, group, run
from table_audit.baseline import calculate, preview
from table_audit.database import ensure_empty
from table_audit.matching import Plan, score
from table_audit.metrics import evaluate_upload


class TableAuditTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.a = SimpleNamespace(
            table=root / "表格.csv",
            ontology=root / "本体.json",
            header=1,
            depth=1,
            version=None,
            sheet=None,
            seed=42,
            encoding="utf-8-sig",
            out=root / "结果",
            database=None,
        )
        self.v = {
            "number": 2,
            "nodeTypes": [
                {"id": "a", "name": "零部组件", "attributes": [{"name": "编号", "type": "文本"}]},
                {"id": "b", "name": "组件级故障模式"},
                {"id": "c", "name": "系统级故障模式"},
            ],
            "relationTypes": [
                {"id": "ab", "name": "存在故障", "sourceType": "a", "targetType": "b"},
                {"id": "bc", "name": "导致", "sourceType": "b", "targetType": "c"},
            ],
        }
        self.a.ontology.write_text(json.dumps({"id": "demo", "versions": [self.v]}), encoding="utf8")
        self.a.table.write_text(
            "组件故障模式,零部组件,编号\n短路,A,101\n短路,B,102\n短路,B,102\n开路,C,103\n", encoding="utf8"
        )

    def test_system_unit_example_matches_all_seven_directed_relations(self):
        folder = Path(__file__).resolve().parents[1] / "table_audit" / "示例"
        self.a.table = folder / "系统与单机故障排查样表.csv"
        self.a.ontology = folder / "系统与单机故障排查本体.json"
        snapshot = preview(self.a)
        meta, records, version, plan = snapshot
        self.assertEqual(list(records), [2])
        values = records[2]
        self.assertEqual(len(values[6].splitlines()), 4)
        mapping = plan.mapping()
        self.assertEqual(len(mapping["relationMappings"]), 7)
        content, refs = calculate(self.a, snapshot, mapping)
        expected = {
            (values[i], relation, values[j])
            for i, relation, j in [
                (0, "具有", 1),
                (1, "体现为", 2),
                (0, "包含", 3),
                (3, "具有", 4),
                (4, "体现为", 5),
                (4, "导致", 1),
                (4, "对应", 6),
            ]
        }
        self.assertEqual({(t[1], t[3], t[5]) for t in refs}, expected)
        self.assertEqual(meta["预期"]["关系名称数"], 5)
        payload = extract(meta, version, content, mapping)
        self.assertEqual(payload["counts"], {"entities": 7, "relations": 7, "triples": 7})
        self.assertEqual(group(extraction_rows(payload))[0], {t: {2} for t in refs})

    def test_confirm_before_read_or_write(self):
        with (
            patch("builtins.input", return_value="n"),
            patch("run_table_audit.run") as action,
            redirect_stdout(StringIO()),
        ):
            main([str(self.a.table), "--ontology", str(self.a.ontology), "--out", str(self.a.out)])
        action.assert_not_called()
        self.assertFalse(self.a.out.exists())

    def test_source_pinned(self):
        snap = preview(self.a)
        self.a.table.write_text("other", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "变更"):
            calculate(self.a, snap, snap[-1].mapping())
        self.assertFalse(self.a.out.exists())

    def test_real_extractor_and_duplicate_scopes(self):
        snap = preview(self.a)
        m = snap[-1].mapping()
        self.assertEqual(m["appliedMappings"][2]["ownerColumnId"], "c1")
        content, refs = calculate(self.a, snap, m)
        self.assertNotIn("抽样行号", snap[0])
        self.assertEqual(len(refs), 3)
        self.assertEqual(refs[("零部组件", "B", "", "存在故障", "组件级故障模式", "短路", "B")], [3, 4])
        actual = extract(snap[0], snap[2], content, m)
        self.assertEqual(actual["counts"]["triples"], 3)
        self.assertEqual(group(extraction_rows(actual))[0], {t: set(ns) for t, ns in refs.items()})

    def test_compound_source(self):
        self.a.table.write_text("故障原因\n连接器A：短路；连接器B：失效\n连接器A：短路\n", encoding="utf8")
        snap = preview(self.a)
        m = snap[-1].mapping()
        content, refs = calculate(self.a, snap, m)
        self.assertEqual({(t[1], t[5]) for t in refs}, {("连接器A", "短路"), ("连接器B", "失效")})
        self.assertEqual(set(refs), set(group(extraction_rows(extract(snap[0], snap[2], content, m)))[0]))

    def test_duplicate_columns_and_ambiguous_level(self):
        self.assertEqual(score("组件故障模式", "系统级故障模式")[0], 0)
        plan = Plan(["零部组件", "组件故障模式", "故障模式"], {2: ["A", "开路", "短路"]}, self.v)
        self.assertIsNone(plan.selection[2][0])
        plan.set_column(2, "node:b")
        with self.assertRaises(ValueError):
            plan.mapping()
        plan.bind(plan.rels[0], ("c0", "c2"))
        self.assertEqual(plan.mapping()["relationMappings"][0]["targetColumnId"], "c2")

    def test_reverse_missing_and_bad_source(self):
        t = ("设备", "A", "", "发生", "故障", "B", "A")
        u = ("设备", "C", "", "发生", "故障", "D", "C")
        wrong = (*u[4:], u[3], *u[:3])
        refs = {t: [2], u: [3]}
        data = compare(refs, [(t, [2]), (wrong, [3])], [2, 3], self.a.out.parent, "抽取")
        self.assertEqual(data["精确率"], 0.5)
        self.assertEqual(data["关系边数"], 2)
        self.assertIn("方向相反", (self.a.out.parent / "抽取差异.csv").read_text(encoding="utf-8-sig"))
        db = compare(refs, [(t, [4]), (t, [4])], [2, 3], self.a.out.parent, "入库")
        self.assertEqual(db["抽样召回率"], 0.5)
        self.assertEqual(db["抽样含来源召回率"], 0)
        self.assertEqual(db["重复边"], 1)

    def test_no_denominator(self):
        data = compare({}, [], [2], self.a.out.parent, "入库")
        self.assertIsNone(data["精确率"])
        self.assertIsNone(data["抽样召回率"])

    def test_refuse_populated_db(self):
        session = Mock()
        session.run.return_value.single.return_value = {"present": 1}
        with self.assertRaisesRegex(ValueError, "已有数据"):
            ensure_empty(session)

    def test_distinct_stage_results(self):
        snap = preview(self.a)
        with (
            patch("table_audit.audit.test_database"),
            patch("table_audit.audit.imported_session"),
            patch("table_audit.audit.read_all", return_value=(0, [])),
        ):
            report = run(self.a, snap, snap[-1].mapping(), lambda x: None)
        self.assertEqual(len(report["表格"]["抽样行号"]), 2)
        self.assertEqual(report["抽取"]["精确率"], 1)
        self.assertEqual(report["入库"]["抽样召回率"], 0)
        self.assertEqual(report["判定"], "不通过")

    def test_xlsx_merged_header(self):
        from openpyxl import Workbook

        self.a.table = self.a.table.with_suffix(".xlsx")
        self.a.depth = 2
        w = Workbook()
        ws = w.active
        ws.append(["组件", None, "零部组件"])
        ws.append(["故障模式", "编号", None])
        ws.merge_cells("A1:B1")
        ws.merge_cells("C1:C2")
        ws.append(["短路", "101", "开关"])
        w.save(self.a.table)
        w.close()
        snap = preview(self.a)
        m = snap[-1].mapping()
        content, refs = calculate(self.a, snap, m)
        self.assertEqual(len(refs), 1)
        self.assertEqual(extract(snap[0], snap[2], content, m)["counts"]["triples"], 1)
        upload = {
            "fileName": self.a.table.name,
            "sheet": ws.title,
            "ontology": snap[2],
            "headerRow": 1,
            "headerDepth": 2,
        }
        metrics, reference = evaluate_upload(
            upload,
            content,
            m["appliedMappings"],
            m["relationMappings"],
            extract(snap[0], snap[2], content, m),
        )
        self.assertEqual((metrics["expected"], metrics["matched"], metrics["precision"]), (1, 1, 1))
        self.assertEqual(reference[0], (3,))


class SampleRecallTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("table_audit.recall.secrets.randbits", return_value=42))
        self.t = ("设备", "A", "", "发生", "故障", "B", "A")
        self.u = ("设备", "C", "", "发生", "故障", "D", "C")

    def test_sample_from_original_even_if_rows_missing_from_extractor(self):
        from table_audit.recall import verify_sample

        refs = {self.t: [2, 3, 4], self.u: [6, 12, 13], ("设备", "E", "", "发生", "故障", "F", "E"): [7]}
        reversed_edge = (*self.u[4:], self.u[3], *self.u[:3])
        with patch(
            "table_audit.recall.read_back",
            return_value=[(self.t, [2]), (self.t, [2]), (reversed_edge, [6, 12])],
        ) as read:
            m = verify_sample("db", (range(2, 14), refs), {}, {})
        self.assertEqual(read.call_args.args[3], {self.t: {2, 3}, self.u: {6, 12}})
        self.assertEqual(m["rowNumbers"], [2, 3, 6, 12])
        self.assertEqual((m["expected"], m["matched"], m["missing"], m["recall"]), (2, 1, 1, 0.5))
        self.assertEqual(m["sourceMismatches"], 1)
        self.assertEqual(m["missingExamples"][0]["rows"], [6, 12])

    def test_empty_sample_and_query_error_are_not_zero_recall(self):
        from table_audit.recall import verify_sample

        with (
            patch("table_audit.recall.read_back", side_effect=TimeoutError) as read,
            patch("backend.system_log.log.exception"),
        ):
            empty = verify_sample(None, ([2], {}), {}, {})
            self.assertEqual(empty["status"], "empty")
            self.assertIsNone(empty["recall"])
            read.assert_not_called()
            failed = verify_sample(None, ([2], {self.t: [2]}), {}, {})
            self.assertEqual(failed["status"], "unavailable")
            self.assertIsNone(failed["recall"])
            self.assertEqual(failed["rowNumbers"], [2])

    def test_only_current_import_in_target_database(self):
        from table_audit.recall import verify_sample

        cfg = SimpleNamespace(uri="bolt://localhost", user="u", password="p", database="testgraph")
        write = {
            "relationship_changes": [
                {"element_id": "r1", "source_entity_id": "a"},
                {"element_id": "r2", "source_entity_id": "c"},
            ],
            "link_relationship_changes": [{"element_id": "linked", "source_entity_id": "a"}],
        }
        payload = {
            "fileName": "test.csv",
            "ontology": {"id": "test", "version": 2},
            "entities": [{"name": "A", "id": "a"}, {"name": "C", "id": "c"}],
        }
        with patch("neo4j.GraphDatabase.driver") as create:
            driver = create.return_value.__enter__.return_value
            session = driver.session.return_value.__enter__.return_value
            tx = session.begin_transaction.return_value.__enter__.return_value
            tx.run.return_value = []
            m = verify_sample(cfg, ([2], {self.t: [2]}), write, payload)
            self.assertEqual(m["recall"], 0)
            self.assertEqual(driver.session.call_args.kwargs["database"], "testgraph")
            self.assertEqual(
                tx.run.call_args.kwargs, dict(ids=["r1"], file="test.csv", ontology="test", version=2)
            )
            self.assertIn("elementId(r) IN $ids", tx.run.call_args.args[0])
