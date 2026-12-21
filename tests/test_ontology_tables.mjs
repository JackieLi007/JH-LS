import assert from 'node:assert/strict';
import { nodeSlots, refreshBindings, confirmationPayload, mappingMarkup } from '../public/kg-workbench/src/lib/ontologyTables.js';

const preview = {
  fileName: '示例.csv', rowCount: 2, sheet: '', sheets: [], headerRow: 1, headerDepth: 1,
  ontology: { name: '设备本体', version: 1,
    nodeTypes: [{ id: 'part', name: '组件' }, { id: 'fault', name: '组件级故障模式' }],
    relationTypes: [{ id: 'has-fault', name: '存在故障', sourceType: 'part', targetType: 'fault' }] },
  targets: [{ key: 'node:part', kind: 'node', nodeTypeId: 'part', label: '组件' },
    { key: 'node:fault', kind: 'node', nodeTypeId: 'fault', label: '组件级故障模式' },
    { key: 'attr:voltage', kind: 'attribute', nodeTypeId: 'part', label: '组件 · 额定电压' }],
  headers: [
    { columnId: 'c0', columnIndex: 0, header: '组件', samples: ['<script>alert(1)</script>'], targetKey: 'node:part', mode: 'value' },
    { columnId: 'c1', columnIndex: 1, header: '组件故障模式', samples: ['短路'], targetKey: 'node:fault', mode: 'value' },
    { columnId: 'c2', columnIndex: 2, header: '额定电压', samples: ['24'], targetKey: 'attr:voltage', mode: 'value' },
  ],
};

refreshBindings(preview);
assert.equal(preview.headers[2].ownerColumnId, 'c0');
assert.deepEqual(confirmationPayload(preview).relationMappings,
  [{ relationId: 'has-fault', sourceColumnId: 'c0', targetColumnId: 'c1' }]);
assert.ok(!mappingMarkup([preview]).includes('<script>'));
const busy = mappingMarkup([preview], { disabled: true, progress: { step: '<文件> · 正在更新检索索引…', percent: 72 } });
assert.match(busy, /id="extraction-step" role="status">&lt;文件&gt; · 正在更新检索索引…/);
assert.ok(busy.indexOf('extraction-step') < busy.indexOf('table-confirm-extract'));
assert.match(busy, /<progress [^>]*value="72"/);
assert.doesNotMatch(busy, /确认后入图/);
preview.headers.push({ ...preview.headers[0], columnId: 'c3', columnIndex: 3 });
preview.bindings = [];
refreshBindings(preview);
assert.equal(preview.bindings[0].sourceColumnId, '');
assert.throws(() => confirmationPayload(preview), /所属节点列|起终点/);
preview.headers.pop();
refreshBindings(preview);
preview.headers[1].mode = 'pair';
preview.headers[1].ownerTypeId = 'part';
assert.ok(nodeSlots(preview).some((slot) => slot.id === 'c1:owner' && slot.typeId === 'part'));
preview.headers[1].ownerTypeId = 'fault';
assert.throws(() => confirmationPayload(preview), /不同的拆分对象类型/);
console.log('Ontology table UI: mapping, ambiguity, attribute ownership, splitting and escaping passed.');
