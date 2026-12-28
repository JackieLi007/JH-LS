"""FMEA/FTA route, response contract and indexed retrieval regression tests."""
from __future__ import annotations
from contextlib import contextmanager
import io
import json
import unittest
from unittest.mock import Mock, patch
import backend.app as service

@contextmanager
def application():
    query = Mock(return_value=[stored_record()])
    with patch.object(service, 'query_fmea_records_from_neo4j', query):
        app = service.create_app()
        app.logger = Mock()
        yield app.test_client(), query

@contextmanager
def graph_application(nodes, edges, matched_id='owner'):
    driver = Mock()
    driver.session.return_value.__enter__ = Mock(return_value=Mock())
    driver.session.return_value.__exit__ = Mock(return_value=False)
    matcher = Mock(return_value=([{'id': matched_id}], {}))
    with patch.object(service, 'get_driver', return_value=driver), \
         patch.object(service, 'query_fault_chain_from_neo4j', matcher), \
         patch.object(service, 'fetch_fmea_context', return_value=(nodes, edges)):
        app = service.create_app()
        app.logger = Mock()
        yield app.test_client()


FIELDS = {'id', 'productName', 'function', 'faultMode', 'faultReason', 'countermeasures', 'taskPhase', 'singlePoint', 'severityCategory', 'occurrenceRating'}


ENVELOPE_FIELDS = {'success', 'code', 'message', 'result', 'token', 'notifyIcon'}


def stored_record():
    return {'id': 'knowledge-id', 'faultMode': '供电开路', 'countermeasures': '检查线路', '_properties': {}}


def node(node_id, name, label, **props):
    return {'id': node_id, 'labels': [label], 'props': {'name': name, **props}}


def edge(source, relation, target):
    return {'source': source, 'relation': relation, 'target': target}


