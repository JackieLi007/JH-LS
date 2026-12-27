import io
import json
import sys
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError
from xml.etree import ElementTree as ET

import batch_query_top5_to_excel as batch


class DeviceQueryTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / '清单.xlsx'

    def test_queries_each_nonempty_device_in_order_and_writes_results(self):
        batch.write_xlsx([
            ['待测设备清单'],
            ['序号', ' 设备\n名称 ', '备注'],
            ['1', ' 01-泵 ', '备用'],
            ['2', '  ', '忽略此行'],
            ['3', '24V 电源'],
            ['4', '01-泵'],
        ], self.path)
        requests = []

        def respond(request, timeout):
            body = json.loads(request.data)
            requests.append((request.full_url, request.get_method(), request.get_header('X-kg-database'), body))
            payload = {'result': {'topMatches': [{'name': '匹配' + body['text']}]}}
            return io.BytesIO(json.dumps(payload).encode())

        with patch.object(sys, 'argv', ['batch']), \
                patch.object(batch, 'INPUT_FILE', str(self.path)), \
                patch.object(batch, 'GRAPH_DATABASE', ''), \
                patch.object(batch.urlrequest, 'urlopen', respond), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(batch.main(), 0, errors.getvalue())

        self.assertEqual(requests, [
            ('http://127.0.0.1:5001/api/query', 'POST', None, {'text': name})
            for name in ['01-泵', '24V 电源', '01-泵']
        ])
        with zipfile.ZipFile(self.path.with_name('清单_top5.xlsx')) as output:
            sheet = ET.fromstring(output.read('xl/worksheets/sheet1.xml'))
        self.assertEqual(sheet.findtext('.//{*}c[@r="B3"]//{*}t'), '匹配24V 电源')

    def test_selected_graph_and_exact_name_candidates_keep_backend_order(self):
        batch.write_xlsx([['设备名称'], ['液氧阀']], self.path)
        matches = [
            {'rank': rank, 'id': node_id, 'owner': owner, 'name': '液氧阀', 'confidence': 100,
             'ranking': {'method': 'exact-name'}}
            for rank, node_id, owner in [(1, 'valve-b', '乙支路'), (2, 'valve-a', '甲支路')]
        ]
        response = io.BytesIO(json.dumps({'result': {'topMatches': matches}}).encode())
        args = ['batch', str(self.path), '--graph', 'kg-valves', '--detail']
        with patch.object(sys, 'argv', args), patch.object(batch, 'GRAPH_DATABASE', 'kg-default'), \
                patch.object(batch.urlrequest, 'urlopen', return_value=response) as send, \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(batch.main(), 0, errors.getvalue())
        request = send.call_args.args[0]
        self.assertEqual(request.get_header('X-kg-database'), 'kg-valves')
        self.assertEqual(json.loads(request.data), {'text': '液氧阀'})
        with zipfile.ZipFile(self.path.with_name('清单_top5.xlsx')) as output:
            sheet = ET.fromstring(output.read('xl/worksheets/sheet1.xml'))
        cells = [cell.findtext('.//{*}t', '') for cell in sheet.findall('.//{*}row[@r="2"]/{*}c')]
        self.assertIn('valve-b', cells[1])
        self.assertIn('精确匹配', cells[1])
        self.assertIn('valve-a', cells[2])
        self.assertEqual(cells[3:], ['', '', ''])

    def test_list_graphs_without_workbook_uses_same_api_prefix(self):
        payload = {'defaultDatabase': 'kg-a', 'graphs': [
            {'database': 'kg-a', 'name': '试验库', 'available': True},
            {'database': 'kg-b', 'name': '备用库', 'available': False},
        ]}
        args = ['batch', '--api-url', 'http://localhost:8020/demo/api/query', '--list-graphs']
        with patch.object(sys, 'argv', args), redirect_stdout(io.StringIO()) as output, \
                patch.object(batch.urlrequest, 'urlopen', return_value=io.BytesIO(json.dumps(payload).encode())) as send:
            self.assertEqual(batch.main(), 0)
        request = send.call_args.args[0]
        self.assertEqual((request.get_method(), request.full_url), ('GET', 'http://localhost:8020/demo/api/graphs'))
        for text in ['kg-a', '试验库', '默认', 'kg-b', '不可用']:
            self.assertIn(text, output.getvalue())

    def test_only_query_miss_is_treated_as_an_empty_404(self):
        miss = {'success': False, 'code': 404, 'message': '未匹配到图谱节点', 'result': {'topMatches': []}}
        for status, payload in [(404, miss), (404, {'message': '路径不存在'}), (400, {'error': '图谱不存在'})]:
            error = HTTPError(batch.DEFAULT_API_URL, status, '', {}, io.BytesIO(json.dumps(payload).encode()))
            with self.subTest(payload=payload), patch.object(batch.urlrequest, 'urlopen', side_effect=error):
                if payload is miss:
                    self.assertEqual(batch.query_current_api(batch.DEFAULT_API_URL, '阀', 2), [])
                else:
                    with self.assertRaisesRegex(RuntimeError, payload.get('message') or payload['error']):
                        batch.query_current_api(batch.DEFAULT_API_URL, '阀', 2)

    def test_fault_chain_detail_preserves_decimal_confidence(self):
        matches = batch.normalize_match_list([
            {'name': '流量波动', 'confidence': 85.7, 'ranking': {'method': 'fault-chain', 'faultChainScore': 0.81}},
        ])
        self.assertEqual(batch.format_match(matches[0], False), '流量波动')
        detail = batch.format_match(matches[0], True)
        self.assertIn('故障链', detail)
        self.assertIn('85.7%', detail)

    def test_blank_path_prompts_for_input_file(self):
        with patch.object(sys, 'argv', ['batch']), patch.object(batch, 'INPUT_FILE', ''), \
                redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(batch.main(), 1)
        self.assertIn('INPUT_FILE', errors.getvalue())

    def test_output_cannot_overwrite_source_workbook(self):
        batch.write_xlsx([['设备名称'], ['1号泵']], self.path)
        original = self.path.read_bytes()
        with patch.object(sys, 'argv', ['batch', str(self.path), '-o', str(self.path)]), \
                patch.object(batch, 'request_json', return_value={}), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(batch.main(), 1)
        self.assertEqual(self.path.read_bytes(), original)

    def test_reads_workbook_with_absolute_sheet_target_and_sparse_rows(self):
        with zipfile.ZipFile(self.path, 'w') as book:
            book.writestr('xl/workbook.xml', batch.build_workbook_xml())
            book.writestr('xl/_rels/workbook.xml.rels', batch.build_workbook_rels_xml().replace(
                'Target="worksheets/', 'Target="/xl/worksheets/',
            ))
            ns = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
            book.writestr('xl/sharedStrings.xml', f'<sst xmlns="{ns}"><si><t>设备名称</t></si><si><t>3号机</t></si></sst>')
            book.writestr('xl/worksheets/sheet1.xml', f'''<worksheet xmlns="{ns}"><sheetData>
                <row r="1"><c r="A1"><v>1</v></c><c r="C1" t="s"><v>0</v></c></row>
                <row r="2"><c r="C2" t="s"><v>1</v></c></row>
            </sheetData></worksheet>''')
        self.assertEqual(batch.read_queries(str(self.path)), ['3号机'])

    def test_requires_device_name_header(self):
        batch.write_xlsx([['序号', '备注'], ['1', '设备名称不在此表']], self.path)
        with self.assertRaisesRegex(ValueError, '设备名称'):
            batch.read_queries(str(self.path))

    def test_reads_quoted_csv_device_names(self):
        path = self.path.with_suffix('.csv')
        path.write_text('序号,设备名称\n1,"电机,A"\n2,\n3,2号阀\n', encoding='gb18030')
        self.assertEqual(batch.read_queries(str(path)), ['电机,A', '2号阀'])


class QueryInputTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / '测试.xlsx'

    def run_batch(self, *args):
        with patch.object(sys, 'argv', ['batch', *map(str, args)]), \
                patch.object(batch, 'request_json', return_value={'result': {'topMatches': []}}) as request, \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as errors:
            try:
                code = batch.main()
            except SystemExit as exc:
                code = exc.code
        return code, [call.args[1]['text'] for call in request.call_args_list], errors.getvalue()

    def first_column(self, filename):
        with zipfile.ZipFile(self.path.with_name(filename)) as output:
            sheet = ET.fromstring(output.read('xl/worksheets/sheet1.xml'))
        return [row.findtext('{*}c//{*}t', '') for row in sheet.findall('.//{*}row')]

    def test_device_and_symptom_columns_are_independent_and_save_separately(self):
        batch.write_xlsx([
            ['测试清单'],
            ['序号', ' 故障\n现象 ', '设备名称'],
            ['1', ' 电压波动 ', '1号泵'],
            ['2', '', '24V 电源'],
            ['3', '无法启动', ''],
            ['4', '电压波动', '1号泵'],
        ], self.path)
        devices = ['1号泵', '24V 电源', '1号泵']
        symptoms = ['电压波动', '无法启动', '电压波动']
        self.assertEqual(self.run_batch(self.path), (0, devices, ''))
        self.assertEqual(self.run_batch(self.path, '--mode', 'symptom', '--sheet', 'Top5'), (0, symptoms, ''))
        self.assertEqual(self.first_column('测试_top5.xlsx'), ['设备名称', *devices])
        self.assertEqual(self.first_column('测试_故障现象_top5.xlsx'), ['故障现象', *symptoms])

    def test_auto_detects_symptom_csv_and_keeps_quoted_cells_intact(self):
        path = self.path.with_suffix('.csv')
        path.write_text('序号,故障现象\n1,"电压过低,无法启动"\n2,"过热\n报警"\n', encoding='gb18030')
        expected = ['电压过低,无法启动', '过热\n报警']
        self.assertEqual(self.run_batch(path), (0, expected, ''))
        self.assertEqual(self.first_column('测试_故障现象_top5.xlsx'), ['故障现象', *expected])

    def test_fmea_tree_node_and_failure_mode_are_separate_inputs(self):
        batch.write_xlsx([
            ['系统树节点', '功能', '故障模式名称', '故障原因', '高一层次影响', '最终影响'],
            ['01-泵', '加压', '出口压力不足', '磨损', '流量下降', '供液不足'],
            ['01-泵', '加压', '介质外漏', '密封损坏'],
            ['2号阀', '关断', '介质外漏'],
        ], self.path)
        devices = ['01-泵', '01-泵', '2号阀']
        faults = ['出口压力不足', '介质外漏', '介质外漏']
        for mode, expected in [('auto', devices), ('device', devices), ('symptom', faults)]:
            with self.subTest(mode=mode):
                args = [] if mode == 'auto' else ['--mode', mode]
                self.assertEqual(self.run_batch(self.path, '--sheet', 'Top5', *args), (0, expected, ''))
                if mode == 'symptom':
                    self.assertEqual(self.first_column('测试_故障现象_top5.xlsx'), ['故障现象', *faults])
                else:
                    self.assertEqual(self.first_column('测试_top5.xlsx'), ['设备名称', *devices])

    def test_fmea_headers_can_move_and_have_whitespace_or_blank_rows(self):
        path = self.path.with_suffix('.csv')
        path.write_text('FMEA表\n故障原因,"故障模式\n名称", 系统树 节点 \n'
                        '阻塞,压力过高,泵\n受损,,阀\n,无法启动,\n', encoding='utf-8-sig')
        self.assertEqual(self.run_batch(path), (0, ['泵', '阀'], ''))
        self.assertEqual(self.run_batch(path, '--mode', '故障现象'), (0, ['压力过高', '无法启动'], ''))
        self.assertEqual(self.run_batch(path, '--mode', '设备名称'), (0, ['泵', '阀'], ''))

    def test_standard_columns_take_priority_unless_fmea_header_is_explicit(self):
        batch.write_xlsx([
            ['系统树节点', '故障模式名称', '设备名称', '故障现象'],
            ['支路', '无法关断', '电磁阀', '流量持续偏大'],
        ], self.path)
        for mode, expected in [('auto', '电磁阀'), ('device', '电磁阀'), ('symptom', '流量持续偏大'),
                               ('系统树节点', '支路'), ('故障模式名称', '无法关断')]:
            with self.subTest(mode=mode):
                self.assertEqual(self.run_batch(self.path, '--mode', mode), (0, [expected], ''))

    def test_ambiguous_fmea_header_is_rejected_before_any_request(self):
        batch.write_xlsx([['系统树节点', '故障模式名称', '故障 模式名称'], ['泵', '开路', '短路']], self.path)
        code, sent, message = self.run_batch(self.path, '--mode', 'symptom')
        self.assertEqual((code, sent), (1, []))
        self.assertIn('多个“故障模式名称”', message)

    def test_auto_reads_txt_in_order_preserving_numbers_and_repetitions(self):
        path = self.path.with_suffix('.TXT')
        expected = ['01-泵', '电压下降', '01-泵']
        for encoding in ('utf-8', 'utf-8-sig', 'gb18030', 'utf-16'):
            with self.subTest(encoding=encoding):
                path.write_text(' 01-泵 \n\n电压下降\n  \n01-泵\n', encoding=encoding)
                self.assertEqual(self.run_batch(path), (0, expected, ''))
                self.assertEqual(self.first_column('测试_top5.xlsx'), ['输入内容', *expected])

    def test_explicit_column_must_exist_and_be_unique(self):
        for header, expected in [(['设备名称'], '未找到'), (['故障现象', '故 障 现 象'], '多个')]:
            with self.subTest(header=header):
                batch.write_xlsx([header, ['1号泵', '无法复位']], self.path)
                code, sent, errors = self.run_batch(self.path, '--mode', '故障现象')
                self.assertEqual((code, sent), (1, []))
                self.assertIn('故障现象', errors)
                self.assertIn(expected, errors)

    def test_configured_mode_and_input_can_be_overridden(self):
        batch.write_xlsx([['设备名称', '故障现象'], ['1号泵', '压力下降']], self.path)
        txt = self.path.with_name('查询.txt')
        txt.write_text('设备名称\n泄漏\n', encoding='utf-8')
        with patch.object(batch, 'INPUT_FILE', str(self.path)), patch.object(batch, 'INPUT_MODE', '故障现象'):
            self.assertEqual(self.run_batch(), (0, ['压力下降'], ''))
            self.assertEqual(self.run_batch('--mode', 'device'), (0, ['1号泵'], ''))
            self.assertEqual(self.run_batch('--txt', txt), (0, ['设备名称', '泄漏'], ''))

    def test_inline_devices_and_symptoms_do_not_require_a_file(self):
        for flag, header, terms in [
            ('--device', '设备名称', ['1号泵', '24V 电源']),
            ('--symptom', '故障现象', ['电流过大', '无法启动']),
        ]:
            with self.subTest(flag=flag), patch.object(batch, 'INPUT_FILE', '不应去读取.xlsx'):
                output = self.path.with_name(header + '.xlsx')
                self.assertEqual(self.run_batch(flag, terms[0], flag, terms[1], '-o', output), (0, terms, ''))
                self.assertEqual(self.first_column(output.name), [header, *terms])

    def test_invalid_and_empty_inputs_do_not_query_backend(self):
        txt = self.path.with_suffix('.txt')
        txt.write_text('\n   \n', encoding='utf-8')
        batch.write_xlsx([['设备名称', '故障现象'], ['泵', '  ']], self.path)
        for args in (
            (txt,), (txt, '--mode', 'device'), (self.path, '--mode', 'txt'),
            (self.path, '--mode', 'symptom'), (self.path, '--mode', 'unknown'),
            ('--device', '  '), ('--device', '泵', '--symptom', '无法启动'),
            (self.path, '--device', '泵'), ('--txt', self.path),
        ):
            with self.subTest(args=args):
                code, sent, errors = self.run_batch(*args)
                self.assertNotEqual(code, 0)
                self.assertEqual(sent, [])
                self.assertTrue(errors)

    def test_txt_mode_supports_the_original_stdin_input(self):
        with patch.object(sys, 'stdin', io.StringIO(' 1号泵 \n\n流量不足\n')):
            self.assertEqual(self.run_batch('-', '--mode', 'txt', '-o', self.path), (0, ['1号泵', '流量不足'], ''))
        self.assertEqual(self.first_column(self.path.name), ['输入内容', '1号泵', '流量不足'])
