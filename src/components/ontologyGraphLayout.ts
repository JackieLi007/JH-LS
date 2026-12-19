type Point = { x: number; y: number }
type Circle = Point & { id: string; r: number }
type Link = { from: string; to: string }
type Bounds = { left: number; top: number; right: number; bottom: number }

const goldenAngle = Math.PI * (3 - Math.sqrt(5))
const canvasPadding = 110

function boundsAt(point: Point, halfWidth: number, halfHeight = halfWidth): Bounds {
  return { left: point.x - halfWidth, right: point.x + halfWidth, top: point.y - halfHeight, bottom: point.y + halfHeight }
}

function overlaps(a: Bounds, b: Bounds) {
  return a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top
}

class SpatialIndex<T> {
  private cells = new Map<string, T[]>()
  private cellSize: number

  constructor(cellSize: number) {
    this.cellSize = cellSize
  }

  private *keys(bounds: Bounds) {
    for (let y = Math.floor(bounds.top / this.cellSize); y <= Math.floor(bounds.bottom / this.cellSize); y++) {
      for (let x = Math.floor(bounds.left / this.cellSize); x <= Math.floor(bounds.right / this.cellSize); x++) {
        yield `${x},${y}`
      }
    }
  }

  add(item: T, bounds: Bounds) {
    for (const key of this.keys(bounds)) {
      const cell = this.cells.get(key)
      if (cell) cell.push(item)
      else this.cells.set(key, [item])
    }
  }

  *query(bounds: Bounds) {
    const seen = new Set<T>()
    for (const key of this.keys(bounds)) {
      for (const item of this.cells.get(key) ?? []) {
        if (seen.has(item)) continue
        seen.add(item)
        yield item
      }
    }
  }
}

function spiralPoint(index: number, spacing: number): Point {
  const angle = index * goldenAngle
  const radius = spacing * Math.sqrt(index)
  return { x: Math.cos(angle) * radius, y: Math.sin(angle) * radius }
}

function spreadComponent<T extends Circle>(nodes: T[], neighbors: Map<string, Set<string>>) {
  if (nodes.length < 2) return
  const indexes = new Map(nodes.map((node, index) => [node.id, index]))
  const springs: Array<[number, number]> = []
  for (const [index, node] of nodes.entries()) {
    for (const id of neighbors.get(node.id) ?? []) {
      const other = indexes.get(id)!
      if (index < other) springs.push([index, other])
    }
  }
  const ticks = Math.min(56, Math.max(14, Math.floor(32000 / (nodes.length + springs.length))))
  for (let tick = 0; tick < ticks; tick++) {
    const grid = new SpatialIndex<number>(220)
    const changes = nodes.map((node, index) => {
      grid.add(index, boundsAt(node, 0))
      return { x: 0, y: 0 }
    })
    const apply = (a: number, b: number, dx: number, dy: number, force: number) => {
      changes[a]!.x += dx * force
      changes[a]!.y += dy * force
      changes[b]!.x -= dx * force
      changes[b]!.y -= dy * force
    }
    for (const [index, node] of nodes.entries()) {
      for (const otherIndex of grid.query(boundsAt(node, 220))) {
        if (otherIndex <= index) continue
        const other = nodes[otherIndex]!
        const dx = node.x - other.x || 0.01
        const dy = node.y - other.y
        const distance = Math.hypot(dx, dy)
        const comfortableGap = node.r + other.r + 99
        if (distance < comfortableGap) apply(index, otherIndex, dx, dy, (comfortableGap - distance) * 0.27 / distance)
      }
    }
    for (const [a, b] of springs) {
      const source = nodes[a]!
      const target = nodes[b]!
      const dx = target.x - source.x
      const dy = target.y - source.y
      const distance = Math.hypot(dx, dy)
      const weight = Math.sqrt(Math.max(neighbors.get(source.id)!.size, neighbors.get(target.id)!.size))
      const rest = source.r + target.r + 125
      if (distance > rest) apply(a, b, dx, dy, Math.min(0.22, (distance - rest) * 0.14 / distance) / weight)
      // Leave room for a straight edge by nudging unrelated nodes off its segment.
      if (springs.length > 350 || tick % 3 !== 0 || distance < 1) continue
      const normal = { x: -dy / distance, y: dx / distance }
      for (const index of grid.query({
        left: Math.min(source.x, target.x) - 90, right: Math.max(source.x, target.x) + 90,
        top: Math.min(source.y, target.y) - 90, bottom: Math.max(source.y, target.y) + 90,
      })) {
        if (index === a || index === b) continue
        const node = nodes[index]!
        const ratio = ((node.x - source.x) * dx + (node.y - source.y) * dy) / (distance * distance)
        if (ratio < source.r / distance || ratio > 1 - target.r / distance) continue
        const offset = (node.x - source.x) * normal.x + (node.y - source.y) * normal.y
        const push = Math.max(0, node.r + 28 - Math.abs(offset)) * 0.65 * (offset < 0 ? -1 : 1)
        changes[index]!.x += normal.x * push
        changes[index]!.y += normal.y * push
      }
    }
    const maxStep = 42 * (1 - tick / ticks) + 5
    for (const [index, node] of nodes.entries()) {
      const change = changes[index]!
      const step = Math.min(1, maxStep / (Math.hypot(change.x, change.y) || 1))
      node.x += step * change.x
      node.y += step * change.y
    }
  }

  const placed = new SpatialIndex<Circle>(156)
  for (const node of nodes) {
    const origin = { x: node.x, y: node.y }
    for (let attempt = 0; ; attempt++) {
      const offset = spiralPoint(attempt, 15)
      const point = { x: origin.x + offset.x, y: origin.y + offset.y }
      const bounds = boundsAt(point, node.r + 22)
      if ([...placed.query(bounds)].some((other) => Math.hypot(point.x - other.x, point.y - other.y) < node.r + other.r + 22)) continue
      Object.assign(node, point)
      placed.add(node, boundsAt(node, node.r))
      break
    }
  }
}

