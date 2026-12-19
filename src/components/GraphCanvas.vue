<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, useId } from 'vue'

export type NodePoint = { x: number; y: number }

export type RenderNode = NodePoint & {
  id: string
  name: string
  shortName: string
  level: string
  r: number
  fill: string
}

export type CanvasEdge = {
  key?: string
  from: string
  to: string
  label: string
  path: string
  labelText: string
  labelX: number
  labelY: number
  labelWidth?: number
  labelHeight?: number
  labelLines?: string[]
  labelLeader?: string
  causal: boolean
}

const props = defineProps<{
  nodes: RenderNode[]
  edges: CanvasEdge[]
  activeNodeId: string
  activeEdgeKey?: string
  editable?: boolean
  ontology: boolean
  custom?: boolean
  fullscreen?: boolean
}>()

const emit = defineEmits<{
  select: [nodeId: string]
  selectEdge: [key: string]
  clearSelection: []
  move: [nodeId: string, point: NodePoint]
  dragEnd: []
}>()

const svg = ref<SVGSVGElement>()
const markerId = useId()
const size = ref({ width: 1, height: 1 })
const center = ref<NodePoint>({ x: 0, y: 0 })
const scale = ref(1)
const maxZoom = 2.4
const zoomLabel = computed(() => `${Math.round(scale.value * 100)}%`)

// Only the visible rectangle changes during a pan. Nodes stay in graph coordinates.
const viewBox = computed(() => {
  const width = size.value.width / scale.value
  const height = size.value.height / scale.value
  return `${center.value.x - width / 2} ${center.value.y - height / 2} ${width} ${height}`
})

const gridStyle = computed(() => {
  // Keep dots legible at different scales and anchor the grid to the graph origin.
  const step = 28 * scale.value / 2 ** Math.round(Math.log2(scale.value))
  const x = (size.value.width / 2 - center.value.x * scale.value) % step
  const y = (size.value.height / 2 - center.value.y * scale.value) % step
  return { backgroundSize: `${step}px ${step}px`, backgroundPosition: `${x}px ${y}px` }
})

// Fit new data without magnifying small inline graphs. Manual navigation
// preserves the chosen view across resizes until the next explicit fit.
const initialLimit = props.fullscreen ? maxZoom : 1
let fitLimit: number | null = initialLimit

function centerGraph(fit = false, limit = maxZoom) {
  if (!props.nodes.length) return
  fitLimit = fit ? limit : null
  let left = Infinity
  let right = -Infinity
  let top = Infinity
  let bottom = -Infinity
  for (const { x, y, r } of props.nodes) {
    left = Math.min(left, x - r)
    right = Math.max(right, x + r)
    top = Math.min(top, y - r)
    bottom = Math.max(bottom, y + r)
  }
  if (fit) {
    // Routed ontology links can place multi-line labels outside the node bounds.
    for (const edge of props.edges) {
      if (!edge.labelWidth || !edge.labelHeight) continue
      left = Math.min(left, edge.labelX - edge.labelWidth / 2)
      right = Math.max(right, edge.labelX + edge.labelWidth / 2)
      top = Math.min(top, edge.labelY - edge.labelHeight / 2)
      bottom = Math.max(bottom, edge.labelY + edge.labelHeight / 2)
    }
    const toolbarHeight = props.fullscreen ? 64 : 0
    const availableHeight = Math.max(size.value.height - toolbarHeight, 1)
    scale.value = Math.min(limit, size.value.width / (right - left + 64), availableHeight / (bottom - top + 64))
    center.value = { x: (left + right) / 2, y: (top + bottom) / 2 - toolbarHeight / (2 * scale.value) }
  } else {
    const focus = props.nodes.find(node => node.id === props.activeNodeId)
    center.value = { x: focus?.x ?? (left + right) / 2, y: focus?.y ?? (top + bottom) / 2 }
  }
}

let observer: ResizeObserver | undefined
onMounted(() => {
  if (!svg.value) return
  observer = new ResizeObserver(([entry]) => {
    if (!entry) return
    const { width, height } = entry.contentRect
    if (!width || !height) return
    size.value = { width, height }
    if (fitLimit !== null) centerGraph(true, fitLimit)
  })
  observer.observe(svg.value)
})
onBeforeUnmount(() => {
  observer?.disconnect()
  if (drag.value?.nodeId) emit('dragEnd')
})

