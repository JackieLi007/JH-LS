import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from flask import Flask

from backend.ontology_routes import ontology_api


class OntologyStorageTest(unittest.TestCase):
    def setUp(self):
        self.tempdir = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {'ONTOLOGY_STORAGE_DIR': self.tempdir}))
        app = Flask(__name__)
        app.register_blueprint(ontology_api)
        self.client = app.test_client()
        self.definition = {
            'name': '设备故障本体',
            'nodeTypes': [
                {'id': 'unit', 'name': '电气设备', 'level': 3, 'x': 46, 'y': 24},
                {'id': 'fault', 'name': '性能故障', 'order': 1},
            ],
            'relationTypes': [
                {'id': 'failure', 'name': '可能出现', 'sourceType': 'unit', 'targetType': 'fault', 'layout': {}},
            ],
        }

    def test_graph_fields_and_endpoint_validation(self):
        response = self.client.post('/api/ontologies', json=self.definition)
        self.assertEqual(response.status_code, 201)
        saved = json.loads(next(Path(self.tempdir).glob('*.json')).read_text(encoding='utf-8'))
        snapshot = saved['versions'][0]
        self.assertEqual(set(snapshot['nodeTypes'][0]), {'id', 'name'})
        self.assertEqual(set(snapshot['relationTypes'][0]), {'id', 'name', 'sourceType', 'targetType'})

        self.definition['relationTypes'][0]['targetType'] = 'unknown'
        response = self.client.put(
            f"/api/ontologies/{saved['id']}", json={**self.definition, 'expectedVersion': 1},
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.get(f"/api/ontologies/{saved['id']}").json['latestVersion'], 1)

    def test_five_snapshots_per_ontology_and_historical_edits(self):
        first = self.client.post('/api/ontologies', json=self.definition).json
        first_path = f"/api/ontologies/{first['id']}"
        second = self.client.post('/api/ontologies', json={**self.definition, 'name': '诊断本体'}).json
        self.assertEqual(self.client.post('/api/ontologies', json=self.definition).status_code, 409)

        for number in range(2, 8):
            self.definition['nodeTypes'][0]['name'] = f'电气设备 {number}'
            response = self.client.put(first_path, json={**self.definition, 'expectedVersion': number - 1})
            self.assertEqual(response.status_code, 200)
        self.assertEqual([item['number'] for item in response.json['versions']], [7, 6, 5, 4, 3])
        self.assertEqual(self.client.get(f'{first_path}?version=2').status_code, 404)
        self.assertEqual(self.client.get(f"/api/ontologies/{second['id']}").json['latestVersion'], 1)

        historical = self.client.get(f'{first_path}?version=3').json
        self.assertEqual(historical['version']['nodeTypes'][0]['name'], '电气设备 3')
        draft = {**historical['version'], 'name': historical['name']}
        self.assertEqual(self.client.put(first_path, json={**draft, 'expectedVersion': 6}).status_code, 409)
        restored = self.client.put(first_path, json={**draft, 'expectedVersion': 7})
        self.assertEqual(restored.json['version']['number'], 8)
        self.assertEqual(restored.json['version']['nodeTypes'][0]['name'], '电气设备 3')
        self.assertEqual(self.client.get(f'{first_path}?version=7').json['version']['nodeTypes'][0]['name'], '电气设备 7')

    def test_node_attributes_are_validated_and_versioned(self):
        created = self.client.post('/api/ontologies', json=self.definition).json
        path = f"/api/ontologies/{created['id']}"
        node = self.definition['nodeTypes'][0]
        node['attributes'] = [{'name': '编号 ', 'type': ' 文本'}, {'name': '额定电压', 'type': '小数'}]
        expected = [{'name': '编号', 'type': '文本'}, {'name': '额定电压', 'type': '小数'}]
        saved = self.client.put(path, json={**self.definition, 'expectedVersion': 1})
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json['version']['nodeTypes'][0]['attributes'], expected)
        self.assertNotIn('attributes', self.client.get(f'{path}?version=1').json['version']['nodeTypes'][0])

        node['attributes'].append({'name': '编号', 'type': '整数'})
        rejected = self.client.put(path, json={**self.definition, 'expectedVersion': 2})
        self.assertEqual(rejected.status_code, 400)
        node['attributes'] = [{'name': '编号', 'type': ''}]
        rejected = self.client.put(path, json={**self.definition, 'expectedVersion': 2})
        self.assertEqual(rejected.status_code, 400)

        node['attributes'] = []
        removed = self.client.put(path, json={**self.definition, 'expectedVersion': 2})
        self.assertEqual(removed.status_code, 200)
        self.assertNotIn('attributes', removed.json['version']['nodeTypes'][0])
        self.assertEqual(self.client.get(f'{path}?version=2').json['version']['nodeTypes'][0]['attributes'], expected)


if __name__ == '__main__':
    unittest.main()
