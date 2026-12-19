import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import ts from 'typescript'

const source = readFileSync(new URL('../src/components/faultOntology.ts', import.meta.url), 'utf8')
const compiled = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext },
})
const {
  builderOntologyNodeSpecs: specs, builderOntologyEdgeSpecs: edges,
  faultOntologyNodes, faultOntologyLink, straightGraphLink,
} = await import(`data:text/javascript,${encodeURIComponent(compiled.outputText)}`)

test('the saved ontology gets the same positions, colors and categories in any order', () => {
  const types = specs.map(({ id, name }) => ({ id, name }))
  const display = faultOntologyNodes(specs, '')
  assert.equal(display.length, 21)
  assert.deepEqual(faultOntologyNodes(types.reverse(), '').reverse(), display)
  for (const [i, node] of display.entries()) {
    const { x, y, group } = specs[i]
    assert.deepEqual([node.x, node.y, node.level], [x, y, group])
    for (const other of display.slice(i + 1)) {
      assert.ok(Math.hypot(node.x - other.x, node.y - other.y) > node.r + other.r)
    }
  }
  assert.equal(display.find(node => node.id === 'machine-fault').fill, '#5579d6')
  assert.equal(display.find(node => node.id === 'phen-top').fill, '#37b8b4')
})

test('edits and filtering keep real IDs and do not restore absent types or reuse occupied positions', () => {
  const types = [
    { id: 'machine-main', name: '重命名单机' },
    { id: 'new-id', name: '单机' },
    { id: 'new-type', name: '新增类型' },
  ]
  const nodes = faultOntologyNodes(types, 'machine-main')
  assert.deepEqual(nodes.map(({ id, name }) => ({ id, name })), types)
  assert.equal(nodes[0].level, '实体对象')
  assert.equal(nodes[0].r, faultOntologyNodes(types, '')[0].r + 8)
  assert.notEqual(nodes[1].y, nodes[0].y)
  assert.deepEqual(faultOntologyNodes(types.slice(1), '', types.map(n => n.id)), nodes.slice(1))
  const [imported] = faultOntologyNodes([{ id: 'imported', name: '单机' }], '')
  assert.equal(imported.id, 'imported')
  assert.deepEqual([imported.x, imported.y], [nodes[0].x, nodes[0].y])
})

test('all template labels are outside nodes while arrow paths stay fixed', () => {
  const nodes = new Map(faultOntologyNodes(specs, '').map(node => [node.id, node]))
  assert.equal(edges.length, 23)
  for (const { from, to, label } of edges) {
    const source = nodes.get(from)
    const target = nodes.get(to)
    const link = faultOntologyLink(source, target, label, nodes)
    assert.equal(link.path, straightGraphLink(source, target).path)
    for (const node of nodes.values()) {
      const dx = Math.max(0, Math.abs(link.labelX - node.x) - label.length * 9)
      const dy = Math.max(0, Math.abs(link.labelY - 7 - node.y) - 12)
      assert.ok(Math.hypot(dx, dy) > node.r, `${from} → ${to}: ${label} under ${node.name}`)
    }
  }
})
