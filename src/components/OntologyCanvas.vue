<script setup lang="ts">
import { computed, ref, shallowRef, useId, watch } from 'vue'
import type { OntologyNodeType, OntologyRelationType } from '@/api/ontologies'
import { layoutOntology, type Point } from './ontologyLayout'

type ViewBox = Point & { width: number; height: number }
type CanvasNode = Point & { name: string; radius: number; color: string; lines: string[] }

const props = defineProps<{
  nodeTypes: OntologyNodeType[]
  typeOrder: string[]
  relationTypes: OntologyRelationType[]
  selectedNode: string
  selectedRelation: string
  documentKey: number
}>()
const emit = defineEmits<{
  selectNode: [id: string]
  selectRelation: [id: string]
  clearSelection: []
}>()

const markerId = useId()
const svg = ref<SVGSVGElement>()
const positions = ref(new Map<string, Point>())
const view = ref<ViewBox>({ x: -390, y: -240, width: 780, height: 480 })
const typeColors = shallowRef(new Map<string, string>())
const firstHue = Math.random() * 360
let colorIndex = 0

function nextColor(used: Set<string>) {
  let color: string
  do {
    const hue = (firstHue + colorIndex++ * 137.508) % 360
    const saturation = 0.62 + Math.random() * 0.25
    const value = 0.58 + Math.random() * 0.19
    const rgb = [5, 3, 1].map((channel) => {
      const offset = (channel + hue / 60) % 6
      const amount = value * (1 - saturation * Math.max(0, Math.min(offset, 4 - offset, 1)))
      return Math.round(amount * 255).toString(16).padStart(2, '0')
    })
    color = `#${rgb.join('')}`
  } while (used.has(color))
  return color
}

watch(() => props.typeOrder, (ids) => {
  const colors = new Map(typeColors.value)
  const used = new Set(colors.values())
  for (const id of ids) {
    if (colors.has(id)) continue
    const color = nextColor(used)
    colors.set(id, color)
    used.add(color)
  }
  typeColors.value = colors
}, { immediate: true })

function nodeLabel(name: string) {
  const characters = Array.from(name)
  const lines: string[] = []
  for (let index = 0; index < Math.min(15, characters.length); index += 5) {
    lines.push(characters.slice(index, index + 5).join(''))
  }
  if (characters.length > 15) lines[2] = characters.slice(10, 14).join('') + '…'
  return lines
}

const nodeShapes = computed(() => props.nodeTypes.map((node) => {
  const lines = nodeLabel(node.name)
  return {
    ...node,
    lines,
    radius: Math.max(50, 46 + Math.max(...lines.map((line) => Array.from(line).length), 0) * 3),
  }
}))
const automaticPositions = computed(() => layoutOntology(nodeShapes.value, props.relationTypes))
const layoutKey = computed(() => JSON.stringify([
  nodeShapes.value.map(({ id, radius }) => [id, radius]),
  props.relationTypes.map(({ sourceType, targetType }) => [sourceType, targetType]),
]))

const nodePositions = computed(() => {
  const result = new Map<string, CanvasNode>()
  for (const node of nodeShapes.value) {
    const point = positions.value.get(node.id) ?? automaticPositions.value.get(node.id)
    if (point) result.set(node.id, { ...node, ...point, color: typeColors.value.get(node.id) ?? '#2c67d6' })
  }
  return result
})

function clip(center: CanvasNode, toward: Point): Point {
  const dx = toward.x - center.x
  const dy = toward.y - center.y
  const scale = center.radius / Math.max(Math.hypot(dx, dy), center.radius)
  return { x: center.x + dx * scale, y: center.y + dy * scale }
}

const paths = computed(() => {
  const groups = new Map<string, OntologyRelationType[]>()
  for (const relation of props.relationTypes) {
    const key = JSON.stringify([relation.sourceType, relation.targetType].sort())
    const group = groups.get(key) ?? []
    group.push(relation)
    groups.set(key, group)
  }
  return [...groups.values()].flatMap((group) => group.flatMap((relation, index) => {
    const source = nodePositions.value.get(relation.sourceType)
    const target = nodePositions.value.get(relation.targetType)
    if (!source || !target) return []
    if (relation.sourceType === relation.targetType) {
      const height = source.radius + 64 + index * 33
      const endX = source.radius * .6
      const endY = source.radius * .8
      return [{
        relation,
        d: `M ${source.x - endX} ${source.y - endY} C ${source.x - 106} ${source.y - height}, ${source.x + 106} ${source.y - height}, ${source.x + endX} ${source.y - endY}`,
        x: source.x,
        y: source.y - (height * 3 + endY) / 4 - 7,
        angle: 0,
      }]
    }
    const dx = target.x - source.x
    const dy = target.y - source.y
    const length = Math.hypot(dx, dy) || 1
    const direction = relation.sourceType < relation.targetType ? 1 : -1
    const offset = (index - (group.length - 1) / 2) * 57 * direction
    const control = {
      x: (source.x + target.x) / 2 - (dy / length) * offset,
      y: (source.y + target.y) / 2 + (dx / length) * offset,
    }
    const start = clip(source, control)
    const end = clip(target, control)
    const angle = Math.atan2(end.y - start.y, end.x - start.x) * 180 / Math.PI
    return [{
      relation,
      d: `M ${start.x} ${start.y} Q ${control.x} ${control.y} ${end.x} ${end.y}`,
      x: (start.x + control.x * 2 + end.x) / 4,
      y: (start.y + control.y * 2 + end.y) / 4 - 8,
      angle: angle > 90 || angle < -90 ? angle + 180 : angle,
    }]
  }))
})

