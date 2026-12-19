import assert from 'node:assert/strict';
import test from 'node:test';

test('history uses graph version labels and keeps upload names out of the page and rollback prompt', async () => {
  let prompt;
  globalThis.window = { confirm(message) { prompt = message; return false; } };
  globalThis.localStorage = { getItem: () => 'sample' };
  const graph = { database: 'sample', name: '样例', versionLabel: 'V2' };
  const versions = [
    { versionId: 'new', versionLabel: 'V2', title: '修改节点 · 甲', sourceType: 'manual',
      changes: { fields: [{ node: '甲', field: '备注', before: '<旧>', after: '新版' }], relationships: [] } },
    { versionId: 'old', versionLabel: 'V1', title: '图谱构建', sourceType: 'table', fileName: '测试.csv' },
  ];
  globalThis.fetch = async (path) => Response.json(path === '/api/graphs'
    ? { graphs: [graph] }
    : { graphDatabase: 'sample', versions, total: 2 });
  const { createApp } = await import('../public/kg-workbench/src/app.js');
  const button = { dataset: { kgRollbackVersion: 'old' }, addEventListener(_, fn) { this.click = fn; } };
  const root = {
    querySelector: () => null,
    querySelectorAll: selector => selector === '[data-kg-rollback-version]' ? [button] : [],
  };
  createApp(root, { currentPage: 'versions', embedded: true });
  await new Promise(resolve => setImmediate(resolve));
  assert.match(root.innerHTML, /V2<\/span> 修改节点 · 甲/);
  assert.match(root.innerHTML, /V1<\/span> 图谱构建/);
  assert.match(root.innerHTML, /&lt;旧&gt; → 新版/);
  assert.ok(!root.innerHTML.includes('测试.csv'));
  button.click();
  assert.match(prompt, /恢复到 V1/);
  assert.ok(!prompt.includes('测试.csv'));
});
