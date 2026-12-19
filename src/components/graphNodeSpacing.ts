type GraphCircle = { x: number; y: number; r: number }

const nodeGap = 24
const canvasMargin = 48

export function canPlaceGraphNode(
  nodes: GraphCircle[], moving: GraphCircle, x: number, y: number, gap = nodeGap,
) {
  return nodes.every(other => other === moving || Math.hypot(x - other.x, y - other.y) >= moving.r + other.r + gap)
}

export function separateGraphNodes<T extends GraphCircle>(nodes: T[]): T[] {
  const placed: T[] = []
  for (const node of nodes) {
    const margin = node.r + canvasMargin
    const originX = Math.max(margin, node.x)
    const originY = Math.max(margin, node.y)
    const canPlace = (x: number, y: number) => x >= margin && y >= margin
      && canPlaceGraphNode(placed, node, x, y)

    if (canPlace(originX, originY)) {
      placed.push({ ...node, x: originX, y: originY })
      continue
    }

    // Keep nodes already placed still and search outward from the preferred position.
    for (let ring = 1; ; ring += 1) {
      const samples = ring * 8
      const distance = ring * 24
      let position: { x: number; y: number } | undefined
      for (let sample = 0; sample < samples; sample += 1) {
        const angle = Math.PI / 2 + 2 * Math.PI * sample / samples
        const x = originX + Math.cos(angle) * distance
        const y = originY + Math.sin(angle) * distance
        if (canPlace(x, y)) {
          position = { x, y }
          break
        }
      }
      if (position) {
        placed.push({ ...node, ...position })
        break
      }
    }
  }
  return placed
}
