import type { OntologyNodeType } from '@/api/ontologies'
import type { RenderNode } from './GraphCanvas.vue'

export const FAULT_ONTOLOGY_NAME = '智能排故知识图谱本体'

export const builderOntologyNodeSpecs = [
  { id: 'fn-left-top', name: '零部组件功能', group: '功能', x: 120, y: 120 },
  { id: 'component-main', name: '零部组件', group: '实体对象', x: 440, y: 108 },
  { id: 'machine-main', name: '单机', group: '实体对象', x: 274, y: 392 },
  { id: 'fn-left-bottom', name: '单机功能', group: '功能', x: 170, y: 878 },
  { id: 'component-fault', name: '组件级故障模式', group: '故障模式', x: 846, y: 120 },
  { id: 'machine-fault', name: '单机级故障模式', group: '故障模式', x: 900, y: 396 },
  { id: 'system-main', name: '系统', group: '实体对象', x: 1426, y: 108 },
  { id: 'global-main', name: '总体', group: '实体对象', x: 1658, y: 96 },
  { id: 'fn-global-top', name: '总体功能', group: '功能', x: 2262, y: 96 },
  { id: 'fn-right-top', name: '系统功能', group: '功能', x: 1878, y: 96 },
  { id: 'system-fault', name: '系统级故障模式', group: '故障模式', x: 1454, y: 394 },
  { id: 'global-fault', name: '总体级故障模式', group: '故障模式', x: 1872, y: 392 },
  { id: 'phen-top', name: '组件级故障现象', group: '故障现象', x: 1188, y: 214 },
  { id: 'phen-mid', name: '单机级故障现象', group: '故障现象', x: 566, y: 666 },
  { id: 'phen-right', name: '系统级故障现象', group: '故障现象', x: 1456, y: 666 },
  { id: 'phen-rightmost', name: '总体级故障现象', group: '故障现象', x: 1894, y: 666 },
  { id: 'attr-stage', name: '发生阶段', group: '属性要素', x: 538, y: 988 },
  { id: 'attr-single', name: '是否单点', group: '属性要素', x: 880, y: 988 },
  { id: 'attr-level', name: '严酷度等级', group: '属性要素', x: 1248, y: 988 },
  { id: 'attr-probability', name: '发生概率', group: '属性要素', x: 1606, y: 988 },
  { id: 'attr-solution', name: '设计措施', group: '属性要素', x: 1942, y: 988 },
] as const

export const builderOntologyEdgeSpecs = [
  { from: 'component-main', to: 'fn-left-top', label: '具有功能', relationType: 'HAS_FUNCTION' },
  { from: 'machine-main', to: 'component-main', label: '包含', relationType: 'INCLUDE' },
  { from: 'system-main', to: 'machine-main', label: '包含', relationType: 'INCLUDE' },
  { from: 'machine-main', to: 'fn-left-bottom', label: '具有功能', relationType: 'HAS_FUNCTION' },
  { from: 'component-main', to: 'component-fault', label: '存在故障', relationType: 'HAS_FAILURE_MODE' },
  { from: 'machine-main', to: 'machine-fault', label: '存在故障', relationType: 'HAS_FAILURE_MODE' },
  { from: 'component-fault', to: 'machine-fault', label: '导致', relationType: 'LEADS_TO' },
  { from: 'system-main', to: 'fn-right-top', label: '具有功能', relationType: 'HAS_FUNCTION' },
  { from: 'global-main', to: 'fn-global-top', label: '具有功能', relationType: 'HAS_FUNCTION' },
  { from: 'system-main', to: 'system-fault', label: '存在故障', relationType: 'HAS_FAILURE_MODE' },
  { from: 'global-main', to: 'global-fault', label: '存在故障', relationType: 'HAS_FAILURE_MODE' },
  { from: 'global-main', to: 'system-main', label: '包含', relationType: 'INCLUDE' },
  { from: 'machine-fault', to: 'system-fault', label: '导致', relationType: 'LEADS_TO' },
  { from: 'system-fault', to: 'global-fault', label: '导致', relationType: 'LEADS_TO' },
  { from: 'component-fault', to: 'phen-top', label: '有', relationType: 'HAS' },
  { from: 'machine-fault', to: 'phen-mid', label: '有', relationType: 'HAS' },
  { from: 'system-fault', to: 'phen-right', label: '有', relationType: 'HAS' },
  { from: 'global-fault', to: 'phen-rightmost', label: '有', relationType: 'HAS' },
  { from: 'machine-fault', to: 'attr-stage', label: '发生阶段', relationType: 'OCCURRENCE_STAGE' },
  { from: 'machine-fault', to: 'attr-single', label: '是否单点', relationType: 'YES_OR_NO' },
  { from: 'machine-fault', to: 'attr-level', label: '严酷度等级', relationType: 'LEVEL_CLASSIFICATION' },
  { from: 'machine-fault', to: 'attr-probability', label: '发生概率', relationType: 'PROBABILITY' },
  { from: 'machine-fault', to: 'attr-solution', label: '设计措施', relationType: 'SOLUTION' },
] as const