function shortLabel(value: string, limit: number) {
  const characters = Array.from(value)
  return characters.length > limit ? `${characters.slice(0, limit).join('')}…` : value
}

function fit() {
  if (!nodePositions.value.size) return
  let minX = Infinity
  let maxX = -Infinity
  let minY = Infinity
  let maxY = -Infinity
  for (const node of nodePositions.value.values()) {
    minX = Math.min(minX, node.x - node.radius)
    maxX = Math.max(maxX, node.x + node.radius)
    minY = Math.min(minY, node.y - node.radius)
    maxY = Math.max(maxY, node.y + node.radius)
  }
  for (const label of paths.value) {
    minX = Math.min(minX, label.x)
    maxX = Math.max(maxX, label.x)
    minY = Math.min(minY, label.y)
    maxY = Math.max(maxY, label.y)
  }
  const width = Math.max(590, maxX - minX + 112)
  const height = Math.max(330, maxY - minY + 108)
  view.value = { x: (minX + maxX - width) / 2, y: (minY + maxY - height) / 2, width, height }
}

watch(() => props.documentKey, () => positions.value.clear())
watch([layoutKey, () => props.documentKey], fit, { immediate: true, flush: 'post' })

function zoom(factor: number, anchor?: Point) {
  const { x, y, width, height } = view.value
  const point = anchor ?? { x: x + width / 2, y: y + height / 2 }
  const nextWidth = Math.min(20000, Math.max(220, width * factor))
  const scale = nextWidth / width
  view.value = {
    x: point.x - (point.x - x) * scale,
    y: point.y - (point.y - y) * scale,
    width: nextWidth,
    height: height * scale,
  }
}

function pointInGraph(event: PointerEvent | WheelEvent) {
  return new DOMPoint(event.clientX, event.clientY).matrixTransform(svg.value?.getScreenCTM()?.inverse())
}

let drag: { pointerId: number; screen: Point; origin: Point; scale: number; nodeId: string; moved: boolean } | undefined

function startDrag(event: PointerEvent, nodeId = '') {
  if (event.button !== 0 || !svg.value || drag) return
  const origin = nodeId ? nodePositions.value.get(nodeId) : view.value
  const scale = svg.value.getScreenCTM()?.inverse().a
  if (!origin || !scale) return
  drag = { pointerId: event.pointerId, screen: { x: event.clientX, y: event.clientY }, origin, scale, nodeId, moved: false }
  svg.value.setPointerCapture(event.pointerId)
}

function moveDrag(event: PointerEvent) {
  if (!drag || drag.pointerId !== event.pointerId) return
  const dx = event.clientX - drag.screen.x
  const dy = event.clientY - drag.screen.y
  if (!drag.moved && Math.hypot(dx, dy) < 4) return
  drag.moved = true
  const { nodeId, origin, scale } = drag
  if (nodeId) {
    positions.value.set(nodeId, { x: origin.x + dx * scale, y: origin.y + dy * scale })
  } else {
    view.value = { ...view.value, x: origin.x - dx * scale, y: origin.y - dy * scale }
  }
}

function endDrag(event: PointerEvent) {
  if (!drag || drag.pointerId !== event.pointerId) return
  if (event.type === 'pointerup' && !drag.moved) {
    if (drag.nodeId) emit('selectNode', drag.nodeId)
    else emit('clearSelection')
  }
  drag = undefined
}
</script>