export function ontologyGraphPositions<T extends Circle>(nodes: T[], edges: Link[], focusId: string, width: number, height: number) {
  const neighbors = new Map(nodes.map((node) => [node.id, new Set<string>()]))
  for (const { from, to } of edges) {
    if (from === to || !neighbors.has(from) || !neighbors.has(to)) continue
    neighbors.get(from)!.add(to)
    neighbors.get(to)!.add(from)
  }
  const byId = new Map(nodes.map((node) => [node.id, node]))
  const roots = [...nodes].sort((a, b) => Number(b.id === focusId) - Number(a.id === focusId)
    || neighbors.get(b.id)!.size - neighbors.get(a.id)!.size || a.id.localeCompare(b.id))
  const visited = new Set<string>()
  const components: T[][] = []
  for (const root of roots) {
    if (visited.has(root.id)) continue
    const queue = [root.id]
    visited.add(root.id)
    for (let i = 0; i < queue.length; i++) {
      for (const other of neighbors.get(queue[i]!)!) {
        if (visited.has(other)) continue
        visited.add(other)
        queue.push(other)
      }
    }
    const rotation = components.length % 2 ? -1 : 1
    const component = queue.map((id, index) => {
      const point = spiralPoint(index, 148)
      return { ...byId.get(id)!, x: point.x, y: point.y * rotation }
    })
    spreadComponent(component, neighbors)
    components.push(component)
  }
  if (!components.length) return new Map<string, Point>()
  components.sort((a, b) => b.length - a.length)

  const placed = new SpatialIndex<Bounds>(250)
  let spiralIndex = 0
  const extent = { left: Infinity, right: -Infinity, top: Infinity, bottom: -Infinity }
  const positions = new Map<string, Point>()
  for (const component of components) {
    const box = component.reduce((bounds, node) => ({
      left: Math.min(bounds.left, node.x - node.r), right: Math.max(bounds.right, node.x + node.r),
      top: Math.min(bounds.top, node.y - node.r), bottom: Math.max(bounds.bottom, node.y + node.r),
    }), { left: Infinity, right: -Infinity, top: Infinity, bottom: -Infinity })
    for (;;) {
      const center = spiralPoint(spiralIndex++, 150)
      const bounds = boundsAt(center, (box.right - box.left) / 2 + 32, (box.bottom - box.top) / 2 + 32)
      if ([...placed.query(bounds)].some((other) => overlaps(other, bounds))) continue
      placed.add(bounds, bounds)
      extent.left = Math.min(extent.left, bounds.left)
      extent.right = Math.max(extent.right, bounds.right)
      extent.top = Math.min(extent.top, bounds.top)
      extent.bottom = Math.max(extent.bottom, bounds.bottom)
      for (const node of component) positions.set(node.id, {
        x: center.x + node.x - (box.right + box.left) / 2,
        y: center.y + node.y - (box.bottom + box.top) / 2,
      })
      break
    }
  }
  const shiftX = Math.max((width - (extent.right - extent.left)) / 2, canvasPadding) - extent.left
  const shiftY = Math.max((height - (extent.bottom - extent.top)) / 2, canvasPadding) - extent.top
  for (const point of positions.values()) {
    point.x += shiftX
    point.y += shiftY
  }
  return positions
}

