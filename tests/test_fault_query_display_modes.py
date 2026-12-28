from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from backend.app import (
    build_edge_view, build_fault_chain_conclusion, build_query_display_graph, build_top_matches,
    configured_fault_relation_types, create_app,
)
from backend.fault_query_config import DEFAULT_CONFIG, relation_group_for_edge


def node(node_id: str, name: str, label: str) -> dict:
    return {
        'id': node_id,
        'name': name,
        'label': label,
        'level': label,
        'type': 'fault' if '故障模式' in label else 'entity',
    }


def edge(source: str, relation: str, target: str) -> dict:
    return {
        'from': source,
        'to': target,
        'label': relation,
        'relationType': relation,
    }


class FaultQueryDisplayModesTest(unittest.TestCase):
    def test_system_and_unit_have_faults_in_exact_name_queries(self) -> None:
        self.assertIn('具有', DEFAULT_CONFIG['relationGroups']['fault_link'])
        self.assertIn('具有', configured_fault_relation_types())
        for level, name, fault in [
            ('系统', '地面测发控系统', '参数测量异常'),
            ('单机', '箭上动力测控组合', '输入电压偏差'),
        ]:
            with self.subTest(level=level), patch('backend.app.select_request_graph'), \
                    patch('backend.app.get_driver') as driver:
                session = driver.return_value.session.return_value.__enter__.return_value
                neighbors = [
                    {'id': 'fault', 'label': level + '级故障模式', 'props': {'name': fault},
                     'source': 'owner', 'relation': '具有', 'target': 'fault'},
                    {'id': 'attr', 'label': '属性', 'props': {'name': '编号'},
                     'source': 'owner', 'relation': '具有', 'target': 'attr'},
                ]
                session.run.side_effect = [
                    [{'id': 'owner', 'label': level, 'props': {'name': name}}],
                    MagicMock(**{'data.return_value': neighbors}),
                ]
                response = create_app().test_client().post('/api/query', json={'text': name})
                self.assertEqual(response.status_code, 200)
                result = response.get_json()['result']
                self.assertIn(fault, result['conclusion'])
                self.assertEqual(result['subgraph']['directFaultNodeIds'], ['fault'])
                link, = result['subgraph']['edges']
                self.assertEqual((link['from'], link['to']), ('owner', 'fault'))
                self.assertEqual((link['label'], link['rawRelationType']), ('具有', '具有'))
                self.assertEqual((link['relationGroup'], link['relationType']), ('fault_link', 'HAS_FAILURE_MODE'))

    def test_have_relation_keeps_attributes_and_compound_names_separate(self) -> None:
        owner = node('owner', '液氧阀', '单机')
        attr = node('attr', '编号', '属性')
        view = build_edge_view({'source': 'owner', 'relation': '具有', 'target': 'attr'},
                               {'owner': owner, 'attr': attr})
        self.assertEqual(view['relationType'], 'HAS')
        self.assertEqual(relation_group_for_edge(view), 'attribute_link')
        for label in ('有', 'HAS', '具有功能', '具有技术要求'):
            with self.subTest(label=label):
                self.assertNotEqual(relation_group_for_edge(edge('owner', label, 'x')), 'fault_link')
                view = build_edge_view({'source': 'owner', 'relation': label, 'target': 'x'})
                self.assertNotEqual(view['relationGroup'], 'fault_link')
        for label in ('具有', '具有故障模式', '存在故障', '故障模式', 'HAS_FAILURE_MODE'):
            with self.subTest(label=label):
                self.assertEqual(relation_group_for_edge(edge('owner', label, 'fault')), 'fault_link')

    def test_entity_shows_all_direct_faults_without_expanding_chains(self) -> None:
        graph = {
            'nodes': [
                node('machine', '液氧阀', '单机'),
                node('fault-a', '打不开', '单机级故障模式'),
                node('fault-b', '泄漏', '单机级故障模式'),
                node('fault-c', '响应迟缓', '单机级故障模式'),
                node('effect', '压力下降', '系统级故障模式'),
                node('function', '流量调节', '单机功能'),
            ],
            'edges': [
                edge('machine', '存在故障', 'fault-a'),
                edge('machine', '存在故障', 'fault-b'),
                edge('machine', '存在故障', 'fault-c'),
                edge('fault-a', '导致', 'effect'),
                edge('machine', '具有功能', 'function'),
            ],
        }
        result = build_query_display_graph(graph, 'machine', '液氧阀')
        self.assertEqual(
            {item['id'] for item in result['nodes']},
            {'machine', 'fault-a', 'fault-b', 'fault-c'},
        )
        self.assertEqual(set(result['directFaultNodeIds']), {'fault-a', 'fault-b', 'fault-c'})
        self.assertNotIn('effect', {item['id'] for item in result['nodes']})
        self.assertNotIn('function', {item['id'] for item in result['nodes']})

    def test_exact_name_lookup_keeps_distinct_nodes_without_using_fulltext(self) -> None:
        name = '测试阀（A-123）关闭后压力无法恢复'
        driver = MagicMock()
        session = driver.session.return_value.__enter__.return_value
        session.run.side_effect = [
            [
                {'id': 'valve-a', 'label': '检验结论', 'props': {'name': name, 'owner': '设备甲'}},
                {'id': 'valve-b', 'label': '检验结论', 'props': {'name': name, 'owner': '设备乙'}},
            ],
            MagicMock(**{'data.return_value': []}),
        ]
        with (
            patch('backend.app.get_driver', return_value=driver),
            patch('backend.app.select_request_graph'),
            patch('backend.app.ensure_fault_search_index', side_effect=AssertionError('full-text index used')),
        ):
            response = create_app().test_client().post('/api/query', json={'text': name})

        self.assertEqual(response.status_code, 200)
        result = response.json['result']
        self.assertEqual(session.run.call_args_list[0].kwargs, {'name': name, 'preferredNodeId': ''})
        self.assertEqual(result['nodeId'], 'valve-a')
        self.assertEqual([item['id'] for item in result['subgraph']['nodes']], ['valve-a'])
        self.assertEqual([item['id'] for item in result['topMatches']], ['valve-a', 'valve-b'])
        self.assertEqual([item['confidence'] for item in result['topMatches']], [100, 100])
        self.assertTrue(all(item['ranking'] == {'method': 'exact-name'} for item in result['topMatches']))

    def test_selecting_a_homonym_loads_its_id_and_preserves_sorted_candidates(self) -> None:
        driver = MagicMock()
        session = driver.session.return_value.__enter__.return_value
        record = {'id': 'branch-b', 'label': '检验结论', 'props': {'name': '流量不足', 'owner': '支路乙'}}
        session.run.side_effect = [
            MagicMock(**{'single.return_value': record}),
            MagicMock(**{'data.return_value': []}),
        ]
        candidates = [
            {'id': 'branch-a', 'name': '流量不足', 'confidence': 58, 'rank': 1},
            {'id': 'branch-b', 'name': '流量不足', 'confidence': 81, 'rank': 2},
        ]
        with patch('backend.app.get_driver', return_value=driver), patch('backend.app.select_request_graph'):
            response = create_app().test_client().post('/api/query/node', json={
                'text': '两条支路流量不足', 'nodeId': 'branch-b', 'topMatches': candidates,
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(session.run.call_args_list[0].kwargs, {'nodeId': 'branch-b'})
        result = response.json['result']
        self.assertEqual(result['nodeId'], 'branch-b')
        self.assertEqual(result['subgraph']['nodes'][0]['owner'], '支路乙')
        self.assertEqual([(m['rank'], m['id']) for m in result['topMatches']], [(1, 'branch-b'), (2, 'branch-a')])

    def test_candidate_ranking_orders_by_displayed_confidence_and_keeps_signals(self) -> None:
        first = {
            **node('first', '液氧阀', '单机'),
            'entityEntryPriority': 0.97,
            'unrelatedPenalty': 0.015,
            'faultChainScore': 0.58,
            'finalRelevanceScore': 0.51,
            'subjectMatchScore': 0.97,
            'score': 58,
        }
        second = {
            **first,
            'id': 'second',
            'name': '开启失败',
            'entityEntryPriority': 0.0,
            'faultChainScore': 0.81,
            'score': 81,
        }

        matches = build_top_matches('液氧阀打不开', [first, second])
        self.assertEqual([item['id'] for item in matches], ['second', 'first'])
        self.assertEqual([item['confidence'] for item in matches], [81, 58])
        self.assertEqual(matches[1]['ranking'], {
            'method': 'fault-chain',
            'entityEntryPriority': 0.97,
            'unrelatedPenalty': 0.015,
            'faultChainScore': 0.58,
            'finalRelevanceScore': 0.51,
            'subjectMatchScore': 0.97,
        })
        self.assertEqual(matches[0]['ranking']['faultChainScore'], 0.81)

    def test_confidence_is_applied_before_top_five_cutoff_and_ties_are_stable(self) -> None:
        candidates = [
            {**node(str(index), f'现象{index}', '检验结论'), 'score': value}
            for index, value in enumerate([23, 44, 67, 67, 45, 85.2, 85.7])
        ]
        matches = build_top_matches('故障描述', candidates)
        self.assertEqual([m['id'] for m in matches], ['6', '5', '2', '3', '4'])
        self.assertEqual([m['rank'] for m in matches], [1, 2, 3, 4, 5])

    def test_description_expands_the_highest_displayed_match(self) -> None:
        driver = MagicMock()
        session = driver.session.return_value.__enter__.return_value
        session.run.return_value.data.return_value = []
        candidates = [
            {**node('pump', '冷却泵', '单机'), 'entityEntryPriority': 0.95, 'hybridRecallScore': 0.05},
            {**node('flow', '流量波动', '检验结论'), 'entityEntryPriority': 0.0, 'hybridRecallScore': 0.99},
        ]
        graph = {'nodes': [dict(item) for item in candidates], 'edges': []}
        with (
            patch('backend.app.select_request_graph'),
            patch('backend.app.get_driver', return_value=driver),
            patch('backend.app.ensure_fault_search_index'),
            patch('backend.app.find_fault_nodes_by_name', return_value=[]),
            patch('backend.app.recall_fault_candidates', return_value=candidates),
            patch('backend.app.fetch_local_fault_subgraph', return_value=(graph, 0)),
            patch('backend.app.unrelated_candidate_penalty', return_value=0),
        ):
            response = create_app().test_client().post('/api/query', json={'text': '冷却泵流量波动'})
        self.assertEqual(response.status_code, 200)
        result = response.json['result']
        self.assertEqual(result['topMatches'][0]['id'], 'flow')
        self.assertEqual(result['nodeId'], result['topMatches'][0]['id'])
        self.assertEqual([n['id'] for n in result['subgraph']['nodes']], ['flow'])

    def test_fault_conclusion_lists_every_direct_cause(self) -> None:
        focus = node('fault', '打不开', '单机级故障模式')
        chain = {
            'nodes': [
                focus,
                node('cause-a', '阀芯卡滞', '组件级故障模式'),
                node('cause-b', '弹簧失效', '组件级故障模式'),
                node('effect', '压力下降', '系统级故障模式'),
            ],
            'edges': [
                edge('cause-a', '导致', 'fault'),
                edge('cause-b', '导致', 'fault'),
                edge('fault', '导致', 'effect'),
            ],
            'primaryFaultNodeId': 'fault',
            'primaryChainNodeIds': ['fault', 'effect'],
            'focusCauseNodeIds': ['cause-a', 'cause-b'],
        }
        conclusion = build_fault_chain_conclusion('打不开', focus, chain)['text']
        self.assertIn('“阀芯卡滞”', conclusion)
        self.assertIn('“弹簧失效”', conclusion)
        self.assertIn('等导致了“打不开”故障', conclusion)
        self.assertIn('后续可能导致“压力下降”', conclusion)


if __name__ == '__main__':
    unittest.main()
