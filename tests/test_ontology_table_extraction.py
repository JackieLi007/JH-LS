import io
import json
import os
import tempfile
import unittest
import zipfile
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

from flask import Flask

from backend import fknow_routes, ontology_table_service as service
from backend.ontology_routes import ontology_api
from backend.kg_pipeline_service import normalize_extraction_result_to_triple_payload
from kg_tool.triple_ingest import parse_triple_payload
from kg_tool import pipeline
from kg_tool.models import Graph


class OntologyTableTest(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {'ONTOLOGY_STORAGE_DIR': str(directory / 'ontologies')}))
        self.enterContext(patch.object(service, 'RESULT_DIR', directory / 'results'))
        self.app = Flask(__name__)
        self.app.register_blueprint(ontology_api)
        fknow_routes.register_fknow_routes(self.app)
        self.client = self.app.test_client()
        self.enterContext(patch.object(fknow_routes, 'request_graph_database', return_value='graph-a'))
        self.build = self.enterContext(patch.object(fknow_routes, 'build_kg_from_extraction_result_safe',
                                                   return_value={'status': 'ok', 'graphDatabase': 'graph-a'}))
        self.definition = {'name': '设备本体', 'nodeTypes': [
            {'id': 'component', 'name': '零部组件', 'attributes': [{'name': '额定电压', 'type': '小数'}]},
            {'id': 'fault', 'name': '组件级故障模式'},
            {'id': 'system-fault', 'name': '系统级故障模式'}],
            'relationTypes': [{'id': 'has-fault', 'name': '存在故障', 'sourceType': 'component', 'targetType': 'fault'}]}
        self.ontology = self.client.post('/api/ontologies', json=self.definition).json
        self.content = '组件故障模式,零部组件,额定电压\n短路,连接器A,24.5\n短路,连接器B,12\n'.encode()

    def preview(self, content=None, **options):
        response = self.client.post('/api/parse-preview', data={
            'sourceType': 'table', 'ontologyId': self.ontology['id'],
            'file': (io.BytesIO(content or self.content), 'data.csv'), **options})
        self.assertEqual(response.status_code, 200, response.json)
        return response.json

    def mappings(self, preview):
        mappings = [{key: column.get(key, '') for key in ('columnId', 'targetKey', 'mode', 'ownerTypeId')}
                    for column in preview['headers']]
        for mapping in mappings:
            if mapping['targetKey'].startswith('attr:'):
                mapping['ownerColumnId'] = 'c1'
        return mappings

    def confirm(self, preview, content=None, mappings=None, relations=None, **extra):
        return self.client.post('/api/extract', data={
            'sourceType': 'table', 'confirmed': 'true', 'previewToken': preview['previewToken'],
            'file': (io.BytesIO(content or self.content), 'data.csv'),
            'mappings': json.dumps(mappings if mappings is not None else self.mappings(preview)),
            'relationMappings': json.dumps(relations if relations is not None else [
                {'relationId': 'has-fault', 'sourceColumnId': 'c1', 'targetColumnId': 'c0'}]), **extra})

    def test_preview_recommends_fuzzy_and_attribute_matches_without_writes(self):
        preview = self.preview()
        self.assertEqual([column['targetKey'] for column in preview['headers']], ['node:fault', 'node:component', 'attr:component:0'])
        self.assertEqual(preview['headers'][0]['candidates'][0]['reason'], '模糊匹配')
        self.assertEqual(preview['headers'][0]['candidates'][0]['score'], .99)
        self.build.assert_not_called()
        self.assertFalse(service.RESULT_DIR.exists())

    def test_unknown_and_ambiguous_headers_stay_unselected(self):
        preview = self.preview('故障模式,未知列\n短路,值\n'.encode())
        self.assertEqual([column['targetKey'] for column in preview['headers']], ['', ''])
        self.assertEqual(service._score('组件故障模式', '系统级故障模式')[0], 0)
        self.assertEqual(service._score('高一层次影响', '高一层级影响')[0], .99)

    def test_confirm_preserves_direction_attributes_and_failure_owner_scopes(self):
        response = self.confirm(self.preview())
        self.assertEqual(response.status_code, 200, response.json)
        result = response.json
        self.assertEqual(result['counts'], {'entities': 4, 'relations': 1, 'triples': 2})
        self.assertEqual(result['extractionMetrics'], {
            'status': 'ok', 'precision': 1, 'recall': 1, 'expected': 2, 'actual': 2, 'matched': 2,
            'missing': 0, 'extra': 0, 'reviewRows': 0,
        })
        failures = [item for item in result['entities'] if item['type'] == '组件级故障模式']
        self.assertEqual(len({item['id'] for item in failures}), 2)
        self.assertEqual(len({item['scope'] for item in failures}), 2)
        component = next(item for item in result['entities'] if item['name'] == '连接器A')
        self.assertEqual(component['properties']['额定电压'], 24.5)
        payload = normalize_extraction_result_to_triple_payload(result)
        self.assertEqual(payload['entities'], result['entities'])
        self.assertFalse(parse_triple_payload(payload).warnings)
        self.assertEqual(result['relations'][0]['subject_type'], '零部组件')
        self.assertEqual(result['relations'][0]['object_type'], '组件级故障模式')

    def test_accuracy_compares_direction_even_when_totals_match(self):
        def flip(*args):
            data = service.extract_table(*args)
            t = data['triples'][0]
            t['subject_id'], t['object_id'] = t['object_id'], t['subject_id']
            return data

        with patch.object(fknow_routes, 'extract_table', side_effect=flip):
            result = self.confirm(self.preview()).json
        m = result['extractionMetrics']
        self.assertEqual((m['actual'], m['expected'], m['matched']), (2, 2, 1))
        self.assertEqual((m['missing'], m['extra'], m['precision']), (1, 1, 0.5))

    def test_accuracy_deduplicates_and_skips_node_only(self):
        content = self.content + '短路,连接器A,24.5\n'.encode()
        m = self.confirm(self.preview(content), content=content).json['extractionMetrics']
        self.assertEqual((m['actual'], m['expected'], m['matched']), (2, 2, 2))
        m = self.confirm(self.preview(), relations=[]).json['extractionMetrics']
        self.assertIsNone(m['precision'])
        self.assertEqual(m['status'], 'no_relations')

    def test_accuracy_failure_never_blocks_ingestion(self):
        with patch.object(fknow_routes, 'evaluate_upload', side_effect=ValueError('unavailable')), \
             patch.object(fknow_routes.log, 'exception'):
            result = self.confirm(self.preview()).json
        self.assertEqual(result['kgBuild']['status'], 'ok')
        self.assertIsNone(result['extractionMetrics']['precision'])
        self.assertEqual(result['extractionMetrics']['status'], 'unavailable')
        self.build.assert_called_once()

    def test_confirmation_flag_is_required(self):
        self.assertEqual(self.confirm(self.preview(), confirmed='false').status_code, 400)
        self.build.assert_not_called()

    def test_changed_file_graph_or_token_is_rejected(self):
        preview = self.preview()
        self.assertEqual(self.confirm(preview, content=self.content + b'\n').status_code, 400)
        with patch.object(fknow_routes, 'request_graph_database', return_value='graph-b'):
            self.assertEqual(self.confirm(preview).status_code, 400)
        self.assertEqual(self.confirm(preview, previewToken=preview['previewToken'] + 'x').status_code, 400)
        self.build.assert_not_called()

    def test_snapshot_is_retained_when_ontology_changes(self):
        preview = self.preview()
        self.definition['nodeTypes'][1]['name'] = '新的故障名称'
        self.client.put('/api/ontologies/' + self.ontology['id'], json={**self.definition, 'expectedVersion': 1})
        result = self.confirm(preview).json
        self.assertEqual(result['ontology']['version'], 1)
        self.assertEqual(result['relations'][0]['object_type'], '组件级故障模式')

    def test_duplicate_confirmation_does_not_build_twice(self):
        preview = self.preview()
        sample = {'status': 'ok', 'rowNumbers': [2], 'expected': 1, 'matched': 1, 'recall': 1.0}
        self.build.return_value['sampleMetrics'] = sample
        first, second = self.confirm(preview), self.confirm(preview)
        rows, refs = self.build.call_args.kwargs['table_reference']
        self.assertEqual(rows, (2, 3))
        self.assertEqual(len(refs), 2)
        self.assertEqual(second.json['kgBuild']['sampleMetrics'], sample)
        self.assertEqual(first.json, second.json)
        self.build.assert_called_once()

    def test_link_choice_is_per_confirmation_and_part_of_the_receipt(self):
        preview = self.preview()
        without = self.confirm(preview, linkKnowledge='false').json
        self.assertIs(without['linkKnowledge'], False)
        self.assertIs(self.build.call_args.kwargs['link_knowledge'], False)
        self.assertEqual(self.confirm(preview, linkKnowledge='false').json, without)
        self.build.assert_called_once()
        with_links = self.confirm(preview).json
        self.assertIs(with_links['linkKnowledge'], True)
        self.assertIs(self.build.call_args.kwargs['link_knowledge'], True)
        self.assertEqual(self.confirm(preview, linkKnowledge='true').json, with_links)
        self.assertEqual(self.build.call_count, 2)
        self.assertNotEqual(with_links['tripleJsonPath'], without['tripleJsonPath'])
        for key in ('ontology', 'entities', 'relations', 'triples'):
            self.assertEqual(with_links[key], without[key])

    def test_invalid_link_choice_does_not_build(self):
        self.assertEqual(self.confirm(self.preview(), linkKnowledge='maybe').status_code, 400)
        for value in ('yes please', 1, None, {}):
            response = self.client.post('/api/kg/build', json={'extractionResult': {}, 'linkKnowledge': value})
            self.assertEqual(response.status_code, 400)
        self.build.assert_not_called()

    def test_failed_write_can_be_retried(self):
        preview = self.preview()
        self.build.return_value = {'status': 'failed', 'error': 'not connected'}
        self.assertEqual(self.confirm(preview).json['kgBuild']['status'], 'failed')
        self.build.return_value = {'status': 'ok'}
        self.assertEqual(self.confirm(preview).json['kgBuild']['status'], 'ok')
        self.assertEqual(self.build.call_count, 2)

    def test_foreign_types_reversed_relations_and_attribute_owner_are_rejected(self):
        preview = self.preview()
        mappings = self.mappings(preview)
        mappings[0]['targetKey'] = 'foreign-type'
        self.assertEqual(self.confirm(preview, mappings=mappings).status_code, 400)
        self.assertEqual(self.confirm(preview, relations=[{'relationId': 'has-fault', 'sourceColumnId': 'c0', 'targetColumnId': 'c1'}]).status_code, 400)
        mappings = self.mappings(preview)
        mappings[2]['ownerColumnId'] = 'c0'
        self.assertEqual(self.confirm(preview, mappings=mappings).status_code, 400)
        self.build.assert_not_called()

    def test_missing_values_and_bad_attributes_are_reported(self):
        content = '组件故障模式,零部组件,额定电压,未知列\n,连接器A,不是数字,文本\n'.encode()
        result = self.confirm(self.preview(content), content=content).json
        self.assertEqual(result['counts'], {'entities': 1, 'relations': 0, 'triples': 0})
        self.assertIsNone(result['extractionMetrics']['precision'])
        self.assertEqual(len(result['rowReport']['rows'][0]['omissions']), 2)

    def test_compound_cells_pair_owners_without_cartesian_product(self):
        content = '故障原因\n连接器A：短路；连接器B：开路\n'.encode()
        preview = self.preview(content)
        self.assertEqual(preview['headers'][0]['mode'], 'pair')
        result = self.confirm(preview, content=content, relations=[
            {'relationId': 'has-fault', 'sourceColumnId': 'c0:owner', 'targetColumnId': 'c0'}]).json
        self.assertEqual(result['counts']['triples'], 2)
        self.assertEqual(result['extractionMetrics']['matched'], 2)
        self.assertEqual({(row['subject'], row['object']) for row in result['tripleRows']},
                         {('连接器A', '短路'), ('连接器B', '开路')})

    def test_alternative_causes_are_reported_instead_of_becoming_facts(self):
        content = '故障原因\n连接器故障或导线故障\n'.encode()
        preview = self.preview(content)
        result = self.confirm(preview, content=content, relations=[
            {'relationId': 'has-fault', 'sourceColumnId': 'c0:owner', 'targetColumnId': 'c0'}]).json
        self.assertEqual(result['counts']['triples'], 0)
        self.assertEqual(result['extractionMetrics']['reviewRows'], 1)
        self.assertEqual(result['rowReport']['issueRows'], 1)

    def test_natural_failure_preview_uses_the_same_parser_as_extraction(self):
        content = '故障原因\n发控信号接线断开\n'.encode()
        preview = self.preview(content)
        self.assertEqual(preview['headers'][0]['pairSamples'], [{'owner': '发控信号接线', 'value': '断开'}])
        result = self.confirm(preview, content=content, relations=[
            {'relationId': 'has-fault', 'sourceColumnId': 'c0:owner', 'targetColumnId': 'c0'}]).json
        self.assertEqual(result['counts']['triples'], 1)

    def test_duplicate_csv_headers_keep_distinct_column_ids(self):
        table = service.read_table('data.csv', '零部组件,零部组件\nA,B\n'.encode())
        self.assertEqual([column['columnId'] for column in table['headers']], ['c0', 'c1'])
        self.assertEqual(table['rows'][0]['values'], {'c0': 'A', 'c1': 'B'})

    def test_constrained_pipeline_indexes_without_inventing_links(self):
        @dataclass
        class IndexArtifacts:
            node_order: list
        indexing = ModuleType('kg_tool.indexing')
        linking = ModuleType('kg_tool.ml_linking')
        with (patch.dict('sys.modules', {'kg_tool.indexing': indexing, 'kg_tool.ml_linking': linking}),
              patch.object(indexing, 'build_semantic_index', create=True, return_value=IndexArtifacts([])) as index,
              patch.object(linking, 'connect_graph_with_ml', create=True) as connect,
              patch.object(pipeline, 'upsert_triples_to_neo4j', return_value={'touched_node_ids': []}),
              patch.object(pipeline, 'load_graph_from_neo4j', return_value=Graph()),
              patch.object(pipeline, 'write_link_results_to_neo4j') as write_links):
            summary = pipeline.ingest_triples_link_and_index({'ontologyConstrained': True}, None, service.RESULT_DIR,
                        link_knowledge=False, record_version=False)
        self.assertEqual(summary['linking']['mode'], 'ontology')
        self.assertEqual(summary['linking']['status'], 'disabled')
        index.assert_called_once()
        connect.assert_not_called()
        write_links.assert_not_called()

    def test_merged_multilevel_headers_and_sparse_source_rows(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w') as workbook:
            workbook.writestr('xl/workbook.xml', '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="数据" sheetId="1" r:id="rId1"/></sheets></workbook>')
            workbook.writestr('xl/_rels/workbook.xml.rels', '<Relationships><Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>')
            workbook.writestr('xl/worksheets/sheet1.xml', '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="2"><c r="A2" t="inlineStr"><is><t>组件</t></is></c></row><row r="3"><c r="A3" t="inlineStr"><is><t>名称</t></is></c><c r="B3" t="inlineStr"><is><t>故障模式</t></is></c></row><row r="27"><c r="A27" t="inlineStr"><is><t>连接器</t></is></c><c r="B27" t="inlineStr"><is><t>短路</t></is></c></row></sheetData><mergeCells><mergeCell ref="A2:B2"/></mergeCells></worksheet>')
        table = service.read_table('data.xlsx', stream.getvalue(), header_row=2, header_depth=2)
        self.assertEqual([column['header'] for column in table['headers']], ['组件 / 名称', '组件 / 故障模式'])
        self.assertEqual(table['rows'][0]['rowNumber'], 27)
        self.assertEqual(table['sheets'], ['数据'])


if __name__ == '__main__':
    unittest.main()
