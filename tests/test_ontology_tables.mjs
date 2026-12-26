import assert from 'node:assert/strict';
import { nodeSlots, refreshBindings, confirmationPayload, mappingMarkup, accuracyMarkup } from '../public/kg-workbench/src/lib/ontologyTables.js';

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
const scored = (actual, matched, more = {}) => ({
  ...preview, fileName: '<样例>.csv',
  extractionResult: {
    kgBuild: {status:'ok'},
    extractionMetrics: {status:'ok', expected:actual, actual, matched, missing:actual-matched, extra:actual-matched, ...more},
  },
});
const completed = mappingMarkup([scored(4, 3)], {completed:true});
assert.match(completed, /本次抽取准确率/);
assert.match(completed, /75\.00%/);
assert.match(completed, /遗漏 <b>1<\/b>/);
assert.equal(accuracyMarkup([preview]), '');
assert.equal(accuracyMarkup([{...scored(3,2),settingsDirty:true}]), '');
assert.match(accuracyMarkup([scored(0,0)]), /未计算/);
assert.match(accuracyMarkup([scored(0,0,{status:'no_relations'})]), /仅抽取节点/);
assert.match(accuracyMarkup([scored(0,0,{status:'unavailable'})]), /准确率不可用/);
assert.match(accuracyMarkup([scored(1,0,{status:'review',reviewRows:1})]), /需人工复核/);
const batch = accuracyMarkup([scored(1,0),scored(9,9)]);
assert.match(batch, /90\.00%/);
assert.match(batch, /&lt;样例&gt;/);
assert.match(accuracyMarkup([scored(1,1),preview]), /已核对 1 \/ 2/);
const subset = scored(1, 1);
subset.extractionResult.ontology = { relationTypes: [{}, {}] };
subset.extractionResult.relationMappings = [{}];
assert.match(accuracyMarkup([subset]), /已启用 1 \/ 2 项本体关系/);
assert.match(accuracyMarkup([subset]), /未启用的关系不参与评分/);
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

const sampled = (matched, expected, status = 'ok') => {
  const p = scored(10,10);
  p.extractionResult.kgBuild.sampleMetrics = {
    status, rowNumbers: [2, 5], matched, expected, sourceMismatches: 1,
    missingExamples: [{ rows:[2], subject:'<设备>', predicate:'发生', object:'短路' }],
  };
  return p;
};
const sampleCard = accuracyMarkup([sampled(2,3)]);
assert.match(sampleCard, /入库抽样召回率/);
assert.match(sampleCard, /66\.67%/);
assert.match(sampleCard, /原表行号　2、5/);
assert.match(sampleCard, /&lt;设备&gt; → 发生 → 短路/);
assert.match(sampleCard, /来源行号不完整/);
assert.match(accuracyMarkup([sampled(2,3), sampled(0,1)]), /50\.00%/);
assert.match(accuracyMarkup([sampled(0,0,'empty')]), /样本没有预期三元组/);
assert.match(accuracyMarkup([sampled(0,2,'unavailable')]), /已入库，Neo4j 抽样核验失败/);
assert.match(accuracyMarkup([sampled(1,2),preview]), /已核验文件的入库召回率/);
console.log('Neo4j sample recall UI passed.');