function labelWidth(text: string, radius: number, fontSize: number, offset: number) {
  // Each line must fit the chord at its outer edge, including the text stroke.
  const outerY = offset + fontSize / 2 + 2
  const maxWidth = Math.floor(2 * Math.sqrt(radius ** 2 - outerY ** 2)) - 4
  let width = 0
  for (const char of text) width += fontSize * (/[\x20-\x7e]/.test(char) ? 0.65 : 1)
  return width > maxWidth ? maxWidth : undefined
}

const pageText = { name: 20, level: 18, offset: 12 }
const fullscreenText = { name: 26, level: 23, offset: 15 }
const compactFullscreenText = { name: 22, level: 20, offset: 13 }

const labeledNodes = computed(() => props.nodes.map(node => {
  const expandedText = node.r < 70 ? compactFullscreenText : fullscreenText
  const text = props.fullscreen ? expandedText : pageText
  return {
    node,
    text,
    nameOffset: !node.level ? 0 : props.ontology ? -text.offset : text.offset,
    nameWidth: labelWidth(node.shortName, node.r, text.name, node.level ? text.offset : 0),
    levelWidth: labelWidth(node.level, node.r, text.level, text.offset),
  }
}))

type Drag = {
  pointerId: number
  start: NodePoint
  origin: NodePoint
  transform: DOMMatrix
  nodeId?: string
}
const drag = shallowRef<Drag>()
let moved = false

function startCanvasDrag(event: PointerEvent) {
  const background = props.editable && event.target === svg.value && event.button === 0
  if (event.button !== 1 && !background) return
  moved = false
  event.preventDefault()
  startDrag(event)
}

function startNodeDrag(event: PointerEvent, node: RenderNode) {
  moved = false
  if (event.button !== 2 && !((props.custom || props.editable) && event.button === 0)) return
  event.preventDefault()
  startDrag(event, node)
}

function startDrag(event: PointerEvent, node?: RenderNode) {
  if (!svg.value || drag.value) return
  const matrix = svg.value.getScreenCTM()
  if (!matrix) return
  // Capture on the node for left clicks so a stationary click still selects it.
  const target = event.currentTarget as SVGElement
  target.setPointerCapture(event.pointerId)
  drag.value = {
    pointerId: event.pointerId,
    start: { x: event.clientX, y: event.clientY },
    origin: node ?? center.value,
    transform: matrix.inverse(),
    nodeId: node?.id,
  }
}

function moveDrag(event: PointerEvent) {
  const active = drag.value
  if (!active || event.pointerId !== active.pointerId) return
  const dx = event.clientX - active.start.x
  const dy = event.clientY - active.start.y
  if ((props.editable || (active.nodeId && props.custom)) && !moved && Math.hypot(dx, dy) < 5) return
  // Map a displacement, ignoring translation, using the transform at pointer-down.
  const delta = new DOMPoint(dx, dy, 0, 0).matrixTransform(active.transform)
  fitLimit = null
  moved = true
  const { x, y } = active.origin
  if (active.nodeId) {
    emit('move', active.nodeId, { x: x + delta.x, y: y + delta.y })
  } else {
    center.value = { x: x - delta.x, y: y - delta.y }
  }
}

function endDrag(event: PointerEvent) {
  if (drag.value?.pointerId !== event.pointerId) return
  if (drag.value.nodeId) emit('dragEnd')
  drag.value = undefined
}

function zoom(direction: 1 | -1, anchor = center.value) {
  if (drag.value) return
  const nextScale = Math.min(maxZoom, direction > 0 ? scale.value * 1.1 : scale.value / 1.1)
  if (nextScale < 0.001) return
  fitLimit = null
  const ratio = scale.value / nextScale
  center.value = {
    x: anchor.x + (center.value.x - anchor.x) * ratio,
    y: anchor.y + (center.value.y - anchor.y) * ratio,
  }
  scale.value = nextScale
}

function handleWheel(event: WheelEvent) {
  const matrix = svg.value?.getScreenCTM()
  if (!matrix || !event.deltaY) return
  const anchor = new DOMPoint(event.clientX, event.clientY).matrixTransform(matrix.inverse())
  zoom(event.deltaY < 0 ? 1 : -1, anchor)
}

function resetZoom() {
  scale.value = 1
  centerGraph()
}