type LabeledLink = Link & { labelText: string }
type Route = { path: string; samples: Point[] }

function move(point: Point, angle: number, length: number): Point {
  return { x: point.x + Math.cos(angle) * length, y: point.y + Math.sin(angle) * length }
}

function insideCanvas(point: Point, width: number, height: number): Point {
  return { x: Math.min(width - 12, Math.max(12, point.x)), y: Math.min(height - 12, Math.max(12, point.y)) }
}

function straightRoute(points: Point[]): Route {
  const samples = [points[0]!]
  for (let i = 1; i < points.length; i++) {
    const start = points[i - 1]!
    const end = points[i]!
    const steps = Math.max(8, Math.ceil(Math.hypot(end.x - start.x, end.y - start.y) / 80))
    for (let j = 1; j <= steps; j++) {
      const t = j / steps
      samples.push({ x: start.x + (end.x - start.x) * t, y: start.y + (end.y - start.y) * t })
    }
  }
  return { path: points.map(({ x, y }, index) => `${index ? 'L' : 'M'} ${x} ${y}`).join(' '), samples }
}

function routeLink(source: Circle, target: Circle, offset: number, width: number, height: number): Route {
  if (source.id === target.id) {
    const angle = -Math.PI / 2 + offset
    const start = move(source, angle - 0.65, source.r + 3)
    const end = move(source, angle + 0.65, source.r + 4)
    const reach = source.r + 68
    const first = insideCanvas(move(source, angle - 0.32, reach), width, height)
    const second = insideCanvas(move(source, angle + 0.32, reach), width, height)
    return straightRoute([start, first, second, end])
  }

  const direction = Math.atan2(target.y - source.y, target.x - source.x)
  const normal = direction + Math.PI / 2
  const start = move(move(source, normal, offset), direction, Math.sqrt((source.r + 3) ** 2 - offset ** 2))
  const end = move(move(target, normal, offset), direction, -Math.sqrt((target.r + 4) ** 2 - offset ** 2))
  return straightRoute([start, end])
}

function countBlockedNodes(route: Route, link: Link, nodes: SpatialIndex<Circle>, stopAt: number) {
  const blocked = new Set<Circle>()
  for (let i = 1; i < route.samples.length; i++) {
    const a = route.samples[i - 1]!
    const b = route.samples[i]!
    const dx = b.x - a.x
    const dy = b.y - a.y
    const lengthSquared = dx * dx + dy * dy || 1
    for (const node of nodes.query({
      left: Math.min(a.x, b.x) - 12, right: Math.max(a.x, b.x) + 12,
      top: Math.min(a.y, b.y) - 12, bottom: Math.max(a.y, b.y) + 12,
    })) {
      if (node.id === link.from || node.id === link.to) continue
      const t = Math.max(0, Math.min(1, ((node.x - a.x) * dx + (node.y - a.y) * dy) / lengthSquared))
      if (Math.hypot(node.x - a.x - t * dx, node.y - a.y - t * dy) < node.r + 12) blocked.add(node)
    }
    if (blocked.size >= stopAt) break
  }
  return blocked.size
}

function formatLabel(text: string) {
  const lines: string[] = []
  let line = ''
  let lineWidth = 0
  let width = 0
  for (const char of text) {
    const size = char.charCodeAt(0) < 128 ? 8 : 13
    if (lineWidth + size > 242) {
      lines.push(line)
      line = ''
      lineWidth = 0
    }
    line += char
    lineWidth += size
    width = Math.max(width, lineWidth)
  }
  lines.push(line)
  return { lines, width: width + 16, height: lines.length * 14 + 8 }
}