<template>
  <div class="canvas-field">
    <div v-if="nodeTypes.length" class="canvas-controls" role="group" aria-label="画布缩放">
      <button type="button" aria-label="缩小" @click="zoom(1.25)">−</button>
      <button type="button" aria-label="放大" @click="zoom(0.8)">+</button>
      <button type="button" @click="fit">适应画布</button>
    </div>
    <svg
      v-if="nodeTypes.length"
      ref="svg"
      class="graph"
      :viewBox="`${view.x} ${view.y} ${view.width} ${view.height}`"
      role="group"
      aria-label="本体关系图"
      @pointerdown="startDrag($event)"
      @pointermove="moveDrag"
      @pointerup="endDrag"
      @pointercancel="endDrag"
      @lostpointercapture="endDrag"
      @keydown.esc="emit('clearSelection')"
      @wheel.prevent="zoom($event.deltaY > 0 ? 1.12 : 0.89, pointInGraph($event))"
    >
      <defs>
        <marker :id="markerId" markerWidth="10" markerHeight="10" refX="9" refY="5" orient="auto" markerUnits="userSpaceOnUse">
          <path d="M0 0 L10 5 L0 10 Z" fill="#8da6df" />
        </marker>
        <marker :id="`${markerId}-active`" markerWidth="10" markerHeight="10" refX="9" refY="5" orient="auto" markerUnits="userSpaceOnUse">
          <path d="M0 0 L10 5 L0 10 Z" fill="#2555d9" />
        </marker>
      </defs>
      <g
        v-for="item in paths"
        :key="item.relation.id"
        class="edge"
        :class="{ selected: selectedRelation === item.relation.id }"
        role="button"
        tabindex="0"
        :aria-label="`关系类型 ${item.relation.name}`"
        @pointerdown.stop
        @click.stop="emit('selectRelation', item.relation.id)"
        @keydown.enter.prevent="emit('selectRelation', item.relation.id)"
        @keydown.space.prevent="emit('selectRelation', item.relation.id)"
      >
        <title>{{ item.relation.name }}</title>
        <path :d="item.d" class="edge-hit" />
        <path :d="item.d" class="edge-line" :marker-end="`url(#${markerId}${selectedRelation === item.relation.id ? '-active' : ''})`" />
        <text
          :x="item.x" :y="item.y" class="edge-label"
          :transform="`rotate(${item.angle} ${item.x} ${item.y})`"
        >{{ shortLabel(item.relation.name, 16) }}</text>
      </g>
      <g
        v-for="[id, node] in nodePositions"
        :key="id"
        class="node"
        :class="{ selected: selectedNode === id }"
        :transform="`translate(${node.x} ${node.y})`"
        role="button"
        tabindex="0"
        :aria-label="`节点类型 ${node.name}`"
        @pointerdown.stop="startDrag($event, id)"
        @keydown.enter.prevent="emit('selectNode', id)"
        @keydown.space.prevent="emit('selectNode', id)"
      >
        <title>{{ node.name }}</title>
        <circle class="node-circle" :r="node.radius" :fill="node.color" />
        <text class="node-name" text-anchor="middle" dominant-baseline="central">
          <tspan v-for="(line, index) in node.lines" :key="index" x="0" :y="(index - (node.lines.length - 1) / 2) * 21">{{ line }}</tspan>
        </text>
      </g>
    </svg>
    <div v-else class="empty-canvas">
      <strong>画布为空</strong>
      <p>定义节点类型后，即可在画布上查看类型及其关系。</p>
    </div>
  </div>
</template>

<style scoped>
.canvas-field {
  position: relative;
  min-height: 340px;
  overflow: hidden;
  display: grid;
  background: linear-gradient(#e8eff8 1px, transparent 1px), linear-gradient(90deg, #e8eff8 1px, transparent 1px), #f8fbff;
  background-size: 32px 32px;
}

.canvas-controls {
  position: absolute;
  z-index: 1;
  right: 14px;
  bottom: 14px;
  display: flex;
  background: #fff;
  border: 1px solid #ccdce8;
  border-radius: 8px;
  box-shadow: 0 3px 10px #14344a14;
}

.canvas-controls button {
  border: 0;
  border-radius: 0;
  background: transparent;
  padding: 7px 10px;
  color: #25506e;
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}

.canvas-controls button + button { border-left: 1px solid #e2ebf2; }
.canvas-controls button:hover { background: #edf6fc; }
.graph { width: 100%; height: 100%; min-height: 0; touch-action: none; cursor: grab; user-select: none; }
.graph:active, .node:active { cursor: grabbing; }
.node { cursor: grab; }
.edge { cursor: pointer; }
.node:focus, .edge:focus { outline: none; }
.node-circle { stroke: #fff; stroke-width: 2; filter: drop-shadow(0 5px 6px #20365336); }
.node.selected .node-circle, .node:hover .node-circle, .node:focus-visible .node-circle { stroke: #193d96; stroke-width: 3.2; }
.node:focus-visible .node-circle { stroke-dasharray: 5 2; }
.node-name { fill: #fff; stroke: #22334d95; stroke-width: 1.7; paint-order: stroke; font-size: 16px; font-weight: 800; pointer-events: none; }
.edge-line { fill: none; stroke: #8da6df; stroke-width: 2.3; }
.edge-hit { fill: none; stroke: transparent; stroke-width: 14; pointer-events: stroke; }
.edge-label { fill: #305a7d; font-size: 12px; text-anchor: middle; paint-order: stroke; stroke: #f6fafd; stroke-width: 4; stroke-linejoin: round; }
.edge:hover .edge-line, .edge.selected .edge-line, .edge:focus-visible .edge-line { stroke: #2555d9; stroke-width: 3.5; }
.edge:hover .edge-label, .edge.selected .edge-label { fill: #234ca8; font-weight: 700; }
.empty-canvas { align-self: center; justify-self: center; max-width: 90%; padding: 18px 22px; text-align: center; background: #f6fafd; color: #24475f; }
.empty-canvas strong { font-size: 17px; }
.empty-canvas p { margin: 6px 0 0; color: #536d80; font-size: 13px; }
</style>
