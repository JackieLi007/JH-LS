<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import type { OntologyNodeType, OntologyRelationType } from '@/api/ontologies'
import GraphCanvas, { type CanvasEdge, type NodePoint } from './GraphCanvas.vue'
import GraphZoomControls from './GraphZoomControls.vue'
import { faultOntologyLink, faultOntologyNodes } from './faultOntology'
import { canPlaceGraphNode } from './graphNodeSpacing'
import { routeOntologyGraphEdges } from './ontologyGraphLayout'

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

const pageCanvas = ref<InstanceType<typeof GraphCanvas>>()
const zoomCanvas = ref<InstanceType<typeof GraphCanvas>>()
const dialog = ref<HTMLDialogElement>()
const fullscreen = ref(false)
const positions = ref(new Map<string, NodePoint>())
const nodes = computed(() => faultOntologyNodes(props.nodeTypes, props.selectedNode, props.typeOrder)
  .map(node => ({ ...node, ...positions.value.get(node.id) })))

const edges = computed<CanvasEdge[]>(() => {
  const byId = new Map(nodes.value.map(node => [node.id, node]))
  const links = props.relationTypes.map(({ id, name, sourceType, targetType }) => ({
    id, from: sourceType, to: targetType, label: name, labelText: name, causal: false,
    pair: JSON.stringify([sourceType, targetType].sort()),
  }))
  // Edited versions can add loops and multiple relationships between the same types.
  const counts = new Map<string, number>()
  for (const { pair } of links) counts.set(pair, (counts.get(pair) ?? 0) + 1)
  const routed = []
  const result: CanvasEdge[] = []
  for (const link of links) {
    if (link.from === link.to || counts.get(link.pair) !== 1) {
      routed.push(link)
      continue
    }
    const source = byId.get(link.from)
    const target = byId.get(link.to)
    if (source && target) result.push({ ...link, key: link.id, ...faultOntologyLink(source, target, link.label, byId) })
  }
  if (routed.length) {
    const width = Math.max(...nodes.value.map(node => node.x + node.r)) + 160
    const height = Math.max(...nodes.value.map(node => node.y + node.r)) + 160
    for (const edge of routeOntologyGraphEdges(routed, byId, width, height)) {
      result.push({ ...edge, key: edge.id })
    }
  }
  return result
})

function moveNode(id: string, point: NodePoint) {
  const node = nodes.value.find(node => node.id === id)
  if (node && canPlaceGraphNode(nodes.value, node, point.x, point.y, 12)) positions.value.set(id, point)
}

const canvasProps = computed(() => ({
  nodes: nodes.value,
  edges: edges.value,
  activeNodeId: props.selectedNode,
  activeEdgeKey: props.selectedRelation,
  editable: true,
  ontology: true,
  onSelect: (id: string) => emit('selectNode', id),
  onSelectEdge: (id: string) => emit('selectRelation', id),
  onClearSelection: () => emit('clearSelection'),
  onMove: moveNode,
}))

watch(() => props.documentKey, () => positions.value.clear())
watch([() => props.documentKey, () => props.nodeTypes, () => props.relationTypes], () => {
  pageCanvas.value?.centerGraph(true, 1)
}, { flush: 'post' })

async function openFullscreen() {
  fullscreen.value = true
  await nextTick()
  dialog.value?.showModal()
}
</script>

<template>
  <div class="fault-ontology">
    <div class="graph-legend">
      <GraphZoomControls :canvas="pageCanvas" />
      <span><i class="legend-ring"></i>当前焦点</span>
      <button type="button" class="graph-fullscreen" aria-haspopup="dialog" @click="openFullscreen">全屏查看图谱</button>
    </div>
    <div class="graph-board">
      <GraphCanvas ref="pageCanvas" v-bind="canvasProps" aria-label="本体关系图" />
    </div>
    <dialog v-if="fullscreen" ref="dialog" class="zoom-dialog" aria-label="本体全屏视图" @close="fullscreen = false">
      <GraphCanvas ref="zoomCanvas" v-bind="canvasProps" fullscreen />
      <GraphZoomControls :canvas="zoomCanvas" fullscreen @close="dialog?.close()" />
    </dialog>
  </div>
</template>

<style scoped src="./graphCanvasControls.css"></style>
<style scoped>
.fault-ontology {
  display: grid;
  grid-template-rows: auto minmax(0, 1fr);
  min-height: 0;
  min-width: 0;
  padding: 12px 16px 16px;
}
</style>
