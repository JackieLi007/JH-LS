"""Shared Neo4j property names and value types for ontology attributes."""

import math


_ORIGINAL_GRAPH_FIELDS = {
    'id', 'name', 'searchText', 'source_file', 'source_type', 'source_rows', 'source_sheet', 'owner',
    'ontology_id', 'ontology_version', 'ontology_type_id',
}
_GRAPH_FIELDS = _ORIGINAL_GRAPH_FIELDS | {'created_from', 'generated_from', 'created_at', 'updated_at', 'key', 'value_list'}


def attribute_property_key(name):
    return '属性.' + name if name in _GRAPH_FIELDS or name.startswith('属性.') else name


def stored_attribute_property_key(name, properties, definitions):
    key = attribute_property_key(name)
    if key in properties or not properties.get('ontology_type_id') or properties.get('source_type') != 'table':
        return key
    legacy_key = '属性.' + name if name in _ORIGINAL_GRAPH_FIELDS else name
    if (
        legacy_key != key and type(properties.get(legacy_key)) in {str, int, float, bool}
        and not any(item['name'] != name and attribute_property_key(item['name']) == legacy_key for item in definitions)
    ):
        return legacy_key
    return key


def attribute_value_kind(kind):
    kind = kind.strip().casefold()
    if kind in {'整数', 'int', 'integer'}:
        return 'integer'
    if kind in {'小数', '浮点数', '数字', 'float', 'number'}:
        return 'number'
    if kind in {'布尔', '布尔值', 'boolean', 'bool'}:
        return 'boolean'
    return 'text'


def convert_attribute_value(value, kind):
    kind = attribute_value_kind(kind)
    if kind == 'integer':
        number = int(value)
        if not -(2**63) <= number < 2**63:
            raise ValueError('超出整数范围')
        return number
    if kind == 'number':
        number = float(value)
        if not math.isfinite(number):
            raise ValueError('不是有限数值')
        return number
    if kind == 'boolean':
        normalized = value.casefold()
        if normalized not in {'true', 'false', '是', '否', '1', '0'}:
            raise ValueError('不是布尔值')
        return normalized in {'true', '是', '1'}
    return value


def attribute_patch(values, definitions, properties):
    if not isinstance(values, dict):
        raise ValueError('属性值必须按属性名称提交。')
    allowed = {definition['name']: definition['type'] for definition in definitions}
    patch = {}
    for name, value in values.items():
        if name not in allowed:
            raise ValueError(f'当前节点的本体未定义属性“{name}”。')
        kind = allowed[name]
        if value is not None and not isinstance(value, (str, int, float, bool)):
            raise ValueError(f'属性“{name}”的值必须符合本体定义的类型：{kind}。')
        text = '' if value is None else str(value).strip()
        try:
            key = attribute_property_key(name)
            patch[key] = convert_attribute_value(text, kind) if text else None
            stored_key = stored_attribute_property_key(name, properties, definitions)
            if stored_key != key:
                patch[stored_key] = None
        except ValueError as exc:
            raise ValueError(f'属性“{name}”的值必须符合本体定义的类型：{kind}。') from exc
    return patch