function ontologyNodeRadius(label: string) {
  if (label.length <= 2) return 59
  if (label.length <= 4) return 71
  if (label.length <= 6) return 86
  return 106
}

const byId = new Map<string, typeof builderOntologyNodeSpecs[number]>(
  builderOntologyNodeSpecs.map(node => [node.id, node]),
)

const colors = new Map<string, string>([
  ['功能', '#ff2d2d'],
  ...['组件', '单机', '系统'].map(label => [label, '#ff9b24'] as const),
  ...['组件级故障模式', '单机级故障模式', '系统级故障模式', '总体级故障模式'].map(label => [label, '#5579d6'] as const),
  ...['发生阶段', '发生概率', '严酷度等级', '是否单点', '设计措施'].map(label => [label, '#8bd53f'] as const),
])

export function graphNodeColor(label: string | undefined, level: string) {
  const preset = colors.get(label?.trim() ?? '') ?? colors.get(level.trim())
  if (preset) return preset
  if (level.includes('故障模式')) return '#5579d6'
  if (level.includes('故障现象')) return '#37b8b4'
  if (level.includes('属性') || ['发生阶段', '发生概率', '严酷度等级', '是否单点', '设计措施'].some((item) => level.includes(item))) return '#8bd53f'
  if (level.includes('功能')) return '#ff2d2d'
  if (level.includes('系统') || level.includes('单机') || level.includes('组件')) return '#ff9b24'
  return '#94a3b8'
}

// The template supplies geometry only. The opened version owns names and membership.
export function faultOntologyNodes(types: OntologyNodeType[], activeId: string, typeOrder = types.map(node => node.id)): RenderNode[] {
  const extra = typeOrder.filter(id => !byId.has(id))
  const extraSlots = new Map(extra.map((id, index) => [id, index]))
  return types.map(({ id, name }) => {
    const spec = byId.get(id) ?? builderOntologyNodeSpecs.find(item => item.name === name && !typeOrder.includes(item.id))
    const index = extraSlots.get(id) ?? 0
    const level = spec?.group ?? ''
    return {
      id, name, shortName: name, level,
      x: spec?.x ?? 160 + (index % 8) * 290,
      y: spec?.y ?? 1250 + Math.floor(index / 8) * 265,
      r: ontologyNodeRadius(name) + (activeId === id ? 8 : 0),
      fill: graphNodeColor(spec?.name ?? name, level),
    }
  })
}

export function straightGraphLink(source: RenderNode, target: RenderNode, labelOffset = 18) {
  const dx = target.x - source.x
  const dy = target.y - source.y
  const length = Math.sqrt(dx * dx + dy * dy) || 1
  const unitX = dx / length
  const unitY = dy / length
  const startX = source.x + unitX * source.r
  const startY = source.y + unitY * source.r
  const endX = target.x - unitX * target.r
  const endY = target.y - unitY * target.r
  const normalX = -unitY
  const normalY = unitX
  return {
    path: `M ${startX} ${startY} L ${endX} ${endY}`,
    labelX: (startX + endX) / 2 + normalX * labelOffset,
    labelY: (startY + endY) / 2 + normalY * labelOffset,
  }
}

// Some long template links cross other circles. Keep the arrow fixed and slide
// its label along the visible part of the line until the whole text fits.
export function faultOntologyLink(source: RenderNode, target: RenderNode, label: string, nodes: Map<string, RenderNode>) {
  const link = straightGraphLink(source, target)
  const halfWidth = Array.from(label).length * 9 + 4
  const dx = target.x - source.x
  const dy = target.y - source.y
  const length = Math.hypot(dx, dy) || 1
  const span = Math.max(0, length - source.r - target.r)
  for (const offset of [0, -36, 20, -56]) {
    for (const fraction of [0, -0.1, 0.1, -0.2, 0.2, -0.3, 0.3, -0.4, 0.4]) {
      const x = link.labelX + (dx * span * fraction - dy * offset) / length
      const y = link.labelY + (dy * span * fraction + dx * offset) / length
      let blocked = false
      for (const node of nodes.values()) {
        const gapX = Math.max(0, Math.abs(x - node.x) - halfWidth)
        const gapY = Math.max(0, Math.abs(y - 7 - node.y) - 13)
        if (Math.hypot(gapX, gapY) < node.r + 4) {
          blocked = true
          break
        }
      }
      if (!blocked) return { ...link, labelX: x, labelY: y }
    }
  }
  return link
}
