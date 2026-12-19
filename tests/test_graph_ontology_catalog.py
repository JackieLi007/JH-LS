from __future__ import annotations

import unittest
from unittest.mock import patch

from backend.ontology_attributes import attribute_patch, stored_attribute_property_key
from backend.graph_ontology_service import (
    LEGACY_ONTOLOGY_NAME,
    graph_node_attribute_definitions,
    graph_node_ontology_type,
    graph_ontology_catalog,
)


class GraphOntologyCatalogTest(unittest.TestCase):
    def test_untagged_old_graph_uses_builtin_ontology(self) -> None:
        builtin = {
            'id': 'builtin', 'name': LEGACY_ONTOLOGY_NAME, 'version': 1,
            'nodeTypes': [{'id': 'component-main', 'name': '零部组件'}],
            'relationTypes': [],
        }
        old_node = {'id': 'component', 'label': 'Component', 'level': '组件', 'name': '阀芯'}
        with patch('backend.graph_ontology_service._saved_definitions', return_value=[builtin]):
            definitions, mode = graph_ontology_catalog({'nodes': [old_node], 'edges': []}, [])

        self.assertEqual(mode, 'legacy')
        self.assertEqual(definitions, [builtin])
        self.assertEqual(graph_node_ontology_type(old_node, definitions), ('builtin', 'component-main'))

    def test_graph_uses_import_snapshot_with_defined_but_empty_type(self) -> None:
        imported = {
            'id': 'custom', 'name': '产品检测本体', 'version': 2,
            'nodeTypes': [{'id': 'product', 'name': '产品'}, {'id': 'test', 'name': '检测'}],
            'relationTypes': [{'id': 'applies', 'name': '适用于', 'sourceType': 'test', 'targetType': 'product'}],
        }
        node = {
            'id': 'product-node', 'label': '旧产品标签', 'level': '旧产品标签',
            'name': '产品甲', 'ontologyId': 'custom', 'ontologyVersion': 2, 'ontologyTypeId': 'product',
        }
        history = [{'payload': {'ontology': imported}}]
        with patch('backend.graph_ontology_service.load_ontology', side_effect=AssertionError('loaded edited ontology')):
            definitions, mode = graph_ontology_catalog({'nodes': [node], 'edges': []}, history)

        self.assertEqual(mode, 'defined')
        self.assertEqual(definitions, [imported])
        self.assertEqual(graph_node_ontology_type(node, definitions), ('custom', 'product'))

    def test_attribute_definitions_use_the_nodes_exact_import_snapshot(self) -> None:
        original = [{'name': '额定值', 'type': '小数'}]
        def snapshot(version, attributes):
            return {'payload': {'ontology': {'id': 'custom', 'version': version, 'nodeTypes': [
                {'id': 'product', 'name': '产品', 'attributes': attributes},
            ]}}}

        node = {'ontologyId': 'custom', 'ontologyVersion': 2, 'ontologyTypeId': 'product'}
        history = [snapshot(2, original), snapshot(3, [{'name': '精度', 'type': '整数'}])]
        with patch('backend.graph_ontology_service.load_ontology', side_effect=AssertionError('loaded current ontology')):
            self.assertEqual(graph_node_attribute_definitions(node, history), original)

    def test_attribute_patch_validates_types_and_protects_graph_identity_keys(self) -> None:
        definitions = [{'name': name, 'type': kind} for name, kind in (
            ('name', '文本'), ('属性.name', '文本'), ('数量', '整数'), ('启用', '布尔'), ('备注', '文本'),
        )]
        changes = {'name': '属性中的名称', '属性.name': '另一个名称', '数量': '9223372036854775807', '启用': False, '备注': None}
        self.assertEqual(attribute_patch(changes, definitions, {}), {
            '属性.name': '属性中的名称', '属性.属性.name': '另一个名称', '数量': 9223372036854775807, '启用': False, '备注': None,
        })
        for invalid in ({'owner': '修改内部字段'}, {'数量': '9223372036854775808'}, {'启用': '无效'}, {'备注': ['无效']}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                attribute_patch(invalid, definitions, {})

    def test_old_table_value_can_be_edited_and_cleared_without_reviving_the_old_key(self) -> None:
        definitions = [{'name': 'updated_at', 'type': '文本'}]
        properties = {'source_type': 'table', 'ontology_type_id': 'product', 'updated_at': '旧属性值'}
        self.assertEqual(stored_attribute_property_key('updated_at', properties, definitions), 'updated_at')
        self.assertEqual(attribute_patch({'updated_at': None}, definitions, properties), {'属性.updated_at': None, 'updated_at': None})


if __name__ == '__main__':
    unittest.main()
