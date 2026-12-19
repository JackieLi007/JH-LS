from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from neo4j.time import DateTime

from backend import app as web, graph_registry as registry
from backend.kg_pipeline_service import list_kg_versions, version_record_summary
from kg_tool import versioning
from kg_tool.graph_edits import undo_graph_edit
from kg_tool.neo4j_graph import Neo4jConfig, restore_properties, snapshot_properties


class GraphEditVersionsTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict('os.environ', {'NEO4J_INSTANCE': ''}))
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(registry, 'GRAPH_ARTIFACT_ROOT', root))
        self.enterContext(patch.object(registry, 'GRAPH_REGISTRY_PATH', root / 'registry.json'))
        self.database = registry.default_graph()['database']
        self.history = registry.graph_version_history_path(self.database)
        self.client = web.create_app().test_client()
        self.enterContext(patch.object(web, 'read_auth_user', return_value={'role': 'editor', 'username': 'tester'}))
        self.enterContext(patch.object(web, 'fetch_graph_from_neo4j', return_value={'nodes': [], 'edges': []}))
        driver = self.enterContext(patch.object(web, 'get_driver')).return_value
        self.tx = driver.session.return_value.__enter__.return_value.begin_transaction.return_value.__enter__.return_value
        self.ontology = {
            'id': 'inventory', 'name': '仓储本体', 'version': 7,
            'nodeTypes': [{'id': 'item', 'name': '货品', 'attributes': [
                {'name': '库存', 'type': '整数'}, {'name': '启用', 'type': '布尔'},
            ]}],
            'relationTypes': [],
        }
        self.properties = {
            'id': 'stable-id', 'name': '甲', 'ontology_id': 'inventory', 'ontology_version': 7,
            'ontology_type_id': 'item', '库存': 8, '启用': True,
        }
        self.before = {'labels': ['货品'], 'properties': self.properties}
        self.after = {'labels': ['货品'], 'properties': {**self.properties, 'name': '乙', '库存': 0, '启用': False}}
        self.edge = {'source': 'parent', 'target': 'n', 'relation': '存放', 'properties': {'批次': [1, 2]},
                     'sourceName': '甲仓', 'targetName': '乙'}
        self.first = self.append({'ontology': self.ontology, 'fileName': '测试.csv', 'sourceType': 'table'})

    def append(self, payload, summary=None):
        return versioning.record_triple_version(payload, summary or {}, history_path=self.history, max_versions=None)

    def test_custom_ontology_create_preserves_definition_and_directed_links(self):
        self.tx.run.return_value.single.side_effect = [
            {'id': 'n'}, {'id': 'parent', 'label': '货品', 'props': self.properties}, {'count': 1},
        ]
        self.ontology['relationTypes'] = [
            {'id': 'stored', 'name': '存放', 'sourceType': 'item', 'targetType': 'item'},
        ]
        self.append({'ontology': self.ontology})
        with (patch('kg_tool.graph_edits._snapshot', return_value=self.after),
              patch('kg_tool.graph_edits._relationships', return_value={'r': self.edge})):
            response = self.client.post('/api/graph/nodes', json={
                'name': '乙', 'ontologyId': 'inventory', 'ontologyVersion': 7, 'nodeTypeId': 'item',
                'relations': [{'direction': 'incoming', 'relationId': 'stored', 'nodeId': 'parent'}],
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['result']['graph']['version']['versionLabel'], 'V3')
        current = versioning.list_triple_versions(history_path=self.history)[-1]
        self.assertEqual(current['payload']['ontology'], self.ontology)
        summary = version_record_summary(current)
        self.assertEqual(summary['write']['createdRelationships'], 1)
        self.assertEqual(summary['changes']['relationships'][0]['sourceName'], '甲仓')
        self.tx.commit.assert_called_once()

    def test_update_records_typed_values_and_ignores_unchanged_or_invalid_input(self):
        self.tx.run.return_value.single.return_value = {'id': 'n', 'label': '货品', 'props': self.properties}
        for body, code in [({'name': '甲'}, 200), ({'attributes': {'库存': 'x'}}, 400)]:
            self.assertEqual(self.client.patch('/api/graph/nodes/n', json=body).status_code, code)
        self.tx.commit.assert_not_called()
        with patch('kg_tool.graph_edits._snapshot', side_effect=[self.before, self.after]):
            response = self.client.patch('/api/graph/nodes/n', json={
                'name': '乙', 'attributes': {'库存': '0', '启用': 'false'},
            })
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('changes', response.json['result']['graph']['version'])
        item, original = self.client.get('/api/kg/versions').json['versions']
        self.assertEqual(original['title'], '图谱构建')
        self.assertEqual(original['fileName'], '测试.csv')
        self.assertEqual((item['versionLabel'], item['operator'], item['ontologyName']), ('V2', 'tester', '仓储本体'))
        fields = {field['field']: field for field in item['changes']['fields']}
        self.assertEqual(fields['库存']['before'], 8)
        self.assertEqual(fields['库存']['after'], 0)
        self.assertIs(fields['启用']['after'], False)
        self.assertEqual(fields['节点名称']['after'], '乙')

    def test_delete_and_rollback_remap_recreated_node_for_subsequent_undo(self):
        prior = self.append({'sourceType': 'manual'}, {'graph_edit': {
            'nodes': [{'id': 'n', 'before': self.before, 'after': self.after}],
            'relationships': [{**self.edge, 'created': True}],
        }})
        self.tx.run.return_value.single.return_value = {'id': 'n', 'label': '货品', 'props': self.after['properties']}
        self.tx.run.return_value.consume.return_value.counters.nodes_deleted = 1
        with (patch('kg_tool.graph_edits._snapshot', side_effect=[self.after, None]),
              patch('kg_tool.graph_edits._relationships', return_value={'r': self.edge})):
            response = self.client.delete('/api/graph/nodes/n')
        self.assertEqual(response.json['result']['graph']['version']['write']['deletedRelationships'], 1)
        with patch.object(versioning, '_import_driver') as driver:
            tx = driver.return_value.driver.return_value.session.return_value.__enter__.return_value.begin_transaction.return_value
            tx.run.return_value.single.side_effect = [{'id': 'restored'}, {'count': 1}]
            versioning.rollback_triple_versions(Neo4jConfig('', '', ''), history_path=self.history,
                                               target_version_id=prior['version_id'])
            self.assertEqual(tx.run.call_args.kwargs['target'], 'restored')
            self.assertEqual(tx.run.call_args.kwargs['props'], {'批次': [1, 2]})
        restored = versioning.list_triple_versions(history_path=self.history)[-1]
        edit = restored['write_summary']['graph_edit']
        self.assertEqual(edit['nodes'][0]['id'], 'restored')
        self.assertEqual(edit['relationships'][0]['target'], 'restored')
        self.assertEqual(self.append({})['version_number'], 4)

    def test_clone_maps_endpoints_and_preserves_neo4j_types(self):
        props = {'time': DateTime(2025, 1, 2, 3, 4, 5, 123456789), 'bytes': b'abc'}
        self.assertEqual(restore_properties(json.loads(json.dumps(snapshot_properties(props)))), props)
        record = {'write_summary': {'graph_edit': {
            'nodes': [{'id': 'n', 'before': None, 'after': self.after}],
            'relationships': [{**self.edge, 'created': True}],
        }}}
        copy = versioning.remap_version_nodes(record, {'n': 'c', 'parent': 'p'})
        tx = MagicMock()
        tx.run.return_value.single.return_value = {'count': 1}
        counts = {'deleted_nodes': 0, 'deleted_relationships': 0}
        undo_graph_edit(tx, copy['write_summary']['graph_edit'], counts, {})
        self.assertEqual(tx.run.call_args_list[0].kwargs['source'], 'p')
        self.assertEqual(tx.run.call_args_list[0].kwargs['target'], 'c')
        self.assertEqual(tx.run.call_args.kwargs['id'], 'c')
        self.assertEqual(record['write_summary']['graph_edit']['nodes'][0]['id'], 'n')

    def test_old_history_numbering_pagination_and_failed_commit(self):
        data = json.loads(self.history.read_text(encoding='utf8'))
        del data['versions'][0]['version_number'], data['last_version_number']
        self.history.write_text(json.dumps(data), encoding='utf8')
        for _ in range(11):
            self.append({'sourceType': 'manual', 'ontologyId': 'inventory', 'ontologyVersion': 7})
        with self.assertRaises(RuntimeError):
            versioning.record_triple_version({}, {}, history_path=self.history, max_versions=None,
                                              commit=MagicMock(side_effect=RuntimeError('commit failed')))
        newest = list_kg_versions(graph_database=self.database)
        oldest = self.client.get('/api/kg/versions?offset=10').json
        self.assertEqual(newest['total'], 12)
        self.assertEqual(newest['versions'][0]['versionLabel'], 'V12')
        self.assertEqual(newest['versions'][0]['ontologyName'], '仓储本体')
        self.assertEqual([v['versionLabel'] for v in oldest['versions']], ['V2', 'V1'])
        self.assertEqual(oldest['versions'][-1]['versionId'], self.first['version_id'])


if __name__ == '__main__':
    unittest.main()