function selectEdge(edge: CanvasEdge) {
  if (props.editable && edge.key) emit('selectEdge', edge.key)
}

function highlighted(edge: CanvasEdge) {
  return edge.causal || Boolean(props.editable && edge.key && edge.key === props.activeEdgeKey)
}

defineExpose({ zoom, zoomLabel, resetZoom, centerGraph })
</script>

<template>
  <svg
    ref="svg"
    :class="[fullscreen ? 'zoom-svg' : 'graph-svg', { dragging: drag, 'graph-board--custom': custom }]"
    :style="gridStyle"
    :viewBox="viewBox"
    :aria-label="fullscreen ? '图谱放大视图' : '图谱视图'"
    @pointerdown="startCanvasDrag"
    @click.self="editable && !moved && emit('clearSelection')"
    @keydown.esc="editable && !fullscreen && emit('clearSelection')"
    @mousedown.middle.prevent
    @auxclick.middle.prevent
    @pointermove="moveDrag"
    @pointerup="endDrag"
    @pointercancel="endDrag"
    @lostpointercapture="endDrag"
    @wheel.prevent="handleWheel"
    @contextmenu.prevent
  >
    <title>{{ editable ? '点击节点或关系进行编辑，滚轮缩放，按住中键拖动画布' : '滚轮缩放，按住中键拖动画布，按住右键拖动节点' }}</title>
    <defs>
      <marker :id="markerId" markerWidth="12" markerHeight="12" refX="10" refY="6" orient="auto">
        <path d="M 1 1 L 10 6 L 1 11 z" fill="#5a86df" />
      </marker>
      <marker :id="`${markerId}-causal`" markerWidth="12" markerHeight="12" refX="10" refY="6" orient="auto">
        <path d="M 1 1 L 10 6 L 1 11 z" fill="#e43d30" />
      </marker>
    </defs>
    <g
      v-for="edge in edges" :key="edge.key ?? `${edge.from}-${edge.to}-${edge.label}`"
      :class="{ 'editable-edge': editable }"
      :role="editable ? 'button' : undefined"
      :tabindex="editable ? 0 : undefined"
      :aria-label="editable ? '关系类型 ' + edge.labelText : undefined"
      @click="selectEdge(edge)"
      @keydown.enter.prevent="selectEdge(edge)"
      @keydown.space.prevent="selectEdge(edge)"
    >
      <title v-if="custom || editable">{{ edge.labelText }}</title>
      <path v-if="editable" class="edge-hit" :d="edge.path" />
      <path
        :d="edge.path"
        :class="['graph-edge', { 'graph-edge--causal': highlighted(edge) }]"
        :marker-end="`url(#${markerId}${highlighted(edge) ? '-causal' : ''})`"
      />
      <text
        v-if="!custom && edge.labelText"
        :x="edge.labelX"
        :y="edge.labelY"
        :class="['graph-edge-label', { 'graph-edge-label--causal': highlighted(edge) }]"
        text-anchor="middle"
      >{{ edge.labelText }}</text>
    </g>
    <g v-if="custom">
      <path
        v-for="edge in edges.filter(item => item.labelLeader)"
        :key="edge.key" :d="edge.labelLeader" class="custom-relation-leader"
      />
      <g v-for="edge in edges" :key="edge.key" class="custom-relation-label">
        <title>{{ edge.labelText }}</title>
        <rect
          :x="edge.labelX - (edge.labelWidth ?? 0) / 2" :y="edge.labelY - (edge.labelHeight ?? 0) / 2"
          :width="edge.labelWidth" :height="edge.labelHeight" rx="7"
        />
        <text text-anchor="middle" dominant-baseline="central">
          <tspan
            v-for="(line, index) in edge.labelLines" :key="index"
            :x="edge.labelX" :y="edge.labelY - (edge.labelHeight ?? 0) / 2 + 11 + index * 14"
          >{{ line }}</tspan>
        </text>
      </g>
    </g>
    <g
      v-for="{ node, text, nameOffset, nameWidth, levelWidth } in labeledNodes"
      :key="node.id"
      class="graph-node-wrap"
      :role="editable ? 'button' : undefined"
      :tabindex="editable ? 0 : undefined"
      :aria-label="editable ? '节点类型 ' + node.name : undefined"
      @pointerdown="startNodeDrag($event, node)"
      @click.stop="!moved && emit('select', node.id)"
      @keydown.enter.prevent="editable && emit('select', node.id)"
      @keydown.space.prevent="editable && emit('select', node.id)"
    >
      <title>{{ node.name }}</title>
      <circle
        :cx="node.x"
        :cy="node.y"
        :r="node.r"
        :fill="node.fill"
        :class="['graph-node', { active: activeNodeId === node.id }]"
      />
      <text class="graph-node-text" text-anchor="middle">
        <tspan
          :x="node.x"
          :y="node.y + nameOffset"
          :font-size="text.name"
          class="graph-node-name"
          :textLength="nameWidth"
          lengthAdjust="spacingAndGlyphs"
        >{{ node.shortName }}</tspan>
        <tspan
          v-if="node.level"
          :x="node.x"
          :y="node.y - nameOffset"
          :font-size="text.level"
          class="graph-node-level"
          :textLength="levelWidth"
          lengthAdjust="spacingAndGlyphs"
        >{{ node.level }}</tspan>
      </text>
    </g>
  </svg>
