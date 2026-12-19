import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import ts from 'typescript'

const source = readFileSync(new URL('../src/components/ontologyGraphLayout.ts', import.meta.url), 'utf8')
const compiled = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } })
const { ontologyGraphPositions, routeOntologyGraphEdges } = await import(`data:text/javascript,${encodeURIComponent(compiled.outputText)}`)

function assertLabelsDoNotOverlap(routes) {
  for (const [i, label] of routes.entries()) {
    for (const other of routes.slice(i + 1)) {
      const separateX = Math.abs(label.labelX - other.labelX) >= (label.labelWidth + other.labelWidth) / 2
      const separateY = Math.abs(label.labelY - other.labelY) >= (label.labelHeight + other.labelHeight) / 2
      assert.ok(separateX || separateY, `${label.labelText} overlaps ${other.labelText}`)
    }
  }
}

test('topology layout keeps nodes apart even when all initial coordinates are the same', () => {
  const nodes = 'abcdef'.split('').map((id) => ({ id, x: 0, y: 0, r: 50 }))
  const edges = ['b', 'c', 'd'].map((to) => ({ from: 'a', to }))
  const positions = ontologyGraphPositions(nodes, edges, 'a', 920, 580)
  assert.deepEqual(positions, ontologyGraphPositions(nodes, edges, 'a', 920, 580))
  assert.equal(new Set(Array.from(positions.values(), ({ y }) => y)).size, nodes.length)
  for (const [i, node] of nodes.entries()) {
    const point = positions.get(node.id)
    for (const other of nodes.slice(i + 1)) {
      const next = positions.get(other.id)
      assert.ok(Math.hypot(point.x - next.x, point.y - next.y) >= node.r + other.r + 21)
    }
  }
})

test('all parallel, reverse and self-relations receive separate visible routes and labels', () => {
  const nodes = new Map(['a', 'b', 'c'].map((id, index) => [id, { id, x: 160 + 240 * index, y: 260, r: 50 }]))
  const edges = [
    { from: 'a', to: 'c', labelText: '关联' },
    { from: 'a', to: 'c', labelText: '相似' },
    { from: 'c', to: 'a', labelText: '反向' },
    { from: 'b', to: 'b', labelText: '依赖自身' },
  ]
  const routes = routeOntologyGraphEdges(edges, nodes, 800, 600)
  assert.deepEqual(routes.map((edge) => edge.labelText), edges.map((edge) => edge.labelText))
  assert.equal(new Set(routes.map((edge) => edge.key)).size, edges.length)
  assert.equal(new Set(routes.map((edge) => edge.path)).size, edges.length)
  assert.equal(routes.at(-1).path.match(/ L /g).length, 3)
  const [forward, parallel, reverse] = routes.slice(0, 3).map(({ path }) => {
    assert.equal(path.match(/ L /g).length, 1)
    const [x1, y1, x2, y2] = path.split(/\s+/).filter((token) => !/^[ML]$/.test(token)).map(Number)
    assert.ok(Math.abs(y1 - y2) < 0.001)
    return { x1, x2, y: Math.round(y1) }
  })
  assert.ok(forward.x1 < forward.x2 && parallel.x1 < parallel.x2 && reverse.x1 > reverse.x2)
  assert.equal(new Set([forward.y, parallel.y, reverse.y]).size, 3)
  assertLabelsDoNotOverlap(routes)
})

test('a straight route can shift sideways to clear a nearby node', () => {
  const nodes = new Map(['a', 'b', 'c'].map((id, index) => [id, { id, x: 160 + 240 * index, y: id === 'b' ? 220 : 260, r: 50 }]))
  const [route] = routeOntologyGraphEdges([{ from: 'a', to: 'c', labelText: '关联' }], nodes, 920, 580)
  const [, , startY, , , endY] = route.path.split(/\s+/).map(Number)
  assert.ok(startY > 280)
  assert.ok(Math.abs(startY - endY) < 0.001)
})

test('dense relationships can place displaced labels with a leader to the line', () => {
  const nodes = '01234567'.split('').map((id) => ({ id, x: 0, y: 0, r: 50 }))
  const edges = nodes.flatMap((source) => nodes.filter((target) => source !== target).map((target) => ({
    from: source.id, to: target.id, labelText: `关联${source.id}到${target.id}`,
  })))
  const positions = ontologyGraphPositions(nodes, edges, '', 920, 580)
  const circles = nodes.map((node) => ({ ...node, ...positions.get(node.id) }))
  const width = Math.max(920, ...circles.map((node) => node.x + node.r + 140))
  const height = Math.max(580, ...circles.map((node) => node.y + node.r + 140))
  const routes = routeOntologyGraphEdges(edges, new Map(circles.map((node) => [node.id, node])), width, height)
  assert.equal(routes.length, 56)
  assert.ok(routes.some((edge) => edge.labelLeader))
  assertLabelsDoNotOverlap(routes)
})

test('long relationship names wrap without losing characters', () => {
  const nodes = new Map([['a', { id: 'a', x: 460, y: 290, r: 50 }]])
  const labelText = '这是一种长关系类型'.repeat(13)
  const [route] = routeOntologyGraphEdges([{ from: 'a', to: 'a', labelText }], nodes, 920, 580)
  assert.ok(route.labelLines.length > 1)
  assert.equal(route.labelLines.join(''), labelText)
  assert.ok(route.labelX + route.labelWidth / 2 < 920 && route.labelY - route.labelHeight / 2 > 0)
})