class FmeaSection52ContractTests(unittest.TestCase):

    def assert_contract(self, response):
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual(set(body), ENVELOPE_FIELDS)
        self.assertIs(body['success'], True)
        self.assertIs(type(body['code']), int)
        self.assertEqual(body['code'], 200)
        self.assertEqual(body['message'], '操作成功')
        self.assertIsNone(body['token'])
        self.assertIsNone(body['notifyIcon'])
        self.assertIsInstance(body['result'], list)
        for record in body['result']:
            self.assertEqual(set(record), FIELDS)
            self.assertIsInstance(record['id'], str)
            for field in FIELDS - {'id'}:
                self.assertTrue(record[field] is None or isinstance(record[field], str), (field, record[field]))
            self.assertIn(record['singlePoint'], ('A', 'B', None))
        return body['result']

    def test_response_log_describes_serialized_http_body(self):
        with self.subTest(application='app.py'), application() as (client, query):
            for count in (0, 2):
                query.return_value = [stored_record()] * count
                output = io.StringIO()
                with patch('sys.stdout', output):
                    response = client.post('/api/fmea/inference-results', json=[] if count == 0 else {'text': '伺服机构'})
                records = self.assert_contract(response)
                self.assertEqual(len(records), count)
                self.assertIn(f'[FmeaInferenceResponse] status=200 resultCount={count} bytes={len(response.data)}', output.getvalue())

    def test_document_example_with_null_fields_matches_exactly(self):
        example_id = '24974ada9004487b8cb1b20e1a2ef8a8'
        with self.subTest(application='app.py'), application() as (client, query):
            response = client.post('/api/fmea/inference-results', json={'id': example_id})
            records = self.assert_contract(response)
            self.assertEqual(records, [{**dict.fromkeys(FIELDS), 'id': example_id}])
            query.assert_not_called()

    def test_product_context_and_text_priority_are_identical_for_get_and_post(self):
        item = {'id': 'plm-id', 'text': '优先文本', 'faultMode': '故障候选', 'name': '名称候选', 'productName': '产品', 'function': '功能'}
        with self.subTest(application='app.py'), application() as (client, query):
            for method, kwargs in [('GET', {'query_string': item}), ('POST', {'json': item})]:
                query.reset_mock()
                response = client.open('/api/fmea/inference-results', method=method, **kwargs)
                records = self.assert_contract(response)
                self.assertEqual(records[0]['id'], 'plm-id')
                self.assertEqual(query.call_count, 1)
                self.assertEqual(query.call_args.args, ('产品 功能 优先文本',))
                self.assertEqual(records[0]['productName'], '产品')
                self.assertEqual(records[0]['function'], '功能')

    def test_product_and_fault_mode_participate_in_single_and_batch_queries(self):
        import json
        item = {'id': '1', 'productName': '电磁阀', 'faultMode': '泄漏', 'function': None}
        cases = [('GET', {'query_string': {key: value for key, value in item.items() if value is not None}}), ('POST', {'json': item}), ('GET', {'query_string': {'items': json.dumps([item])}}), ('POST', {'json': [item]}), ('POST', {'json': {'items': [item]}})]
        with application() as (client, query):
            for method, kwargs in cases:
                with self.subTest(application='app.py', method=method, kwargs=kwargs):
                    query.reset_mock()
                    records = self.assert_contract(client.open('/api/fmea/inference-results', method=method, **kwargs))
                    self.assertEqual(query.call_args.args, ('电磁阀 泄漏',))
                    self.assertEqual(records[0]['productName'], '电磁阀')

    def test_product_only_get_and_post_do_not_create_a_fake_fault_mode(self):
        with application() as (client, query):
            query.return_value = []
            for method in ('GET', 'POST'):
                with self.subTest(application='app.py', method=method):
                    query.reset_mock()
                    item = {'productName': '伺服机构'}
                    kwargs = {'query_string': item} if method == 'GET' else {'json': item}
                    record = self.assert_contract(client.open('/api/fmea/inference-results', method=method, **kwargs))[0]
                    self.assertEqual(query.call_args.args, ('伺服机构',))
                    self.assertEqual(record['productName'], '伺服机构')
                    self.assertIsNone(record['faultMode'])

    def test_blank_values_fall_through_to_fault_mode_then_name(self):
        cases = [({'text': '', 'faultMode': '故障候选', 'name': '名称候选'}, '故障候选'), ({'text': ' \t ', 'faultMode': '故障候选', 'name': '名称候选'}, '故障候选'), ({'text': None, 'faultMode': None, 'name': '名称候选'}, '名称候选'), ({'text': '', 'faultMode': ' \t ', 'name': '名称候选'}, '名称候选')]
        with application() as (client, query):
            for item, expected in cases:
                for method in ('GET', 'POST'):
                    with self.subTest(application='app.py', item=item, method=method):
                        query.reset_mock()
                        kwargs = {'query_string': {key: value for key, value in item.items() if value is not None}} if method == 'GET' else {'json': item}
                        self.assert_contract(client.open('/api/fmea/inference-results', method=method, **kwargs))
                        self.assertEqual(query.call_count, 1)
                        self.assertEqual(query.call_args.args, (expected,))

    def test_document_repeated_get_parameters_keep_id_order(self):
        params = [('id', '1'), ('id', '2'), ('faultMode', '故障A'), ('faultMode', '故障B')]
        with self.subTest(application='app.py'), application() as (client, query):
            records = self.assert_contract(client.get('/api/fmea/inference-results', query_string=params))
            self.assertEqual([record['id'] for record in records], ['1', '2'])
            self.assertEqual([call.args[0] for call in query.call_args_list], ['故障A', '故障B'])

    def test_document_post_array_and_items_formats_keep_ids(self):
        items = [{'id': '1', 'faultMode': '故障A'}, {'id': '2', 'text': '故障B'}]
        with application() as (client, query):
            for payload in (items, {'items': items}):
                with self.subTest(application='app.py', payload=payload):
                    query.reset_mock()
                    records = self.assert_contract(client.post('/api/fmea/inference-results', json=payload))
                    self.assertEqual([record['id'] for record in records], ['1', '2'])
                    self.assertEqual([call.args[0] for call in query.call_args_list], ['故障A', '故障B'])

    def test_batch_get_and_post_share_text_fault_mode_name_priority(self):
        items = [{'id': '1', 'text': '文本A', 'faultMode': '旧故障A'}, {'id': '2', 'text': ' ', 'faultMode': '故障B', 'name': '旧名称B'}, {'id': '3', 'text': ' ', 'faultMode': ' ', 'name': '名称C'}]
        params = [(key, item.get(key, '')) for item in items for key in ('id', 'text', 'faultMode', 'name')]
        with application() as (client, query):
            for method, kwargs in [('GET', {'query_string': params}), ('POST', {'json': items}), ('POST', {'json': {'items': items}})]:
                with self.subTest(application='app.py', method=method, kwargs=kwargs):
                    query.reset_mock()
                    records = self.assert_contract(client.open('/api/fmea/inference-results', method=method, **kwargs))
                    self.assertEqual([record['id'] for record in records], ['1', '2', '3'])
                    self.assertEqual([call.args[0] for call in query.call_args_list], ['文本A', '故障B', '名称C'])

    def test_values_are_strings_or_null_and_internal_fields_are_not_exposed(self):
        item = {'id': 42, 'text': '查询', 'productName': ['产品A', '产品B'], 'function': ['功能A', '功能B'], 'countermeasures': ['措施A', '措施B'], 'taskPhase': 13, 'severityCategory': ['II', 'III'], 'occurrenceRating': 0.25, 'partOid': 'private-part', 'projectId': 'private-project', 'parentFmeaFtaVOList': [{'id': 'P'}]}
        with self.subTest(application='app.py'), application() as (client, query):
            record = self.assert_contract(client.post('/api/fmea/inference-results', json=item))[0]
            self.assertEqual(record['id'], '42')
            self.assertEqual(record['productName'], '产品A；产品B')
            self.assertEqual(record['countermeasures'], '措施A；措施B')
            self.assertEqual(record['taskPhase'], '13')
            self.assertEqual(record['occurrenceRating'], '0.25')

    def test_numeric_zero_and_blank_fields_match_across_request_formats(self):
        item = {'id': 0, 'text': '供电开路', 'occurrenceRating': 0, 'countermeasures': '  '}
        url = '/api/fmea/inference-results'
        with application() as (client, query):
            query.return_value[0]['_properties'] = {'occurrenceRating': '高'}
            for method, kwargs in (
                ('GET', {'query_string': item}),
                ('GET', {'query_string': {'items': json.dumps([item])}}),
                ('POST', {'json': item}),
                ('POST', {'json': [item]}),
            ):
                with self.subTest(method=method, kwargs=kwargs):
                    row, = self.assert_contract(client.open(url, method=method, **kwargs))
                    self.assertEqual(row['id'], '0')
                    self.assertEqual(row['occurrenceRating'], '0')
                    self.assertEqual(row['countermeasures'], '检查线路')

    def test_no_match_retains_description_and_nulls_in_get_post_and_batch(self):
        url = '/api/fmea/inference-results'
        with application() as (client, query):
            query.return_value = []
            for field in ('name', 'text'):
                item = {field: '断线', 'faultMode': ' ', 'taskPhase': '  '}
                expected = [{**dict.fromkeys(FIELDS), 'id': '', 'faultMode': '断线'}]
                with self.subTest(field=field):
                    self.assertEqual(self.assert_contract(client.get(url, query_string=item)), expected)
                    self.assertEqual(self.assert_contract(client.post(url, json=item)), expected)
                    self.assertEqual(self.assert_contract(client.post(url, json={'items': [item]})), expected)

    def test_single_point_always_uses_document_codes_in_success_and_fallback(self):
        cases = [('是', 'A'), ('否', 'B'), ('A', 'A'), ('B', 'B'), ('a', 'A'), (None, None), ('', None), ('未知', None), (['是', '是'], 'A'), (['是', '否'], None)]
        with application() as (client, query):
            for query_result in ([stored_record()], []):
                query.return_value = query_result
                for value, expected in cases:
                    with self.subTest(application='app.py', value=value, matched=bool(query_result)):
                        records = self.assert_contract(client.post('/api/fmea/inference-results', json={'id': '1', 'text': '查询', 'singlePoint': value}))
                        self.assertEqual(records[0]['singlePoint'], expected)

    def test_all_linked_faults_use_section52_records_and_echo_caller_id(self):
        with self.subTest(application='app.py'), application() as (client, query):
            query.return_value = [{**stored_record(), 'id': str(index), 'faultMode': f'故障{index}'} for index in range(8)]
            records = self.assert_contract(client.post('/api/fmea/inference-results', json={'id': 'plm-id', 'text': '查询'}))
            self.assertEqual(len(records), 8)
            self.assertEqual([record['id'] for record in records], ['plm-id'] * 8)

    def test_empty_batch_and_query_failure_keep_the_same_response_shape(self):
        with self.subTest(application='app.py'), application() as (client, query):
            self.assertEqual(self.assert_contract(client.post('/api/fmea/inference-results', json=[])), [])
            query.side_effect = RuntimeError('database unavailable')
            records = self.assert_contract(client.post('/api/fmea/inference-results', json={'id': 'plm-id', 'faultMode': '故障A'}))
            self.assertEqual(records[0]['id'], 'plm-id')

    def test_all_ten_fields_are_queried_from_real_graph_relations(self):
        nodes = [node('owner', '伺服机构', '单机'), node('fault', '供电开路', 'UnitFailureMode', id='knowledge-id'), node('function', '驱动舵面', 'Function'), node('cause', '导线断裂', 'ComponentFailureMode'), node('effect', '控制失效', 'SystemFailureMode'), node('measure', '检查线路', 'DesignMeasure'), node('phase', '飞行阶段', 'OccurrenceStage'), node('single', '否', 'SinglePoint'), node('severity', 'II', 'SeverityLevel'), node('probability', 'D类', 'ProbabilityLevel')]
        edges = [edge('owner', '存在故障', 'fault'), edge('owner', '具有功能', 'function'), edge('cause', '导致', 'fault'), edge('fault', 'LEADS_TO', 'effect'), edge('fault', 'SOLUTION', 'measure'), edge('fault', 'OCCURRENCE_STAGE', 'phase'), edge('fault', 'YES_OR_NO', 'single'), edge('fault', 'LEVEL_CLASSIFICATION', 'severity'), edge('fault', 'PROBABILITY', 'probability')]
        expected = {'id': 'knowledge-id', 'productName': '伺服机构', 'function': '驱动舵面', 'faultMode': '供电开路', 'faultReason': '导线断裂', 'countermeasures': '检查线路', 'taskPhase': '飞行阶段', 'singlePoint': 'B', 'severityCategory': 'II', 'occurrenceRating': 'D类'}
        with self.subTest(application='app.py'), graph_application(nodes, edges) as client:
            records = self.assert_contract(client.get('/api/fmea/inference-results', query_string={'text': '伺服机构'}))
            self.assertEqual(records, [expected])
            records = self.assert_contract(client.post('/api/fmea/inference-results', json={'id': 'plm-id', 'text': '伺服机构'}))
            self.assertEqual(records, [{**expected, 'id': 'plm-id'}])

    def test_every_business_field_can_come_from_generic_attribute_value_nodes(self):
        values = {'productName': '伺服机构', 'function': '驱动舵面', 'faultReason': '导线断裂', 'countermeasures': '检查线路', 'taskPhase': '飞行阶段', 'singlePoint': '是', 'severityCategory': 'II', 'occurrenceRating': 'D类'}
        nodes = [node('fault', '供电开路', 'UnitFailureMode', id='knowledge-id')]
        edges = []
        for field, value in values.items():
            nodes.extend([node('attr-' + field, field, '属性'), node('value-' + field, value, '属性值')])
            edges.extend([edge('fault', 'HAS', 'attr-' + field), edge('attr-' + field, '有', 'value-' + field)])
        expected = {**values, 'id': 'knowledge-id', 'faultMode': '供电开路', 'singlePoint': 'A'}
        with self.subTest(application='app.py'), graph_application(nodes, edges, 'fault') as client:
            records = self.assert_contract(client.get('/api/fmea/inference-results', query_string={'faultMode': '供电开路'}))
            self.assertEqual(records, [expected])

    def test_chinese_property_and_relation_aliases_fill_fields(self):
        nodes = [node('owner', '伺服机构', '单机', **{'产品名称': '伺服机构产品'}), node('fault', '供电开路', 'UnitFailureMode'), node('reason', '接点松脱', 'ComponentFailureMode'), node('measure', '重新紧固', '设计措施'), node('severity', 'II', '属性值')]
        edges = [edge('owner', '故障模式', 'fault'), edge('fault', '故障原因', 'reason'), edge('fault', '应对措施', 'measure'), edge('fault', '严酷度类别', 'severity')]
        with self.subTest(application='app.py'), graph_application(nodes, edges) as client:
            record = self.assert_contract(client.get('/api/fmea/inference-results', query_string={'text': '伺服机构'}))[0]
            self.assertEqual(record['productName'], '伺服机构产品')
            self.assertEqual(record['faultReason'], '接点松脱')
            self.assertEqual(record['countermeasures'], '重新紧固')
            self.assertEqual(record['severityCategory'], 'II')

    def test_missing_values_stay_null_and_cause_property_has_priority(self):
        nodes = [node('fault', '供电开路', 'UnitFailureMode', faultReason='绝缘损伤'), node('cause', '导线断裂', 'ComponentFailureMode'), node('effect', '控制失效', 'SystemFailureMode'), node('empty', '发生概率', '属性')]
        edges = [edge('cause', '导致', 'fault'), edge('fault', '导致', 'effect'), edge('fault', '有', 'empty')]
        with self.subTest(application='app.py'), graph_application(nodes, edges, 'fault') as client:
            record = self.assert_contract(client.get('/api/fmea/inference-results', query_string={'text': '供电开路'}))[0]
            self.assertEqual(record['faultReason'], '绝缘损伤')
            self.assertIsNone(record['occurrenceRating'])
            self.assertIsNone(record['function'])

    def test_only_unit_and_system_entities_and_faults_enter_matching(self):
        allowed = ('单机', 'Machine', '系统', 'System', '单机级故障模式', 'UnitFailureMode', '系统级故障模式', 'SystemFailureMode')
        excluded = ('总体', '组件', 'Component', '组件级故障模式', 'ComponentFailureMode', '总体级故障模式', 'OverallFailureMode', 'Function', '属性', '属性值', 'DesignMeasure', '单机级故障现象', '系统级故障现象', '故障模式', 'Unknown')
        nodes = [node(f'allowed-{index}', f'电磁阀实例{index}', label) for index, label in enumerate(allowed)]
        nodes += [node(f'excluded-{index}', '电磁阀泄漏', label, faultMode='泄漏') for index, label in enumerate(excluded)]
        nodes[0]['labels'].insert(0, 'BusinessNode')
        with self.subTest(service=service.__name__):
            session = Mock()
            session.run.return_value.data.return_value = [{**item, 'label': item['labels'][0], 'score': 1.0} for item in nodes]
            candidates = service.recall_fault_candidates(session, '电磁阀泄漏', ['电磁阀'], index_name=service.FMEA_SEARCH_INDEX_NAME, allowed_labels=service.FMEA_ENTITY_LABELS | service.FMEA_FAULT_LABELS)
            self.assertEqual({item['id'] for item in candidates}, {f'allowed-{index}' for index in range(len(allowed))})
            self.assertEqual(service.build_fmea_records('excluded-0', nodes, [], service.normalize_relation_type), [])

    def test_related_faults_stay_in_scope_while_other_levels_can_supply_causes(self):
        nodes = [node('owner', '电磁阀', 'Machine'), node('unit', '泄漏', '单机级故障模式'), node('system', '压力下降', 'SystemFailureMode'), node('component', '密封破损', 'ComponentFailureMode'), node('overall', '任务失败', '总体级故障模式'), node('untyped', '未分级故障', 'Unknown', faultMode='未分级故障')]
        edges = [edge('owner', '存在故障', target) for target in ('unit', 'component', 'overall', 'untyped')]
        edges += [edge('system', 'HAS_FAILURE_MODE', 'owner'), edge('component', '导致', 'unit')]
        for matched_id in ('owner', 'unit'):
            with self.subTest(application='app.py', matched_id=matched_id), graph_application(nodes, edges, matched_id) as client:
                records = self.assert_contract(client.get('/api/fmea/inference-results', query_string={'text': '电磁阀'}))
                self.assertEqual({record['id'] for record in records}, {'unit', 'system'})
                unit = next((record for record in records if record['id'] == 'unit'))
                self.assertEqual(unit['faultReason'], '密封破损')

    def test_same_fault_names_are_matched_with_their_product_context(self):
        nodes = [node('valve', '电磁阀', '单机'), node('pump', '液压泵', '单机'), node('valve-fault', '泄漏', 'UnitFailureMode'), node('pump-fault', '泄漏', 'UnitFailureMode')]
        edges = [edge('valve', '存在故障', 'valve-fault'), edge('pump', '存在故障', 'pump-fault')]
        for product, fault_id in (('电磁阀', 'valve-fault'), ('液压泵', 'pump-fault')):
            with self.subTest(service=service.__name__, product=product):
                session = Mock()
                session.run.return_value.data.return_value = [{**item, 'label': item['labels'][0], 'score': 1.0} for item in nodes]
                candidates = service.recall_fault_candidates(session, f'{product} 泄漏', [product, '泄漏'], index_name=service.FMEA_SEARCH_INDEX_NAME, allowed_labels=service.FMEA_ENTITY_LABELS | service.FMEA_FAULT_LABELS)
                candidates = service.prioritize_explicit_entity_candidates(f'{product} 泄漏', candidates)
                records = service.build_fmea_records(candidates[0]['id'], nodes, edges, service.normalize_relation_type)
                self.assertEqual([record['id'] for record in records], [fault_id])


