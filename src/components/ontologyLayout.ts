import type { OntologyRelationType } from '@/api/ontologies'

export type Point = { x: number; y: number }

type LayoutNode = { id: string; radius: number }
type Body = LayoutNode & Point & { vx: number; vy: number; neighbors: Set<Body> }
type Link = [source: Body, target: Body]
type Branch = { body: Body; children: Branch[]; depth: number; size: number; start: number; span: number }

const goldenAngle = Math.PI * (3 - Math.sqrt(5))

function seedPositions(bodies: Body[]) {
  const visited = new Set<Body>()
  let componentIndex = 0
  let mainDepth = 0
  for (const start of [...bodies].sort((left, right) => right.neighbors.size - left.neighbors.size)) {
    if (visited.has(start)) continue
    const root: Branch = { body: start, children: [], depth: 0, size: 1, start: -Math.PI, span: 2 * Math.PI }
    const branches = [root]
    visited.add(start)
    for (const branch of branches) {
      for (const neighbor of branch.body.neighbors) {
        if (visited.has(neighbor)) continue
        visited.add(neighbor)
        const child = { body: neighbor, children: [], depth: branch.depth + 1, size: 1, start: 0, span: 0 }
        branch.children.push(child)
        branches.push(child)
      }
    }
    for (const branch of [...branches].reverse()) {
      branch.size += branch.children.reduce((total, child) => total + child.size, 0)
    }
    const componentAngle = componentIndex * goldenAngle
    const componentDistance = componentIndex ? 160 * (mainDepth + Math.sqrt(componentIndex)) : 0
    const centerX = Math.cos(componentAngle) * componentDistance
    const centerY = Math.sin(componentAngle) * componentDistance
    const spacing = Math.max(200, root.children.length * 24)
    for (const branch of branches) {
      const angle = branch.start + branch.span / 2
      const distance = spacing * branch.depth
      branch.body.x = centerX + Math.cos(angle) * distance
      branch.body.y = centerY + Math.sin(angle) * distance
      const total = branch.children.reduce((sum, child) => sum + Math.sqrt(child.size), 0)
      let startAngle = branch.start
      for (const child of branch.children) {
        child.start = startAngle
        child.span = branch.span * Math.sqrt(child.size) / total
        startAngle += child.span
      }
    }
    if (componentIndex === 0) mainDepth = branches[branches.length - 1]?.depth ?? 0
    componentIndex++
  }
}

function clearLinkPaths(bodies: Body[], links: Link[]) {
  for (const [source, target] of links) {
    const dx = target.x - source.x
    const dy = target.y - source.y
    const lengthSquared = dx * dx + dy * dy
    if (lengthSquared < 1) continue
    for (const body of bodies) {
      if (body === source || body === target) continue
      const fromX = body.x - source.x
      const fromY = body.y - source.y
      const fraction = (fromX * dx + fromY * dy) / lengthSquared
      if (fraction <= 0 || fraction >= 1) continue
      const awayX = fromX - fraction * dx
      const awayY = fromY - fraction * dy
      const distance = Math.hypot(awayX, awayY)
      const clearance = body.radius + 22
      if (distance >= clearance) continue
      const force = (clearance - distance) * 0.39
      const length = Math.sqrt(lengthSquared)
      const pushX = force * (distance > 0.01 ? awayX / distance : -dy / length)
      const pushY = force * (distance > 0.01 ? awayY / distance : dx / length)
      body.vx += pushX
      body.vy += pushY
      source.vx -= pushX * (1 - fraction) * 0.25
      source.vy -= pushY * (1 - fraction) * 0.25
      target.vx -= pushX * fraction * 0.25
      target.vy -= pushY * fraction * 0.25
    }
  }
}

export function layoutOntology(
  nodes: LayoutNode[],
  relations: Pick<OntologyRelationType, 'sourceType' | 'targetType'>[],
): Map<string, Point> {
  const bodies: Body[] = nodes.map((node) => ({
    ...node, x: 0, y: 0, vx: 0, vy: 0, neighbors: new Set(),
  }))
  const byId = new Map(bodies.map((body) => [body.id, body]))
  const links: Link[] = []
  for (const relation of relations) {
    const source = byId.get(relation.sourceType)
    const target = byId.get(relation.targetType)
    if (!source || !target || source === target || source.neighbors.has(target)) continue
    source.neighbors.add(target)
    target.neighbors.add(source)
    links.push([source, target])
  }

  // Give every connected component its own radial seed before relaxing its links.
  seedPositions(bodies)
  // Linked nodes pull together while every pair repels, with extra clearance around each circle.
  const count = bodies.length
  const pairCount = count * (count + links.length)
  const iterations = Math.min(180, Math.floor(1_600_000 / Math.max(pairCount, 1)))
  for (let step = 0; step < iterations; step++) {
    const cooling = 1 - (step / iterations) * 0.8
    for (const [index, first] of bodies.entries()) {
      for (let next = index + 1; next < count; next++) {
        const second = bodies[next]!
        const dx = second.x - first.x
        const dy = second.y - first.y
        const distance = Math.max(Math.hypot(dx, dy), 1)
        const radii = first.radius + second.radius
        const repel = 118000 / (distance * distance + 1800) + Math.max(0, radii + 24 - distance) * 0.58
        const pull = first.neighbors.has(second) ? (distance - radii - 102) * 0.075 : 0
        const force = (pull - repel) / distance
        first.vx += dx * force
        first.vy += dy * force
        second.vx -= dx * force
        second.vy -= dy * force
      }
    }
    clearLinkPaths(bodies, links)
    for (const body of bodies) {
      body.vx = (body.vx - body.x * 0.008) * 0.64
      body.vy = (body.vy - body.y * 0.021) * 0.64
      const speed = Math.hypot(body.vx, body.vy)
      const movement = Math.min(1, 38 / Math.max(speed, 1)) * cooling
      body.x += body.vx * movement
      body.y += body.vy * movement
    }
  }
  return new Map(bodies.map(({ id, x, y }) => [id, { x, y }]))
}
