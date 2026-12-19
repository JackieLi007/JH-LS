import assert from 'node:assert/strict'
import test from 'node:test'
import { bindVersionComparison, comparisonRows } from '../public/kg-workbench/src/lib/versionCompare.js'

test('version selection survives loading more records, caps at three and clears', () => {
  const versions = [12, 10, 5, 3].map(n => ({ versionId: String(n), versionLabel: 'V' + n }))
  const history = { versions, compareIds: ['12'], total: 12 }
  function control(id) {
    return { dataset: { compareId: id }, addEventListener(name, fn) { this[name] = fn } }
  }
  const boxes = versions.map(row => control(row.versionId))
  const controls = { '#compare-versions': control(), '#clear-comparison': control(), '#compare-selection': {} }
  bindVersionComparison({ querySelector: key => controls[key], querySelectorAll: () => boxes }, history, {}, null, false)
  assert.equal(boxes[0].checked, true)
  assert.equal(controls['#compare-versions'].disabled, true)
  boxes[3].checked = true
  boxes[3].change()
  assert.equal(controls['#compare-versions'].disabled, false)
  boxes[1].checked = true
  boxes[1].change()
  assert.equal(boxes[2].disabled, true)
  assert.match(controls['#compare-selection'].textContent, /V3、V10、V12/)
  boxes[1].checked = false
  boxes[1].change()
  assert.equal(boxes[2].disabled, false)
  controls['#clear-comparison'].click()
  assert.deepEqual(history.compareIds, [])
  assert.ok(boxes.every(box => !box.checked))
})

test('version comparison escapes identifiers and renders direction and typed field changes', () => {
  const html = comparisonRows([
    { kind: 'relationship', action: 'deleted', source: '<script>', target: '负载', type: '控制', fields: [] },
    { kind: 'node', action: 'modified', type: '组件', id: '"<img>', name: '传感器', fields: [
      { field: '启用', before: true, after: false }, { field: '量程', before: 1, after: 0 },
      { field: '描述', before: '旧值', after: '<svg>' },
    ] },
  ])
  assert.doesNotMatch(html, /<script>|<svg>|<img>/)
  assert.match(html, /删除/)
  assert.match(html, /&lt;script&gt;.*→.*负载/)
  assert.match(html, /<del>true<\/del> → <ins>false<\/ins>/)
  assert.match(html, /<ins>0<\/ins>/)
  assert.match(html, /另有 2 个字段/)
})