</template>

<style scoped>
svg {
  display: block;
  width: 100%;
  height: 100%;
  touch-action: none;
  user-select: none;
  cursor: default;
  background-image: radial-gradient(circle, rgba(120, 152, 208, .2) 1.2px, transparent 1.4px);
}
.graph-node-wrap { cursor: pointer; }
svg.dragging, svg.dragging .graph-node-wrap { cursor: grabbing; }
.graph-edge {
  fill: none;
  stroke: #5a86df;
  stroke-width: 3;
  stroke-linecap: round;
  filter: drop-shadow(0 3px 6px rgba(90, 134, 223, .18));
}
.graph-edge--causal { stroke: #e43d30; stroke-width: 5; filter: drop-shadow(0 4px 8px rgba(228, 61, 48, .24)); }
.graph-edge-label {
  font-size: 17px;
  font-weight: 900;
  fill: #275aaf;
  paint-order: stroke;
  stroke: rgba(255, 255, 255, .96);
  stroke-width: 7px;
  stroke-linejoin: round;
  pointer-events: none;
}
.graph-edge-label--causal { font-size: 19px; fill: #b42318; }
.editable-edge { cursor: pointer; }
.edge-hit { fill: none; stroke: transparent; stroke-width: 14; pointer-events: stroke; }
.editable-edge .graph-edge-label { pointer-events: all; }
.editable-edge:is(:hover, :focus-visible) .graph-edge:not(.graph-edge--causal) { stroke: #275aaf; stroke-width: 4; }
.graph-node {
  stroke: #3768c5;
  stroke-width: 2;
  transition: stroke .2s ease, stroke-width .2s ease;
  filter: drop-shadow(0 10px 20px rgba(28, 55, 102, .16));
}
.graph-node.active { stroke: #ef1d2f; stroke-width: 5; filter: drop-shadow(0 0 22px rgba(239, 29, 47, .34)); }
.graph-node-text {
  dominant-baseline: central;
  pointer-events: none;
  font-weight: 900;
  paint-order: stroke;
  stroke: rgba(0, 0, 0, .08);
  stroke-width: 2px;
  stroke-linejoin: round;
}
.graph-node-name { fill: #fff; }
.graph-node-level { fill: #f3f8ff; }
.graph-board--custom .graph-node-wrap { cursor: grab; }
.graph-board--custom .graph-edge:hover { stroke: #275aaf; }
.graph-board--custom .graph-node { stroke: #fff; filter: drop-shadow(0 5px 9px rgba(30,64,105,.2)); }
.graph-board--custom .graph-node.active { stroke: #ef1d2f; stroke-width: 4; }
.graph-board--custom .graph-node-wrap:hover .graph-node { filter: drop-shadow(0 2px 9px rgba(30,64,105,.42)); }
.custom-relation-leader { fill: none; stroke: #8ba1bf; stroke-dasharray: 3 3; pointer-events: none; }
.custom-relation-label rect { fill: #fff; stroke: #d7e2f0; stroke-width: 1; }
.custom-relation-label text { font-size: 12px; font-weight: 900; fill: #275aaf; pointer-events: none; white-space: pre; }
.custom-relation-label:hover rect { stroke: #7194c2; fill: #edf5ff; }
</style>
