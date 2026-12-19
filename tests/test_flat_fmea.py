import csv
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from unittest.mock import Mock
from types import SimpleNamespace
from zipfile import ZipFile

from import_flat_fmea import ATTRIBUTES, build_payload, final_effect, read_records, write_to_graph


def record(row=2, **changes):
    values = {'系统树节点': '贮箱', '功能': '贮存推进剂', '故障模式名称': '密封损坏',
              '高一层级影响': '推进剂泄漏', '最终影响': '任务失败（结构系统）',
              '故障原因': '密封圈缺陷', '任务阶段': '飞行阶段', '严酷度等级': 'I',
              '是否单点': '是', '发生概率等级': 'E', '设计措施': '加强检查'}
    values.update(changes)
    return {'sheet': 'FMEA', 'row': row, 'values': values, 'original': dict(values)}


class FlatFmeaTests(unittest.TestCase):
    def test_schema_and_attributes(self):
        payload, report = build_payload([record()], 'test.csv')
        self.assertEqual({n['type'] for n in payload['entities']},
                         {'单机', '系统', '单机级故障模式', '高一层级影响', '系统级故障模式'})
        machine = next(n for n in payload['entities'] if n['type'] == '单机')
        for key in ATTRIBUTES:
            self.assertEqual(machine['properties'][key], [record()['values'][key]])
        self.assertEqual(len(payload['triples']), 4)
        self.assertEqual(report['issueRows'], 0)
        self.assertEqual(json.loads(machine['properties']['FMEA原始行'][0])['row'], 2)

    def test_aggregation_and_context(self):
        records = [record(), record(3, **{'故障模式名称': '结构损坏', '功能': '承载'})]
        payload, _ = build_payload(records, 'test.csv')
        machine = next(n for n in payload['entities'] if n['type'] == '单机')
        self.assertEqual(machine['properties']['功能'], ['贮存推进剂', '承载'])
        self.assertEqual(sum(n['type'] == '高一层级影响' for n in payload['entities']), 2)
        again, _ = build_payload(list(reversed(records)), 'other.csv')
        self.assertEqual({n['id'] for n in payload['entities']}, {n['id'] for n in again['entities']})

    def test_final_effect_pairing(self):
        payload, _ = build_payload([record(**{'最终影响': '任务失败（结构系统）；控制失效(控制系统)'})], 'test')
        nodes = {n['id']: n for n in payload['entities']}
        pairs = {(nodes[t['subject_id']]['name'], nodes[t['object_id']]['name'])
                 for t in payload['triples'] if nodes[t['subject_id']]['type'] == '系统'}
        self.assertEqual(pairs, {('结构系统', '任务失败'), ('控制系统', '控制失效')})
        self.assertEqual(final_effect('任务失败（结构系统）（Ⅲ部）')[:2], ('任务失败（Ⅲ部）', ['结构系统']))
        self.assertTrue(final_effect('任务失败（结构系统')[2])

    def test_missing_fields_retained(self):
        payload, report = build_payload([record(**{'故障模式名称': '', '最终影响': '任务失败'}),
                                         record(3, **{'系统树节点': ''})], 'test')
        self.assertEqual(report['retainedRows'], 1)
        self.assertEqual(report['skippedRows'], 1)
        self.assertTrue(any(n['type'] == '高一层级影响' for n in payload['entities']))
        self.assertFalse(any(n['type'] == '系统' for n in payload['entities']))

    def test_csv_alias_and_optional_fill(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'test.csv'
            with path.open('w', encoding='utf-8-sig', newline='') as f:
                writer = csv.writer(f)
                writer.writerows([['系统树节点', '故障模式名称', '功能', '高一层次影响'],
                                  ['贮箱', '损坏', '承载\n贮存', '失效'], ['', '泄漏', '', '失效']])
            rows, _ = read_records(path)
            self.assertEqual(rows[1]['row'], 4)
            self.assertEqual(rows[1]['values']['系统树节点'], '')
            rows, _ = read_records(path, fill_down=True)
            self.assertEqual(rows[1]['values']['系统树节点'], '贮箱')
            self.assertEqual(rows[1]['values']['高一层级影响'], '失效')
            self.assertEqual(rows[1]['original']['系统树节点'], '')

    def test_xlsx_merges(self):
        ns = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
        def cell(ref, text):
            return f'<c r="{ref}" t="inlineStr"><is><t>{text}</t></is></c>'
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'test.xlsx'
            with ZipFile(path, 'w') as z:
                z.writestr('xl/workbook.xml', f'<workbook xmlns="{ns}" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="FMEA" sheetId="1" r:id="rId1"/></sheets></workbook>')
                z.writestr('xl/_rels/workbook.xml.rels', '<Relationships><Relationship Id="rId1" Target="/xl/worksheets/sheet1.xml"/></Relationships>')
                z.writestr('xl/worksheets/sheet1.xml', f'<worksheet xmlns="{ns}"><sheetData><row r="1">{cell("A1", "系统树节点")}{cell("B1", "故障模式名称")}</row><row r="2">{cell("A2", "贮箱")}{cell("B2", "损坏")}</row><row r="3">{cell("B3", "泄漏")}</row></sheetData><mergeCells><mergeCell ref="A2:A3"/></mergeCells></worksheet>')
            rows, _ = read_records(path)
            self.assertEqual([r['values']['系统树节点'] for r in rows], ['贮箱', '贮箱'])

    def test_existing_writer_and_versioning(self):
        config = SimpleNamespace(database='test-db')
        touch = Mock()
        ingest = Mock(return_value={'write': {'created_nodes': 5}})
        modules = {
            'backend.graph_registry': SimpleNamespace(default_graph=Mock(),
                graph_report_dir=Mock(return_value=Path('reports')),
                graph_version_history_path=Mock(return_value=Path('history.json')), touch_graph=touch),
            'backend.kg_pipeline_service': SimpleNamespace(get_neo4j_config=Mock(return_value=config)),
            'kg_tool.triple_ingest': SimpleNamespace(ingest_triples_json=ingest),
        }
        with patch.dict('sys.modules', modules):
            payload, _ = build_payload([record()], 'test')
            result = write_to_graph(payload, 'test-db')
            self.assertEqual(result['graphDatabase'], 'test-db')
            self.assertFalse(ingest.call_args.kwargs['run_linking'])
            self.assertTrue(ingest.call_args.kwargs['record_version'])
            self.assertEqual(ingest.call_args.kwargs['version_history_path'], Path('history.json'))
            touch.assert_called_once_with('test-db')


if __name__ == '__main__':
    unittest.main()
