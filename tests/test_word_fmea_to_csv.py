import csv
import json
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile
from xml.sax.saxutils import escape

from word_fmea_to_csv import convert


def cell(text, props=''):
    return f'<w:tc><w:tcPr>{props}</w:tcPr><w:p><w:r><w:t>{escape(text)}</w:t></w:r></w:p></w:tc>'


def row(*cells):
    return '<w:tr>' + ''.join(cells) + '</w:tr>'


def table(*rows):
    return '<w:tbl>' + ''.join(rows) + '</w:tbl>'


class WordFmeaCsvTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def run_conversion(self, content, **kwargs):
        source = self.root / 'source.docx'
        with ZipFile(source, 'w') as archive:
            archive.writestr('word/document.xml',
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                '<w:body>' + content + '</w:body></w:document>')
        output = self.root / 'result.csv'
        report = convert(source, output, **kwargs)
        with output.open(encoding='utf-8-sig', newline='') as stream:
            records = list(csv.DictReader(stream))
        return records, report

    def test_vertical_merge_repeated_header_and_csv_quoting(self):
        header = row(cell('系统树节点'), cell('故障模式名称'), cell('故障原因'))
        records, report = self.run_conversion(table(
            header,
            row(cell('传感器', '<w:vMerge w:val="restart"/>'), cell('无输出'), cell('接线松动,芯片"开路"\n供电异常')),
            row(cell('', '<w:vMerge/>'), cell('输出异常'), cell('放大器损坏')),
            header,
            row(cell('电缆网'), cell('短路'), cell('绝缘损坏')),
        ))
        self.assertEqual([x['系统树节点'] for x in records], ['传感器', '传感器', '电缆网'])
        self.assertEqual(records[0]['故障原因'], '接线松动,芯片"开路"\n供电异常')
        self.assertEqual(report['tables'][0]['repeatedHeaders'], 1)
        self.assertTrue((self.root / 'result.csv').read_bytes().startswith(b'\xef\xbb\xbf'))

    def test_two_level_header_and_reordered_table(self):
        records, report = self.run_conversion(
            table(row(cell('系统树节点', '<w:vMerge w:val="restart"/>'), cell('故障模式名称', '<w:vMerge w:val="restart"/>'), cell('故障影响', '<w:gridSpan w:val="2"/>')),
                  row(cell('', '<w:vMerge/>'), cell('', '<w:vMerge/>'), cell('高一层次影响'), cell('最终影响')),
                  row(cell('阀门'), cell('打不开'), cell('压力不足'), cell('任务失败')))
            + table(row(cell('故障模式'), cell('设备名称'), cell('最终影响')),
                    row(cell('泄漏'), cell('管路'), cell('介质损失'))))
        self.assertEqual(report['tables'][0]['headerRows'], 2)
        self.assertEqual(records[0]['高一层级影响'], '压力不足')
        self.assertEqual(records[1]['系统树节点'], '管路')
        self.assertEqual(records[1]['高一层级影响'], '')

    def test_unrecognized_table_reported_and_existing_output_protected(self):
        records, report = self.run_conversion(
            table(row(cell('说明'), cell('备注')), row(cell('文字'), cell('文本')))
            + table(row(cell('系统树节点'), cell('故障模式')), row(cell('电阻'), cell('开路'))))
        self.assertEqual(len(records), 1)
        self.assertEqual(report['tables'][0]['status'], '未识别表头，未导出')
        saved = json.loads((self.root / 'result.report.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['exportedRows'], 1)
        with self.assertRaisesRegex(ValueError, '已存在'):
            convert(self.root / 'source.docx', self.root / 'result.csv')


if __name__ == '__main__':
    unittest.main()
