import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend import app as web, graph_registry as registry
from kg_tool.versioning import record_triple_version, remap_version_nodes, save_cloned_history


def node(key, name, **attributes):
    return {'labels': ['组件'], 'properties': {'id': key, 'name': name, **attributes}}


def edit(nodes=(), edges=()):
    return {'graph_edit': {'nodes': list(nodes), 'relationships': list(edges)}}


class VersionComparisonTest(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, NEO4J_INSTANCE=''))
        self.enterContext(patch.object(registry, 'GRAPH_ARTIFACT_ROOT', folder))
        self.enterContext(patch.object(registry, 'GRAPH_REGISTRY_PATH', folder / 'registry.json'))
        self.graph = registry.default_graph()['database']
        self.path = registry.graph_version_history_path(self.graph)
        self.user = self.enterContext(patch.object(web, 'read_auth_user', return_value={'role': 'editor'}))
        self.client = web.create_app().test_client()
        self.a = node('a', '一号', **{'属性.温度': 10})
        self.b = node('b', '二号')
        self.first = self.append({'entity_changes': [
            {'entity_id': key, 'element_id': 'neo-' + key, 'before': None, 'after': item, 'created': True}
            for key, item in [('a', self.a), ('b', self.b)]
        ]})

    def append(self, write):
        return record_triple_version({}, write, history_path=self.path, max_versions=None)

    def compare(self, *versions, **filters):
        return self.client.post('/api/kg/versions/compare',
                                json={'versionIds': [v['version_id'] for v in versions], **filters},
                                headers={'X-KG-Database': self.graph})

    def test_three_versions_include_intermediate_steps_and_cancel_reverted_changes(self):
        updated = node('a', '改名', **{'属性.温度': 0})
        second = self.append(edit([{'id': 'neo-a', 'before': self.a, 'after': updated}]))
        third = self.append(edit([{'id': 'neo-a', 'before': updated, 'after': self.a}]))
        saved = self.path.read_bytes()
        result = self.compare(third, self.first, second).json
        self.assertEqual(result['pairs'], [['V1', 'V3'], ['V1', 'V2'], ['V2', 'V3']])
        self.assertEqual(result['total'], 0)
        for pair, temperatures in [(1, (10, 0)), (2, (0, 10))]:
            data = self.compare(third, self.first, second, pair=pair).json
            self.assertEqual(data['counts']['node']['modified'], 1)
            field = next(f for f in data['rows'][0]['fields'] if f['field'] == '温度')
            self.assertEqual((field['before'], field['after']), temperatures)
        self.assertEqual(self.path.read_bytes(), saved)

    def test_manual_deletion_cancels_import_and_link_using_element_ids(self):
        new = node('c', '三号')
        second = self.append({
            'entity_changes': [{'entity_id': 'c', 'element_id': 'neo-c', 'before': None, 'after': new}],
            'relationship_changes': [{'source_entity_id': 'a', 'target_entity_id': 'c', 'relation_name': '包含',
                                      'before': None, 'after': {'properties': {}}}],
            'link_relationship_changes': [{'source_element_id': 'neo-c', 'target_element_id': 'neo-b',
                                           'relation_name': '相似', 'before': None, 'after': {'properties': {}}}],
        })
        third = self.append(edit([{'id': 'neo-c', 'before': new, 'after': None}], [
            {'source': 'neo-a', 'target': 'neo-c', 'relation': '包含', 'created': False},
            {'source': 'neo-c', 'target': 'neo-b', 'relation': '相似', 'created': False},
        ]))
        self.assertEqual(self.compare(self.first, third).json['total'], 0)
        data = self.compare(self.first, second).json
        self.assertEqual(data['counts']['relationship']['added'], 2)
        deleted = self.compare(third, second, kind='relationship', type='相似', action='deleted', query='二号').json
        self.assertEqual((deleted['total'], deleted['filtered']), (3, 1))
        self.assertEqual((deleted['rows'][0]['source'], deleted['rows'][0]['target']), ('三号', '二号'))
        self.assertEqual(deleted['counts']['node']['deleted'], 1)

    def test_renames_and_relationship_property_changes_are_net_and_typed(self):
        rename = node('a', '一号新', **{'属性.温度': 10})
        edge = {'source_entity_id': 'b', 'target_entity_id': 'a', 'relation_name': '控制'}
        second = self.append({
            'entity_changes': [{'entity_id': 'a', 'before': self.a, 'after': rename},
                               {'entity_id': 'b', 'before': self.b, 'after': node('b', '二号', source_file='a.csv')}],
            'relationship_changes': [
                {**edge, 'before': {'properties': {'启用': v}}, 'after': {'properties': {'启用': w}}}
                for v, w in [(True, 3), (3, 1)]
            ],
        })
        result = self.compare(self.first, second, query='启用').json
        self.assertEqual(result['total'], 2)
        self.assertEqual(result['filtered'], 1)
        row = result['rows'][0]
        self.assertEqual((row['action'], row['source'], row['target']), ('modified', '二号', '一号新'))
        self.assertIs(row['fields'][0]['before'], True)
        self.assertIs(type(row['fields'][0]['after']), int)

    def test_page_after_filter_and_history_replacement(self):
        last = self.append(edit([{'id': str(i), 'before': None, 'after': node(str(i), f'设备{i}')}
                                 for i in range(46)]))
        result = self.compare(last, self.first, kind='node', action='added', page=3).json
        self.assertEqual((result['filtered'], result['page'], len(result['rows'])), (46, 3, 6))
        filtered = self.compare(last, self.first, query='设备4', page=3).json
        self.assertEqual((filtered['page'], filtered['filtered']), (1, 7))
        save_cloned_history(self.path, [self.first])
        self.assertEqual(self.compare(last, self.first).status_code, 409)

    def test_cloned_history_preserves_link_names_and_does_not_edit_original(self):
        self.first['write_summary']['entity_element_ids'] = {'a': 'neo-a', 'b': 'neo-b'}
        last = self.append({'link_relationship_changes': [{
            'relation_name': '相似', 'source_element_id': 'neo-b', 'target_element_id': 'neo-a',
            'created': True, 'before': None, 'after': {'properties': {'similarity_score': 0.9}},
        }]})
        identities = {'neo-a': 'copy-a', 'neo-b': 'copy-b'}
        save_cloned_history(self.path, [remap_version_nodes(r, identities) for r in (self.first, last)])
        row = self.compare(self.first, last).json['rows'][0]
        self.assertEqual((row['source'], row['target']), ('二号', '一号'))
        self.assertEqual(self.first['write_summary']['entity_element_ids']['a'], 'neo-a')
        self.assertEqual(last['write_summary']['link_relationship_changes'][0]['target_element_id'], 'neo-a')

    def test_reversing_an_edge_is_a_deletion_and_an_addition(self):
        last = self.append(edit(edges=[
            {'source': 'neo-a', 'target': 'neo-b', 'relation': '关联', 'created': False},
            {'source': 'neo-b', 'target': 'neo-a', 'relation': '关联', 'created': True},
        ]))
        rows = self.compare(self.first, last).json['rows']
        self.assertEqual({(r['source'], r['target'], r['action']) for r in rows},
                         {('一号', '二号', 'deleted'), ('二号', '一号', 'added')})
        self.assertEqual(self.compare(self.first, last, query='source').json['filtered'], 0)

    def test_invalid_request_permissions_and_incomplete_old_versions(self):
        last = self.append({'created_nodes': 3})
        result = self.compare(self.first, last)
        self.assertEqual(result.json['incompleteVersions'], ['V2'])
        for ids in [[], ['one'], ['one', 'one'], [1, 2], ['1', '2', '3', '4']]:
            self.assertEqual(self.compare(versionIds=ids).status_code, 400)
        for invalid in [{'page': -1}, {'pair': 1}, {'kind': 'unknown'}, {'query': 3}]:
            self.assertEqual(self.compare(self.first, last, **invalid).status_code, 400)
        self.assertEqual(self.compare(last, {'version_id': 'another-graph'}).status_code, 409)
        self.user.return_value = {'role': 'viewer'}
        self.assertEqual(self.compare(self.first, last).status_code, 403)
        self.user.return_value = None
        self.assertEqual(self.compare(self.first, last).status_code, 401)