function placeLabel(route: Route, width: number, height: number, textWidth: number, textHeight: number, nodes: SpatialIndex<Circle>, labels: SpatialIndex<Bounds>) {
  const last = route.samples.length - 1
  const midpoint = route.samples[Math.round(last / 2)]!
  let best = midpoint
  let attachedTo = midpoint
  let bestCost = Infinity
  const halfWidth = textWidth / 2 + 5
  const halfHeight = textHeight / 2 + 5

  const check = (point: Point, anchor: Point) => {
    const clamped = {
      x: Math.max(halfWidth, Math.min(width - halfWidth, anchor.x)),
      y: Math.max(halfHeight, Math.min(height - halfHeight, anchor.y)),
    }
    const bounds = boundsAt(clamped, halfWidth, halfHeight)
    let cost = 0
    for (const node of nodes.query(bounds)) {
      const dx = Math.max(bounds.left - node.x, node.x - bounds.right, 0)
      const dy = Math.max(bounds.top - node.y, node.y - bounds.bottom, 0)
      if (Math.hypot(dx, dy) < node.r) cost += 5
    }
    for (const label of labels.query(bounds)) {
      if (overlaps(label, bounds)) cost++
    }
    if (cost < bestCost) {
      best = clamped
      attachedTo = point
      bestCost = cost
    }
    return cost === 0
  }

  for (const offset of [14, -14, 27, -27, 43, -43, 61, -61, 85, -85, 112, -112]) {
    for (const fraction of [0.5, 0.35, 0.65, 0.23, 0.77, 0.11, 0.89]) {
      const i = Math.min(last - 1, Math.max(1, Math.round(last * fraction)))
      const point = route.samples[i]!
      const before = route.samples[i - 1]!
      const after = route.samples[i + 1]!
      const anchor = move(point, Math.atan2(after.y - before.y, after.x - before.x) + Math.PI / 2, offset)
      if (check(point, anchor)) break
    }
    if (!bestCost) break
  }
  // When the edge has no free label space, search the area around it.
  for (let i = 1; bestCost && i <= 200; i++) {
    const offset = spiralPoint(i, 26)
    if (check(midpoint, { x: midpoint.x + offset.x, y: midpoint.y + offset.y })) break
  }
  const labelBounds = boundsAt(best, textWidth / 2, textHeight / 2)
  labels.add(labelBounds, labelBounds)
  const leader = Math.hypot(best.x - attachedTo.x, best.y - attachedTo.y) > 30
    ? `M ${attachedTo.x} ${attachedTo.y} L ${best.x} ${best.y}`
    : undefined
  return { ...best, leader }
}

export function routeOntologyGraphEdges<T extends LabeledLink>(edges: T[], nodeMap: Map<string, Circle>, width: number, height: number) {
  const nodes = new SpatialIndex<Circle>(156)
  const labels = new SpatialIndex<Bounds>(156)
  for (const node of nodeMap.values()) nodes.add(node, boundsAt(node, node.r))
  const groups = new Map<string, T[]>()
  for (const edge of edges) {
    const key = JSON.stringify(edge.from < edge.to ? [edge.from, edge.to] : [edge.to, edge.from])
    const group = groups.get(key)
    if (group) group.push(edge)
    else groups.set(key, [edge])
  }

  return Array.from(groups, ([key, group]) => {
    const usedLoopAngles: number[] = []
    return group.flatMap((edge, index) => {
      const source = nodeMap.get(edge.from)
      const target = nodeMap.get(edge.to)
      if (!source || !target) return []
      const loop = edge.from === edge.to
      const direction = edge.from < edge.to || loop ? 1 : -1
      const laneHalfWidth = Math.min(source.r, target.r) * 0.8 / group.length
      const lane = index - (group.length - 1) / 2
      const nominal = loop ? index * 2 * Math.PI / group.length : lane * 2 * laneHalfWidth
      const offsets = loop ? [0, -0.55, 0.55, -1.1, 1.1, Math.PI] : [0, 0.45, -0.45, 0.9, -0.9].map((step) => step * laneHalfWidth)
      let laneOffset = nominal
      let route = routeLink(source, target, laneOffset * direction, width, height)
      let bestCost = Infinity
      for (const offset of offsets) {
        const candidateLane = nominal + offset
        const crowding = loop && usedLoopAngles.some((used) => Math.abs(Math.sin((candidateLane - used) / 2)) < 0.15) ? 1 : 0
        const candidate = offset ? routeLink(source, target, candidateLane * direction, width, height) : route
        const cost = countBlockedNodes(candidate, edge, nodes, Math.ceil(bestCost / 3)) * 3 + crowding
        if (cost >= bestCost) continue
        laneOffset = candidateLane
        route = candidate
        bestCost = cost
        if (cost === 0) break
      }
      if (loop) usedLoopAngles.push(laneOffset)
      const label = formatLabel(edge.labelText)
      const anchor = placeLabel(route, width, height, label.width, label.height, nodes, labels)
      return [{ ...edge, key: `${key}-${index}`, path: route.path, labelX: anchor.x, labelY: anchor.y,
        labelWidth: label.width, labelHeight: label.height, labelLines: label.lines, labelLeader: anchor.leader }]
    })
  }).flat()
}