class NeighborhoodSession:
    """A graph fixture that only serves the requested one-hop neighborhoods."""

    def __init__(self, service, nodes, edges):
        self.module = service
        self.nodes = {item['id']: item for item in nodes}
        self.edges = edges
        self.calls = []

    def run(self, query, **params):
        if query != self.module.FMEA_NEIGHBORS_QUERY or not params.get('nodeIds'):
            raise AssertionError('Only parameterized node neighborhoods may be loaded')
        self.calls.append(params)
        rows = []
        for node_id in params['nodeIds']:
            if node_id not in self.nodes:
                continue
            matches = []
            for relation in self.edges:
                if node_id not in (relation['source'], relation['target']):
                    continue
                if params['relationTypes'] is not None and relation['relation'] not in params['relationTypes']:
                    continue
                other_id = relation['target'] if relation['source'] == node_id else relation['source']
                neighbor = self.nodes[other_id]
                if params['valueOnly'] and (not set(neighbor['labels']).intersection(params['valueLabels'])):
                    continue
                matches.append({'node': self.nodes[node_id], 'neighbor': neighbor, 'edge': relation})
            rows.extend(matches or [{'node': self.nodes[node_id], 'neighbor': None, 'edge': None}])
        return Mock(data=lambda: rows)


class FmeaIndexTests(unittest.TestCase):

    def test_fmea_routes_through_old_matcher_with_scoped_index(self):
        with self.subTest(module=service.__name__):
            driver = Mock()
            session = Mock()
            # The regular search performs a direct name lookup before full text.
            session.run.return_value = []
            driver.session.return_value.__enter__ = Mock(return_value=session)
            driver.session.return_value.__exit__ = Mock(return_value=False)
            with patch.multiple(service, get_driver=Mock(return_value=driver)), patch.object(service, 'ensure_fmea_search_index') as scoped_index, patch.object(service, 'ensure_fault_search_index') as old_index, patch.object(service, 'recall_fault_candidates', return_value=[]) as recall:
                self.assertEqual(service.query_fault_chain_from_neo4j('电磁阀 泄漏', fmea_only=True), ([], {'nodes': [], 'edges': []}))
                session.run.assert_not_called()
                scoped_index.assert_called_once_with()
                old_index.assert_not_called()
                self.assertEqual(recall.call_args.kwargs, {'index_name': service.FMEA_SEARCH_INDEX_NAME, 'allowed_labels': service.FMEA_ENTITY_LABELS | service.FMEA_FAULT_LABELS})
                recall.reset_mock()
                service.query_fault_chain_from_neo4j('电磁阀 泄漏')
                self.assertEqual(session.run.call_args.kwargs['name'], '电磁阀 泄漏')
                old_index.assert_called_once_with()
                self.assertEqual(recall.call_args.kwargs, {})

    def test_scoped_index_initializes_once_without_backfilling_graph(self):
        with self.subTest(module=service.__name__):
            session = Mock()
            driver = Mock()
            driver.session.return_value.__enter__ = Mock(return_value=session)
            driver.session.return_value.__exit__ = Mock(return_value=False)
            with patch.object(service, 'get_driver', return_value=driver), patch.object(service, 'FMEA_SEARCH_INDEX_READY', set()):
                service.ensure_fmea_search_index()
                service.ensure_fmea_search_index()
                queries = [call.args[0] for call in session.run.call_args_list]
                self.assertEqual(len(queries), 2)
                self.assertTrue(queries[0].startswith('CREATE FULLTEXT INDEX'))
                for label in service.FMEA_ENTITY_LABELS | service.FMEA_FAULT_LABELS:
                    self.assertIn(f'`{label}`', queries[0])
                self.assertNotIn('Component', queries[0])
                self.assertNotIn('SET ', queries[0])
                self.assertIn(service.get_database(), service.FMEA_SEARCH_INDEX_READY)

    def test_fmea_index_is_initialized_separately_per_graph(self):
        driver = Mock()
        driver.session.return_value.__enter__ = Mock(return_value=Mock())
        driver.session.return_value.__exit__ = Mock(return_value=False)
        with (patch.object(service, 'get_driver', return_value=driver),
              patch.object(service, 'get_database', side_effect=['kg-a', 'kg-b', 'kg-a']),
              patch.object(service, 'FMEA_SEARCH_INDEX_READY', set())):
            for _ in range(3):
                service.ensure_fmea_search_index()
            self.assertEqual([call.kwargs['database'] for call in driver.session.call_args_list], ['kg-a', 'kg-b'])
            self.assertEqual(service.FMEA_SEARCH_INDEX_READY, {'kg-a', 'kg-b'})

    def test_full_fault_name_beats_partial_product_before_expansion_limit(self):
        text = '发动机无法摇摆'
        candidates = [
            {**node('hose', '发动机摇摆软管', '单机'), 'label': '单机', 'score': 2.0},
            {**node('event', text, '系统级故障模式'), 'label': '系统级故障模式', 'score': 1.0},
        ]
        session, driver = Mock(), Mock()
        session.run.return_value.data.return_value = candidates
        driver.session.return_value.__enter__ = Mock(return_value=session)
        driver.session.return_value.__exit__ = Mock(return_value=False)

        def subgraph(_session, entries):
            return {'nodes': list(entries), 'edges': []}, 0

        for limit in (1, 8):
            with self.subTest(limit=limit), patch.dict(service.fault_query_config()['limits'], expansionEntryLimit=limit), \
                    patch.object(service, 'get_driver', return_value=driver), \
                    patch.object(service, 'ensure_fmea_search_index'), \
                    patch.object(service, 'fetch_local_fault_subgraph', side_effect=subgraph):
                ranked, _ = service.query_fault_chain_from_neo4j(text, fmea_only=True)
                self.assertEqual(ranked[0]['id'], 'event')

    def test_old_chain_ranking_runs_without_loading_a_model(self):
        owner = service.build_node_view({'id': 'owner', 'label': 'Machine', 'props': {'name': '电磁阀'}})
        fault = service.build_node_view({'id': 'fault', 'label': 'UnitFailureMode', 'props': {'name': '泄漏'}})
        graph = {'nodes': [owner, fault], 'edges': [service.build_edge_view(edge('owner', '存在故障', 'fault'))]}
        candidates = [{**owner, 'entityEntryPriority': 1.0, 'subjectMatchScore': 1.0, 'hybridRecallScore': 0.9}, {**fault, 'entityEntryPriority': 0.0, 'subjectMatchScore': 0.0, 'hybridRecallScore': 0.8}]
        driver = Mock()
        driver.session.return_value.__enter__ = Mock(return_value=Mock())
        driver.session.return_value.__exit__ = Mock(return_value=False)
        with patch.multiple(service, get_driver=Mock(return_value=driver), ensure_fmea_search_index=Mock(), recall_fault_candidates=Mock(return_value=candidates), fetch_local_fault_subgraph=Mock(return_value=(graph, 1)), merge_all_direct_relations=Mock(return_value=graph), merge_causal_chains_for_focus=Mock(return_value=graph)), patch.object(service, 'get_project_bert_encoder', side_effect=AssertionError('Model loaded')) as encoder, patch.object(service, 'call_query_rewrite_llm', side_effect=AssertionError('LLM called')) as llm:
            ranked, _ = service.query_fault_chain_from_neo4j('电磁阀 泄漏', fmea_only=True)
            self.assertEqual(ranked[0]['id'], 'owner')
            self.assertIn('faultChainScore', ranked[0])
            self.assertIn('faultChainSubgraph', ranked[0])
            encoder.assert_not_called()
            llm.assert_not_called()

    def test_failed_index_initialization_is_retryable(self):
        session = Mock()
        session.run.side_effect = RuntimeError('index unavailable')
        driver = Mock()
        driver.session.return_value.__enter__ = Mock(return_value=session)
        driver.session.return_value.__exit__ = Mock(return_value=False)
        with patch.object(service, 'get_driver', return_value=driver), patch.object(service, 'FMEA_SEARCH_INDEX_READY', set()):
            with self.assertRaisesRegex(RuntimeError, 'index unavailable'):
                service.ensure_fmea_search_index()
            self.assertFalse(service.FMEA_SEARCH_INDEX_READY)

    def test_local_loading_keeps_fields_scope_and_causal_direction(self):
        nodes = [node('owner', '伺服机构', 'Machine'), node('fault', '供电开路', 'UnitFailureMode'), node('sibling', '动作卡滞', '单机级故障模式'), node('cause', '导线断裂', 'ComponentFailureMode'), node('effect', '控制失效', 'SystemFailureMode'), node('function', '驱动舵面', 'Function'), node('attribute', '发生概率', '属性'), node('value', 'D类', '属性值'), node('measure', '检查线路', 'DesignMeasure'), node('component', '接点松脱', 'ComponentFailureMode'), node('outside', '其他系统', 'System')]
        edges = [edge('owner', '存在故障', target) for target in ('fault', 'sibling', 'component')]
        edges += [edge('cause', '导致', 'fault'), edge('fault', 'LEADS_TO', 'effect'), edge('owner', 'HAS_FUNCTION', 'function'), edge('fault', 'HAS', 'attribute'), edge('attribute', '有', 'value'), edge('fault', 'SOLUTION', 'measure')]
        for matched_id in ('owner', 'fault'):
            with self.subTest(module=service.__name__, matched_id=matched_id):
                session = NeighborhoodSession(service, nodes, edges)
                context_nodes, context_edges = service.fetch_fmea_context(session, matched_id)
                self.assertNotIn('outside', {item['id'] for item in context_nodes})
                self.assertLessEqual(len(session.calls), 4)
                self.assertEqual(session.calls[0]['nodeIds'], [matched_id])
                records = service.build_fmea_records(matched_id, context_nodes, context_edges, service.normalize_relation_type)
                self.assertEqual({record['id'] for record in records}, {'fault', 'sibling'})
                fields = next((record for record in records if record['id'] == 'fault'))['_properties']
                self.assertEqual(fields['productName'], '伺服机构')
                self.assertEqual(fields['function'], '驱动舵面')
                self.assertEqual(fields['faultReason'], '导线断裂')
                self.assertEqual(fields['occurrenceRating'], 'D类')
                self.assertEqual(fields['countermeasures'], '检查线路')

    def test_have_links_resolve_owner_and_siblings_without_absorbing_attributes(self):
        nodes = [
            node('owner', '箭上动力测控组合', '单机'),
            node('fault', '输入电压偏差', '单机级故障模式'),
            node('sibling', '供电开路', '单机级故障模式'),
            node('phase', '通电', '发生阶段'),
        ]
        edges = [
            edge('owner', '具有', 'fault'), edge('owner', '存在故障', 'sibling'),
            edge('fault', '具有', 'phase'),
        ]
        for focus in ('owner', 'fault'):
            with self.subTest(focus=focus):
                session = NeighborhoodSession(service, nodes, edges)
                local = service.fetch_fmea_context(session, focus)
                records = service.build_fmea_records(focus, *local, service.normalize_relation_type)
                self.assertEqual({record['id'] for record in records}, {'fault', 'sibling'})
                props = next(record['_properties'] for record in records if record['id'] == 'fault')
                self.assertEqual(props['productName'], '箭上动力测控组合')
                self.assertEqual(props['taskPhase'], '通电')

    def test_isolated_fault_and_missing_node_need_no_global_fallback(self):
        session = NeighborhoodSession(service, [node('fault', '开路', 'UnitFailureMode', faultReason='断线')], [])
        nodes, edges = service.fetch_fmea_context(session, 'fault')
        self.assertEqual(service.build_fmea_records('fault', nodes, edges, service.normalize_relation_type)[0]['_properties']['faultReason'], '断线')
        self.assertEqual(service.fetch_fmea_context(session, 'missing'), ([], []))

    def test_shared_fault_loads_other_owner_fields_without_expanding_causal_entities(self):
        nodes = [node('owner', '电磁阀', 'Machine'), node('other-owner', '供气系统', 'System'), node('fault', '泄漏', 'UnitFailureMode'), node('sibling', '卡滞', 'UnitFailureMode'), node('function', '控制供气', 'Function'), node('effect', '上级系统', 'System')]
        edges = [edge('owner', '存在故障', 'fault'), edge('owner', '存在故障', 'sibling'), edge('other-owner', '存在故障', 'sibling'), edge('other-owner', 'HAS_FUNCTION', 'function'), edge('fault', '导致', 'effect')]
        with self.subTest(module=service.__name__):
            session = NeighborhoodSession(service, nodes, edges)
            local_nodes, local_edges = service.fetch_fmea_context(session, 'fault')
            records = service.build_fmea_records('fault', local_nodes, local_edges, service.normalize_relation_type)
            self.assertEqual({record['id'] for record in records}, {'fault', 'sibling'})
            sibling = next((record for record in records if record['id'] == 'sibling'))
            self.assertEqual(sibling['_properties']['function'], '控制供气')
            for params in session.calls:
                if params['relationTypes'] is None:
                    self.assertNotIn('effect', params['nodeIds'])

    def test_empty_index_match_does_not_load_fields_or_models(self):
        driver_factory = Mock(side_effect=AssertionError('No field read without a match'))
        with patch.object(service, 'get_driver', driver_factory), \
             patch.object(service, 'query_fault_chain_from_neo4j', return_value=([], {})) as matcher:
            self.assertEqual(service.query_fmea_records_from_neo4j('unknown'), [])
            matcher.assert_called_once_with('unknown', fmea_only=True)
            driver_factory.assert_not_called()


