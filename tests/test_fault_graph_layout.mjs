import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import ts from 'typescript'

const source = readFileSync(new URL('../src/components/graphNodeSpacing.ts', import.meta.url), 'utf8')
const compiled = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } })
const { canPlaceGraphNode, separateGraphNodes } = await import(`data:text/javascript,${encodeURIComponent(compiled.outputText)}`)

test('dense fault branches keep the selected node fixed and separate all circles', () => {
  const nodes = Array.from({ length: 37 }, (_, i) => ({
    id: String(i), x: 460, y: 280, r: i === 0 ? 62 : i % 2 ? 54 : 46,
  }))
  const placed = separateGraphNodes(nodes)
  assert.deepEqual(placed[0], nodes[0])
  assert.deepEqual(placed.map(node => node.id), nodes.map(node => node.id))
  for (const [i, node] of placed.entries()) {
    for (const other of placed.slice(i + 1)) {
      assert.ok(Math.hypot(node.x - other.x, node.y - other.y) >= node.r + other.r + 24)
    }
  }
})

test('dragging a fault node skips itself and cannot overlap another node', () => {
  const focus = { x: 160, y: 120, r: 62 }
  const cause = { x: 400, y: 120, r: 46 }
  const nodes = [focus, cause]
  assert.ok(canPlaceGraphNode(nodes, focus, 165, 121, 12))
  assert.ok(canPlaceGraphNode(nodes, focus, 280, 120, 12))
  assert.equal(canPlaceGraphNode(nodes, focus, 281, 120, 12), false)
  assert.equal(canPlaceGraphNode(nodes, focus, cause.x, cause.y, 12), false)
})