class UnifiedInferenceRoutesTests(unittest.TestCase):
    def test_main_app_registers_only_two_inference_routes(self):
        rules = [rule for rule in service.app.url_map.iter_rules()
                 if rule.rule.startswith(('/api/fmea/', '/api/fta/'))]
        self.assertEqual(sorted(rule.rule for rule in rules), [
            '/api/fmea/inference-results', '/api/fta/inference-results',
        ])
        for rule in rules:
            self.assertTrue({'GET', 'POST'} <= rule.methods)
            self.assertEqual(service.app.view_functions[rule.endpoint].__module__, 'backend.app')

    def test_fta_keeps_tree_fields_and_parent_links(self):
        graph = {
            'nodes': [
                service.build_node_view({'id': node_id, 'label': label, 'props': {'name': name}})
                for node_id, name, label in (
                    ('fault', '供电开路', 'UnitFailureMode'),
                    ('effect', '系统失效', 'SystemFailureMode'),
                )
            ],
            'edges': [service.build_edge_view(edge('fault', 'LEADS_TO', 'effect'))],
        }
        reasoning = {
            'nodeId': 'fault',
            'subgraph': graph,
        }
        with patch.object(service, 'run_local_reasoning', return_value=reasoning):
            response = service.app.test_client().post(
                '/api/fta/inference-results', json={'id': 'input-id', 'faultMode': '供电开路'},
            )
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual(set(body), ENVELOPE_FIELDS)
        root, = body['result']
        child, = root['children']
        expected_fields = {
            'Rect', 'Results', 'children', 'count', 'faultMode', 'fmeaId',
            'fmeaParentId', 'id', 'lamda', 'name', 'parentId',
            'rmaSTSLibraryVos', 'selected', 'type',
        }
        for item in (root, child):
            self.assertEqual(set(item), expected_fields)
            self.assertEqual(item['type'], 'Or')
        self.assertEqual(root['name'], '系统失效')
        self.assertEqual(child['name'], '供电开路')
        self.assertEqual(child['parentId'], root['id'])
        self.assertEqual(child['fmeaParentId'], root['fmeaId'])
        self.assertFalse(root['selected'])
        self.assertTrue(child['selected'])
        self.assertIsNone(child['children'])

    def test_fta_still_calls_original_matcher_and_preserves_empty_fallback(self):
        client = service.app.test_client()
        with patch.object(service, 'query_fault_chain_from_neo4j', return_value=([], {})) as query:
            response = client.get('/api/fta/inference-results', query_string={'faultMode': '供电开路'})
            query.assert_called_once_with('供电开路', for_fta=True)
        self.assertEqual(response.status_code, 200)
        root, = response.get_json()['result']
        self.assertEqual(root['name'], '供电开路')
        self.assertIsNone(root['children'])
        with patch.object(service, 'get_driver', side_effect=AssertionError('Empty input must not query')):
            self.assertEqual(client.post('/api/fta/inference-results', json=[]).get_json()['result'], [])


class FtaCausalSession:
    """Serve the actual causal-neighborhood query from a small in-memory graph."""
    def __init__(self, graph):
        self.graph = graph
        self.calls = []

    def run(self, query, **params):
        self.calls.append((query, params))
        node_map = {node['id']: node for node in self.graph['nodes']}
        rows = []
        for node_id in params['nodeIds']:
            for relation in self.graph['edges']:
                raw_relation = relation['rawRelationType']
                if raw_relation not in params['relationTypes']:
                    continue
                source, target = relation['from'], relation['to']
                neighbor_id = target if node_id == source else source if node_id == target else None
                neighbor = node_map.get(neighbor_id)
                if neighbor is None or neighbor['label'] not in params['eventLabels']:
                    continue
                rows.append({
                    'id': neighbor_id, 'label': neighbor['label'],
                    'props': {'name': neighbor['name']},
                    'source': source, 'relation': raw_relation, 'target': target,
                })
        return Mock(data=lambda: rows[:params['rowLimit']])


class FtaCausalTreeTests(unittest.TestCase):
    def setUp(self):
        self.app = service.create_app()
        self.app.logger = Mock()
        self.client = self.app.test_client()
        driver_patch = patch.object(service, 'get_driver', side_effect=AssertionError('Unexpected database access'))
        driver_patch.start()
        self.addCleanup(driver_patch.stop)

    def graph(self, specs, relations):
        return {
            'nodes': [service.build_node_view({
                'id': node_id, 'label': label, 'props': {'name': name},
            }) for node_id, name, label in specs],
            'edges': [service.build_edge_view(edge(source, relation, target))
                      for source, relation, target in relations],
        }

    def request_graph(self, graph, focus, payload=None):
        best = next(node for node in graph['nodes'] if node['id'] == focus)
        with patch.object(service, 'query_fault_chain_from_neo4j', return_value=([best], graph)):
            return self.client.post('/api/fta/inference-results', json=payload or {'text': best['name']})

    def flatten(self, trees):
        result = []
        for tree in trees:
            result.append(tree)
            result.extend(self.flatten(tree['children'] or []))
        return result

    def assert_forest(self, response, graph):
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual(set(body), ENVELOPE_FIELDS)
        self.assertIs(body['success'], True)
        expected_fields = {
            'Rect', 'Results', 'children', 'count', 'faultMode', 'fmeaId',
            'fmeaParentId', 'id', 'lamda', 'name', 'parentId',
            'rmaSTSLibraryVos', 'selected', 'type',
        }
        graph_edges = {(edge['from'], edge['to']) for edge in graph['edges']
                       if edge['rawRelationType'] in service.fta_causal_relation_types()}
        trees = body['result']
        flattened = self.flatten(trees)
        self.assertEqual(len({node['id'] for node in flattened}), len(flattened))
        for root in trees:
            self.assertEqual(root['parentId'], '0')
            self.assertIsNone(root['fmeaParentId'])
        for parent in flattened:
            self.assertEqual(set(parent), expected_fields)
            self.assertIsInstance(parent['id'], str)
            self.assertIsInstance(parent['name'], str)
            self.assertIsInstance(parent['selected'], bool)
            self.assertEqual(parent['type'], 'Or')
            self.assertTrue(parent['children'] is None or len(parent['children']) > 0)
            for child in parent['children'] or []:
                self.assertEqual(child['parentId'], parent['id'])
                self.assertEqual(child['fmeaParentId'], parent['fmeaId'])
                self.assertIn((child['fmeaId'], parent['fmeaId']), graph_edges)
        return trees

    def branched_graph(self):
        return self.graph([
            ('unit', '电磁阀', 'Machine'),
            ('deep', '材料老化', 'ComponentFailureMode'),
            ('cause-a', '密封破损', 'ComponentFailureMode'),
            ('cause-b', '阀体裂纹', 'ComponentFailureMode'),
            ('fault', '泄漏', 'UnitFailureMode'),
            ('effect', '供气失效', 'SystemFailureMode'),
            ('measure', '更换密封件', 'DesignMeasure'),
            ('function', '控制供气', 'Function'),
            ('attribute', '工作阶段', 'OccurrenceStage'),
            ('unrelated', '其他产品失效', 'UnitFailureMode'),
        ], [
            ('unit', '存在故障', 'fault'),
            ('deep', '导致', 'cause-a'),
            ('cause-a', 'LEADS_TO', 'fault'),
            ('cause-b', '导致', 'fault'),
            ('fault', '导致', 'effect'),
            ('fault', 'SOLUTION', 'measure'),
            ('unit', 'HAS_FUNCTION', 'function'),
            ('fault', 'OCCURRENCE_STAGE', 'attribute'),
        ])

    def test_real_edges_keep_all_causes_and_exclude_support_nodes(self):
        graph = self.branched_graph()
        root, = self.assert_forest(self.request_graph(graph, 'fault'), graph)
        self.assertEqual(root['fmeaId'], 'effect')
        fault, = root['children']
        self.assertEqual(fault['fmeaId'], 'fault')
        self.assertTrue(fault['selected'])
        self.assertEqual({child['fmeaId'] for child in fault['children']}, {'cause-a', 'cause-b'})
        self.assertEqual({node['fmeaId'] for node in self.flatten([root])},
                         {'effect', 'fault', 'cause-a', 'cause-b', 'deep'})

    def test_shared_causes_are_preserved_under_each_branch(self):
        graph = self.graph([
            (node_id, node_id, 'UnitFailureMode') for node_id in ('shared', 'left', 'right', 'top')
        ], [
            ('shared', 'LEADS_TO', 'left'), ('shared', '导致', 'right'),
            ('left', 'LEADS_TO', 'top'), ('right', 'LEADS_TO', 'top'),
            ('right', '导致', 'top'),
        ])
        root, = self.assert_forest(self.request_graph(graph, 'top'), graph)
        self.assertEqual({child['fmeaId'] for child in root['children']}, {'left', 'right'})
        shared = [node for node in self.flatten([root]) if node['fmeaId'] == 'shared']
        self.assertEqual(len(shared), 2)
        self.assertNotEqual(shared[0]['id'], shared[1]['id'])

    def test_multiple_top_events_return_separate_trees(self):
        graph = self.graph([
            (node_id, node_id, 'UnitFailureMode') for node_id in ('cause', 'effect-a', 'effect-b')
        ], [('cause', '导致', 'effect-a'), ('cause', 'LEADS_TO', 'effect-b')])
        trees = self.assert_forest(self.request_graph(graph, 'cause'), graph)
        self.assertEqual({root['fmeaId'] for root in trees}, {'effect-a', 'effect-b'})
        self.assertTrue(all(root['children'][0]['fmeaId'] == 'cause' for root in trees))

    def test_entity_matches_use_all_linked_faults_as_anchors(self):
        graph = self.graph([
            ('unit', '电磁阀', 'Machine'), ('a', '泄漏', 'UnitFailureMode'),
            ('b', '卡滞', 'UnitFailureMode'), ('support', '更换', 'DesignMeasure'),
        ], [('unit', '存在故障', 'a'), ('unit', 'HAS_FAILURE_MODE', 'b'), ('a', 'SOLUTION', 'support')])
        trees = self.assert_forest(self.request_graph(graph, 'unit'), graph)
        self.assertEqual({root['fmeaId'] for root in trees}, {'a', 'b'})
        self.assertTrue(all(root['selected'] and root['children'] is None for root in trees))

    def test_cycles_and_self_loops_terminate_without_fabricating_edges(self):
        for relations, roots in [
            ([('a', '导致', 'b'), ('b', '导致', 'a')], {'a'}),
            ([('a', '导致', 'a')], {'a'}),
            ([('a', '导致', 'b'), ('b', '导致', 'c'), ('c', '导致', 'b'),
              ('a', '导致', 'd')], {'b', 'd'}),
        ]:
            with self.subTest(relations=relations):
                ids = {node_id for source, _, target in relations for node_id in (source, target)}
                graph = self.graph([(node_id, node_id, 'UnitFailureMode') for node_id in sorted(ids)], relations)
                trees = self.assert_forest(self.request_graph(graph, 'a'), graph)
                self.assertEqual({root['fmeaId'] for root in trees}, roots)
                for root in trees:
                    path_ids = [node['fmeaId'] for node in self.flatten([root])]
                    self.assertEqual(len(set(path_ids)), len(path_ids))
                self.app.logger.warning.assert_called()

    def test_single_get_and_post_keep_product_context_and_query_priority(self):
        cases = [
            ({'productName': '电磁阀', 'function': '控制供气', 'faultMode': '泄漏'}, '电磁阀 控制供气 泄漏'),
            ({'productName': '电磁阀', 'text': '泄漏', 'faultMode': '卡滞', 'name': '其他'}, '电磁阀 泄漏'),
            ({'text': ' ', 'faultMode': '泄漏', 'name': '其他'}, '泄漏'),
            ({'text': ' ', 'faultMode': ' ', 'name': '泄漏'}, '泄漏'),
            ({'productName': '电磁阀', 'function': None, 'faultMode': None}, '电磁阀'),
            ({'productName': '电磁阀', 'text': '电磁阀'}, '电磁阀'),
        ]
        for item, expected in cases:
            for method in ('GET', 'POST'):
                with self.subTest(item=item, method=method), patch.object(
                    service, 'query_fault_chain_from_neo4j', return_value=([], {}),
                ) as query:
                    kwargs = {'query_string': {key: value for key, value in item.items() if value is not None}} if method == 'GET' else {'json': item}
                    response = self.client.open('/api/fta/inference-results', method=method, **kwargs)
                    self.assertEqual(response.status_code, 200)
                    query.assert_called_once_with(expected, for_fta=True)

    def test_null_and_blank_inputs_never_query_a_database(self):
        with patch.object(service, 'query_fault_chain_from_neo4j', side_effect=AssertionError('Empty query')) as query:
            for payload in ({'id': 'input', 'productName': None, 'function': None, 'faultMode': None,
                             'name': None, 'text': None}, [None], {'faultMode': ' '}):
                response = self.client.post('/api/fta/inference-results', json=payload)
                self.assertEqual(response.status_code, 200)
                self.assertFalse(response.get_json()['result'][0]['selected'])
            query.assert_not_called()

    def test_empty_batches_stay_empty_for_get_and_post(self):
        with patch.object(service, 'query_fault_chain_from_neo4j') as query:
            for key in ('items', 'data', 'faultModes', 'result'):
                for response in (
                    self.client.get('/api/fta/inference-results', query_string={key: '[]'}),
                    self.client.post('/api/fta/inference-results', json={key: []}),
                ):
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.get_json()['result'], [])
            query.assert_not_called()

    def test_batch_ids_and_query_context_survive_all_supported_formats(self):
        items = [
            {'id': 'input-a', 'productName': '电磁阀', 'faultMode': '泄漏'},
            {'id': 'input-b', 'productName': '液压泵', 'text': '泄漏'},
        ]
        params = [(key, item.get(key, '')) for item in items for key in ('id', 'productName', 'faultMode', 'text')]
        requests = [('GET', {'query_string': params}), ('POST', {'json': items})]
        for key in ('items', 'data', 'faultModes', 'result'):
            requests.extend([
                ('GET', {'query_string': {key: json.dumps(items, ensure_ascii=False)}}),
                ('POST', {'json': {key: items}}),
            ])
        for method, kwargs in requests:
            with self.subTest(method=method, kwargs=kwargs), patch.object(
                service, 'query_fault_chain_from_neo4j', return_value=([], {}),
            ) as query:
                response = self.client.open('/api/fta/inference-results', method=method, **kwargs)
                self.assertEqual(response.status_code, 200)
                trees = response.get_json()['result']
                self.assertEqual([root['fmeaId'] for root in trees], ['input-a', 'input-b'])
                self.assertEqual(len({root['id'] for root in trees}), 2)
                self.assertEqual([call.args[0] for call in query.call_args_list], ['电磁阀 泄漏', '液压泵 泄漏'])

    def test_database_and_tree_failures_return_failure_envelope_and_log(self):
        for target in ('query_fault_chain_from_neo4j', 'build_fta_trees'):
            with self.subTest(target=target), \
                 patch.object(service, 'query_fault_chain_from_neo4j', return_value=([], {})), \
                 patch.object(service, target, side_effect=RuntimeError('internal details')):
                response = self.client.post('/api/fta/inference-results', json={'faultMode': '泄漏'})
            self.assertEqual(response.status_code, 500)
            body = response.get_json()
            self.assertEqual(set(body), ENVELOPE_FIELDS)
            self.assertIs(body['success'], False)
            self.assertEqual(body['code'], 500)
            self.assertEqual(body['result'], [])
            self.assertNotIn('internal details', body['message'])
            self.app.logger.exception.assert_called()

    def test_failed_batch_does_not_return_partial_success(self):
        with patch.object(service, 'query_fault_chain_from_neo4j', side_effect=[([], {}), RuntimeError('failed')]):
            response = self.client.post('/api/fta/inference-results', json=[{'faultMode': '泄漏'}, {'faultMode': '卡滞'}])
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.get_json()['result'], [])

    def test_neighborhood_loader_reads_both_directions_and_deeper_causes(self):
        graph = self.branched_graph()
        for focus in ('fault', 'unit'):
            with self.subTest(focus=focus):
                session = FtaCausalSession(graph)
                direct = {'nodes': [node for node in graph['nodes'] if node['id'] in {'unit', 'fault'}],
                          'edges': [relation for relation in graph['edges'] if relation['relationType'] == 'HAS_FAILURE_MODE']}
                actual = service.fetch_fta_causal_graph(session, direct, focus)
                expected_ids = {'fault', 'cause-a', 'cause-b', 'deep', 'effect'}
                if focus == 'unit':
                    expected_ids.add('unit')
                self.assertEqual({node['id'] for node in actual['nodes']},
                                 expected_ids)
                self.assertEqual(session.calls[0][1]['nodeIds'], ['fault'])
                self.assertLessEqual(len(session.calls), 3)
                self.assertTrue(any('cause-a' in params['nodeIds'] for _, params in session.calls))
                self.assertTrue(all('MATCH (node)-[rel]-(neighbor)' in query for query, _ in session.calls))
                self.assertEqual({(edge['from'], edge['to']) for edge in actual['edges']
                                  if edge['relationType'] == 'LEADS_TO'},
                                 {('cause-a', 'fault'), ('cause-b', 'fault'), ('deep', 'cause-a'), ('fault', 'effect')})

    def test_exact_fta_match_keeps_first_homonym_and_all_causal_branches(self):
        graph = self.branched_graph()
        same_name = [
            service.build_node_view({'id': key, 'label': label, 'props': {'name': '泄漏'}})
            for key, label in [('fault', '单机级故障模式'), ('other', '组件级故障模式')]
        ]
        driver = Mock()
        session = FtaCausalSession(graph)
        driver.session.return_value.__enter__ = Mock(return_value=session)
        driver.session.return_value.__exit__ = Mock(return_value=False)
        with (patch.object(service, 'get_driver', return_value=driver),
              patch.object(service, 'find_fault_nodes_by_name', return_value=same_name),
              patch.object(service, 'merge_all_direct_relations', return_value=graph),
              patch.object(service, 'ensure_fault_search_index', side_effect=AssertionError('Unexpected full text')),
              patch.object(service, 'build_query_display_graph', side_effect=AssertionError('Unexpected pruning'))):
            response = self.client.post('/api/fta/inference-results', json={'faultMode': '泄漏'})
        root, = self.assert_forest(response, graph)
        fault, = root['children']
        self.assertEqual(fault['fmeaId'], 'fault')
        self.assertTrue(fault['selected'])
        self.assertEqual({child['fmeaId'] for child in fault['children']}, {'cause-a', 'cause-b'})

    def test_actual_matcher_passes_full_graph_without_display_pruning_or_models(self):
        graph = self.branched_graph()
        best = next(node for node in graph['nodes'] if node['id'] == 'fault')
        candidate = {**best, 'entityEntryPriority': 0, 'hybridRecallScore': 0.9}
        session = FtaCausalSession(graph)
        driver = Mock()
        driver.session.return_value.__enter__ = Mock(return_value=session)
        driver.session.return_value.__exit__ = Mock(return_value=False)
        with patch.multiple(service,
                            get_driver=Mock(return_value=driver),
                            find_fault_nodes_by_name=Mock(return_value=[]),
                            ensure_fault_search_index=Mock(),
                            recall_fault_candidates=Mock(return_value=[candidate]),
                            fetch_local_fault_subgraph=Mock(return_value=(graph, 3)),
                            merge_all_direct_relations=Mock(return_value=graph)), \
             patch.object(service, 'build_query_display_graph', side_effect=AssertionError('Branch pruning')), \
             patch.object(service, 'merge_causal_chains_for_focus', side_effect=AssertionError('Primary chain only')), \
             patch.object(service, 'get_project_bert_encoder', side_effect=AssertionError('BERT')), \
             patch.object(service, 'call_query_rewrite_llm', side_effect=AssertionError('LLM')):
            response = self.client.post('/api/fta/inference-results', json={'faultMode': '泄漏'})
        root, = self.assert_forest(response, graph)
        self.assertEqual(root['fmeaId'], 'effect')
        self.assertEqual({node['fmeaId'] for node in self.flatten([root])},
                         {'effect', 'fault', 'cause-a', 'cause-b', 'deep'})

    def test_oversized_tree_returns_failure_instead_of_silently_losing_branches(self):
        graph = self.branched_graph()
        config = service.fault_query_config()
        config = {**config, 'limits': {**config['limits'], 'maxResultNodes': 3}}
        with patch.object(service, 'fault_query_config', return_value=config):
            response = self.request_graph(graph, 'fault')
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.get_json()['result'], [])
        self.app.logger.exception.assert_called_once()

    def test_batch_forests_share_unique_node_ids(self):
        graph = self.branched_graph()
        response = self.request_graph(graph, 'fault', payload=[{'faultMode': '泄漏'}, {'faultMode': '泄漏'}])
        trees = self.assert_forest(response, graph)
        self.assertEqual(len(trees), 2)
        self.assertEqual(len(self.flatten(trees)), 10)

    def test_isolated_fault_and_causal_phenomenon_are_valid_events(self):
        graph = self.graph([
            ('fault', '泄漏', 'UnitFailureMode'), ('symptom', '压力下降', '故障现象'),
        ], [('fault', '导致', 'symptom')])
        root, = self.assert_forest(self.request_graph(graph, 'symptom'), graph)
        self.assertEqual(root['fmeaId'], 'symptom')
        self.assertEqual(root['children'][0]['fmeaId'], 'fault')
        isolated = {'nodes': [graph['nodes'][0]], 'edges': []}
        root, = self.assert_forest(self.request_graph(isolated, 'fault'), isolated)
        self.assertEqual(root['fmeaId'], 'fault')
        self.assertIsNone(root['children'])
        self.assertTrue(root['selected'])

    def test_neighborhood_limits_fail_instead_of_returning_a_partial_graph(self):
        graph = self.branched_graph()
        config = service.fault_query_config()
        seed = {'nodes': [node for node in graph['nodes'] if node['id'] == 'fault'], 'edges': []}
        for limits in ({'maxResultNodes': 2}, {'maxResultEdges': 1}):
            with self.subTest(limits=limits), patch.object(service, 'fault_query_config', return_value={
                **config, 'limits': {**config['limits'], **limits},
            }):
                with self.assertRaisesRegex(ValueError, '上限'):
                    service.fetch_fta_causal_graph(FtaCausalSession(graph), seed, 'fault')


if __name__ == '__main__':
    unittest.main()
