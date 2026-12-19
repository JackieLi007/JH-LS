<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import { getOntology, listOntologies, saveOntology } from '@/api/ontologies'
import type { OntologyAttribute, OntologyDetail, OntologyNodeType, OntologyRelationType, OntologySummary, OntologyVersion } from '@/api/ontologies'
import OntologyCanvas from '@/components/OntologyCanvas.vue'
import FaultOntologyCanvas from '@/components/FaultOntologyCanvas.vue'
import { FAULT_ONTOLOGY_NAME } from '@/components/faultOntology'

const catalog = ref<OntologySummary[]>([])
const versions = ref<OntologyVersion[]>([])
const ontologyId = ref('')
const version = ref(0)
const latestVersion = ref(0)
const name = ref('')
const nameInput = ref<HTMLInputElement>()
const nodeTypes = ref<OntologyNodeType[]>([])
const relationTypes = ref<OntologyRelationType[]>([])
const documentKey = ref(0)
const useFaultLayout = ref(false)
const working = ref(false)
const catalogLoading = ref(false)
const catalogError = ref('')
const error = ref('')
const status = ref('')
const formError = ref('')
const panel = ref<'node' | 'relation'>('node')
const selectedNode = ref('')
const selectedRelation = ref('')
const relationFilter = ref('')
const nodeTypeName = ref('')
const attributeDrafts = ref<(OntologyAttribute & { id: string })[]>([])
const relationName = ref('')
const source = ref('')
const target = ref('')

const definition = computed(() => ({
  name: name.value.trim(), nodeTypes: nodeTypes.value, relationTypes: relationTypes.value,
}))
const baseline = ref(JSON.stringify(definition.value))
const dirty = computed(() => baseline.value !== JSON.stringify(definition.value))
const historical = computed(() => version.value < latestVersion.value)
const typeOrder = computed(() => nodeTypes.value.map((node) => node.id))
const nodeById = computed(() => new Map(nodeTypes.value.map((node) => [node.id, node])))
const nodeAttributes = computed(() => attributeDrafts.value
  .map(({ name, type }) => ({ name: name.trim(), type: type.trim() }))
  .filter(({ name, type }) => name || type))
const pendingNode = computed(() => {
  const selected = nodeById.value.get(selectedNode.value)
  return nodeTypeName.value.trim() !== (selected?.name ?? '')
    || JSON.stringify(nodeAttributes.value) !== JSON.stringify(selected?.attributes ?? [])
})
const pendingRelation = computed(() => {
  const selected = relationTypes.value.find((relation) => relation.id === selectedRelation.value)
  return relationName.value.trim() !== (selected?.name ?? '')
    || source.value !== (selected?.sourceType ?? '') || target.value !== (selected?.targetType ?? '')
})
const unsaved = computed(() => dirty.value || pendingNode.value || pendingRelation.value)
const relationNames = computed(() => [...new Set(relationTypes.value.map((relation) => relation.name))])
const visibleRelations = computed(() => relationFilter.value
  ? relationTypes.value.filter((relation) => relation.name === relationFilter.value)
  : relationTypes.value)
const visibleNodes = computed(() => {
  if (!relationFilter.value) return nodeTypes.value
  const ids = new Set(visibleRelations.value.flatMap((relation) => [relation.sourceType, relation.targetType]))
  return nodeTypes.value.filter((node) => ids.has(node.id))
})
const dateFormat = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'short' })

watch(relationNames, (names) => {
  if (relationFilter.value && !names.includes(relationFilter.value)) relationFilter.value = ''
})

function resetNode() {
  selectedNode.value = ''
  nodeTypeName.value = ''
  attributeDrafts.value = []
  formError.value = ''
}

function resetRelation() {
  selectedRelation.value = ''
  relationName.value = ''
  source.value = ''
  target.value = ''
  formError.value = ''
}

function clearSelection() {
  if (selectedNode.value) resetNode()
  if (selectedRelation.value) resetRelation()
}

function openCreatePanel(next: 'node' | 'relation') {
  clearSelection()
  panel.value = next
  formError.value = ''
}

watch([visibleNodes, visibleRelations], ([visibleTypes, visibleEdges]) => {
  if (selectedNode.value && !visibleTypes.some((item) => item.id === selectedNode.value)) resetNode()
  if (selectedRelation.value && !visibleEdges.some((item) => item.id === selectedRelation.value)) resetRelation()
})

function selectNode(id: string) {
  const node = nodeById.value.get(id)
  if (!node || working.value || selectedNode.value === id) return
  resetRelation()
  panel.value = 'node'
  selectedNode.value = id
  nodeTypeName.value = node.name
  attributeDrafts.value = (node.attributes ?? []).map((attribute) => ({ ...attribute, id: newId() }))
  formError.value = ''
}

function selectRelation(id: string) {
  const relation = relationTypes.value.find((item) => item.id === id)
  if (!relation || working.value) return
  resetNode()
  panel.value = 'relation'
  selectedRelation.value = id
  relationName.value = relation.name
  source.value = relation.sourceType
  target.value = relation.targetType
}

function newId() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, '0')).join('')
}

function addAttribute() {
  attributeDrafts.value.push({ id: newId(), name: '', type: '' })
}

function removeAttribute(id: string) {
  attributeDrafts.value = attributeDrafts.value.filter((attribute) => attribute.id !== id)
}

function applyNode() {
  if (working.value) return false
  const name = nodeTypeName.value.trim()
  const attributes = nodeAttributes.value
  if (!name) {
    formError.value = '请输入节点类型名称。'
    return false
  }
  if (attributes.some((attribute) => !attribute.name || !attribute.type)) {
    formError.value = '请填写每项属性的名称和类型。'
    return false
  }
  if (new Set(attributes.map((attribute) => attribute.name.toLowerCase())).size !== attributes.length) {
    formError.value = '同一节点类型的属性名称不能重复。'
    return false
  }
  const node = { id: selectedNode.value || newId(), name, ...(attributes.length ? { attributes } : {}) }
  if (nodeTypes.value.some((item) => item.id !== node.id && item.name.toLowerCase() === node.name.toLowerCase())) {
    formError.value = '节点类型名称不能重复。'
    return false
  }
  if (selectedNode.value) {
    nodeTypes.value = nodeTypes.value.map((item) => item.id === node.id ? node : item)
    nodeTypeName.value = name
  } else {
    nodeTypes.value = [...nodeTypes.value, node]
    resetNode()
  }
  formError.value = ''
  status.value = ''
  return true
}

function removeNode() {
  const id = selectedNode.value
  if (working.value || !id) return
  nodeTypes.value = nodeTypes.value.filter((node) => node.id !== id)
  relationTypes.value = relationTypes.value.filter((relation) => relation.sourceType !== id && relation.targetType !== id)
  if (source.value === id || target.value === id) resetRelation()
  resetNode()
  status.value = ''
}

function applyRelation() {
  if (working.value) return false
  const relation = {
    id: selectedRelation.value || newId(),
    name: relationName.value.trim(),
    sourceType: source.value,
    targetType: target.value,
  }
  if (!relation.name || !nodeById.value.has(relation.sourceType) || !nodeById.value.has(relation.targetType)) {
    formError.value = '请输入关系类型名称并选择起点和终点类型。'
    return false
  }
  if (relationTypes.value.some((item) =>
    item.id !== relation.id && item.name === relation.name
    && item.sourceType === relation.sourceType && item.targetType === relation.targetType,
  )) {
    formError.value = '相同起点类型、终点类型和名称的关系已存在。'
    return false
  }
  if (selectedRelation.value) {
    relationTypes.value = relationTypes.value.map((item) => item.id === relation.id ? relation : item)
    relationName.value = relation.name
  } else {
    relationTypes.value = [...relationTypes.value, relation]
    resetRelation()
  }
  formError.value = ''
  status.value = ''
  return true
}

function removeRelation() {
  if (working.value || !selectedRelation.value) return
  relationTypes.value = relationTypes.value.filter((item) => item.id !== selectedRelation.value)
  resetRelation()
  status.value = ''
}

function allowSwitch() {
  return !unsaved.value || window.confirm('当前本体有未保存的修改。要放弃这些修改吗？')
}

function beforeUnload(event: BeforeUnloadEvent) {
  if (!unsaved.value) return
  event.preventDefault()
  event.returnValue = true
}

function resetEditor() {
  documentKey.value++
  relationFilter.value = ''
  resetNode()
  resetRelation()
  panel.value = 'node'
  status.value = ''
  error.value = ''
}

async function newOntology() {
  if (working.value || !allowSwitch()) return
  useFaultLayout.value = false
  ontologyId.value = ''
  versions.value = []
  latestVersion.value = 0
  version.value = 0
  name.value = ''
  nodeTypes.value = []
  relationTypes.value = []
  baseline.value = JSON.stringify(definition.value)
  resetEditor()
  await nextTick()
  nameInput.value?.focus()
}

function loadDocument(result: OntologyDetail, resetCanvas: boolean) {
  useFaultLayout.value = result.name === FAULT_ONTOLOGY_NAME
  ontologyId.value = result.id
  name.value = result.name
  latestVersion.value = result.latestVersion
  version.value = result.version.number
  versions.value = result.versions
  nodeTypes.value = result.version.nodeTypes
  relationTypes.value = result.version.relationTypes
  baseline.value = JSON.stringify(definition.value)
  if (resetCanvas) resetEditor()
}

function describeError(reason: unknown) {
  return reason instanceof Error ? reason.message : '操作失败，请重试。'
}

async function loadCatalog() {
  if (catalogLoading.value) return
  catalogLoading.value = true
  catalogError.value = ''
  try {
    const result = await listOntologies()
    const entries = new Map(result.map((item) => [item.id, item]))
    for (const item of catalog.value) {
      if (item.latestVersion > (entries.get(item.id)?.latestVersion ?? 0)) entries.set(item.id, item)
    }
    catalog.value = [...entries.values()].sort((left, right) => right.updatedAt.localeCompare(left.updatedAt))
  } catch (reason) {
    catalogError.value = describeError(reason)
  } finally {
    catalogLoading.value = false
  }
}

async function openOntology(id: string, requestedVersion?: number) {
  if (!id || working.value || !allowSwitch()) return
  working.value = true
  status.value = ''
  error.value = ''
  try {
    const result = await getOntology(id, requestedVersion)
    loadDocument(result, true)
  } catch (reason) {
    error.value = describeError(reason)
  } finally {
    working.value = false
  }
}

function chooseOntology(event: Event) {
  const select = event.target as HTMLSelectElement
  const nextId = select.value
  select.value = ontologyId.value
  if (nextId) void openOntology(nextId)
  else newOntology()
}

function chooseVersion(event: Event) {
  const select = event.target as HTMLSelectElement
  const nextVersion = Number(select.value)
  select.value = String(version.value)
  void openOntology(ontologyId.value, nextVersion)
}

async function save() {
  if (working.value || !definition.value.name || (!unsaved.value && !historical.value)) return
  if (pendingNode.value && !applyNode()) {
    panel.value = 'node'
    return
  }
  if (pendingRelation.value && !applyRelation()) {
    panel.value = 'relation'
    return
  }
  working.value = true
  status.value = ''
  error.value = ''
  try {
    const result = await saveOntology(definition.value, ontologyId.value
      ? { id: ontologyId.value, expectedVersion: latestVersion.value }
      : undefined)
    loadDocument(result, false)
    const { id, name, latestVersion: latest, updatedAt } = result
    catalog.value = [{ id, name, latestVersion: latest, updatedAt }, ...catalog.value.filter((item) => item.id !== id)]
    status.value = `已保存 V${latest}`
  } catch (reason) {
    error.value = describeError(reason)
  } finally {
    working.value = false
  }
}

onMounted(() => {
  window.addEventListener('beforeunload', beforeUnload)
  void loadCatalog()
})
onBeforeUnmount(() => window.removeEventListener('beforeunload', beforeUnload))
onBeforeRouteLeave(allowSwitch)
</script>

<template>
  <div class="builder">
    <section class="workspace-bar" aria-label="本体文件">
      <div class="open-controls">
        <label>
          <span>打开本体</span>
          <select :value="ontologyId" :disabled="working || catalogLoading" @change="chooseOntology">
            <option value="" disabled>{{ catalogLoading ? '正在读取本体…' : '未保存的本体' }}</option>
            <option v-for="item in catalog" :key="item.id" :value="item.id">{{ item.name }}</option>
          </select>
        </label>
        <label>
          <span>编辑版本</span>
          <select :value="version" :disabled="working || !versions.length" @change="chooseVersion">
            <option v-if="!versions.length" :value="0">尚未保存</option>
            <option v-for="item in versions" :key="item.number" :value="item.number">
              V{{ item.number }}{{ item.number === latestVersion ? ' · 最新' : '' }} · {{ dateFormat.format(new Date(item.savedAt)) }}
            </option>
          </select>
        </label>
        <button type="button" class="button secondary" :disabled="working" @click="newOntology">新建本体</button>
      </div>
      <form class="save-controls" @submit.prevent="save">
        <label>
          <span>本体名称</span>
          <input ref="nameInput" v-model="name" type="text" maxlength="120" placeholder="输入本体名称" required :disabled="working">
        </label>
        <button
          type="submit"
          class="button primary"
          :disabled="working || !name.trim() || (!unsaved && !historical)"
        >{{ ontologyId ? '保存新版本' : '保存本体' }}</button>
      </form>
    </section>

    <div v-if="catalogError || error" class="error-banner" role="alert">
      <span>{{ error || catalogError }}</span>
      <button v-if="error && ontologyId" type="button" class="text-button" :disabled="working" @click="openOntology(ontologyId)">重新打开</button>
      <button v-if="catalogError" type="button" class="text-button" :disabled="catalogLoading" @click="loadCatalog">重试读取列表</button>
    </div>

    <div class="work-area">
      <section class="canvas-panel" aria-labelledby="canvas-title">
        <header class="panel-heading">
          <div>
            <h3 id="canvas-title">本体视图</h3>
            <p>{{ nodeTypes.length }} 种节点类型 · {{ relationTypes.length }} 项关系类型定义</p>
          </div>
          <div class="canvas-heading-actions">
            <span class="save-status" :class="{ pending: unsaved }" role="status">
              {{ working ? '正在处理…' : unsaved ? '有未保存的修改' : status || (historical ? `正在编辑历史版本 V${version}` : version ? `当前版本 V${version}` : '新建本体') }}
            </span>
            <select v-if="relationNames.length" v-model="relationFilter" class="relation-filter" aria-label="筛选关系">
              <option value="">全部关系</option>
              <option v-for="label in relationNames" :key="label" :value="label">{{ label }}</option>
            </select>
          </div>
        </header>
        <component
          :is="useFaultLayout && nodeTypes.length ? FaultOntologyCanvas : OntologyCanvas"
          :node-types="visibleNodes"
          :type-order="typeOrder"
          :relation-types="visibleRelations"
          :selected-node="selectedNode"
          :selected-relation="selectedRelation"
          :document-key="documentKey"
          @select-node="selectNode"
          @select-relation="selectRelation"
          @clear-selection="clearSelection"
        />
      </section>

      <section class="inspector" aria-label="编辑节点类型和关系类型">
        <div class="panel-tabs" role="group" aria-label="编辑对象">
          <button type="button" :aria-pressed="panel === 'node'" @click="openCreatePanel('node')">节点类型</button>
          <button type="button" :aria-pressed="panel === 'relation'" @click="openCreatePanel('relation')">关系类型</button>
        </div>
        <div v-if="panel === 'node'" class="inspector-content">
          <div class="editor-heading">
            <h3>{{ selectedNode ? '编辑节点类型' : '定义节点类型' }}</h3>
            <button v-if="selectedNode" type="button" class="text-button" :disabled="working" @click="resetNode">新建节点类型</button>
          </div>
          <form class="editor-form" @submit.prevent="applyNode">
            <label>
              <span>类型名称</span>
              <input v-model="nodeTypeName" type="text" placeholder="输入节点类型名称" maxlength="120" required :disabled="working">
            </label>
            <fieldset class="attributes">
              <legend>属性定义</legend>
              <div v-for="(attribute, index) in attributeDrafts" :key="attribute.id" class="attribute-row">
                <label>
                  <span>属性名称</span>
                  <input v-model="attribute.name" type="text" maxlength="120" placeholder="输入名称" :aria-label="`属性名称 ${index + 1}`" :disabled="working">
                </label>
                <label>
                  <span>属性类型</span>
                  <input v-model="attribute.type" type="text" maxlength="120" placeholder="选择或输入" list="ontology-attribute-types" :aria-label="`属性类型 ${index + 1}`" :disabled="working">
                </label>
                <button type="button" class="text-button danger" :aria-label="`删除属性 ${index + 1}`" :disabled="working" @click="removeAttribute(attribute.id)">删除</button>
              </div>
              <datalist id="ontology-attribute-types">
                <option value="文本" />
                <option value="整数" />
                <option value="小数" />
                <option value="布尔" />
                <option value="日期" />
              </datalist>
              <button type="button" class="text-button" :disabled="working" @click="addAttribute">+ 添加属性</button>
            </fieldset>
            <p v-if="formError" class="form-error" role="alert">{{ formError }}</p>
            <div class="editor-actions">
              <button type="submit" class="button secondary" :disabled="working || !nodeTypeName.trim()">
                {{ selectedNode ? '应用类型修改' : '添加节点类型' }}
              </button>
              <button v-if="selectedNode" type="button" class="text-button danger" :disabled="working" @click="removeNode">删除类型</button>
            </div>
          </form>
          <ul v-if="nodeTypes.length" class="item-list" aria-label="节点类型列表">
            <li v-for="node in nodeTypes" :key="node.id" :class="{ selected: selectedNode === node.id }">
              <strong>{{ node.name }}</strong>
              <small v-if="node.attributes?.length">{{ node.attributes.length }} 项属性</small>
            </li>
          </ul>
        </div>

        <div v-else class="inspector-content">
          <div class="editor-heading">
            <h3>{{ selectedRelation ? '编辑关系类型' : '定义关系类型' }}</h3>
            <button v-if="selectedRelation" type="button" class="text-button" :disabled="working" @click="resetRelation">新建关系类型</button>
          </div>
          <form class="editor-form" @submit.prevent="applyRelation">
            <label>
              <span>关系类型名称</span>
              <input v-model="relationName" type="text" placeholder="输入关系类型名称" maxlength="120" required :disabled="working">
            </label>
            <div class="endpoint-fields">
              <label>
                <span>起点类型</span>
                <select v-model="source" required :disabled="working || !nodeTypes.length">
                  <option value="" disabled>选择起点类型</option>
                  <option v-for="node in nodeTypes" :key="node.id" :value="node.id">{{ node.name }}</option>
                </select>
              </label>
              <label>
                <span>终点类型</span>
                <select v-model="target" required :disabled="working || !nodeTypes.length">
                  <option value="" disabled>选择终点类型</option>
                  <option v-for="node in nodeTypes" :key="node.id" :value="node.id">{{ node.name }}</option>
                </select>
              </label>
            </div>
            <p v-if="formError" class="form-error" role="alert">{{ formError }}</p>
            <div class="editor-actions">
              <button type="submit" class="button secondary" :disabled="working || !relationName.trim() || !source || !target">
                {{ selectedRelation ? '应用类型修改' : '添加关系类型' }}
              </button>
              <button v-if="selectedRelation" type="button" class="text-button danger" :disabled="working" @click="removeRelation">删除类型</button>
            </div>
          </form>
          <ul v-if="relationTypes.length" class="item-list" aria-label="关系类型列表">
            <li v-for="relation in relationTypes" :key="relation.id" :class="{ selected: selectedRelation === relation.id }">
              <strong>{{ relation.name }}</strong>
              <small>{{ nodeById.get(relation.sourceType)?.name }} → {{ nodeById.get(relation.targetType)?.name }}</small>
            </li>
          </ul>
        </div>
      </section>
    </div>
  </div>
</template>

<style scoped>
.builder {
  --stroke: #d6e4ed;
  --ink: #153951;
  --muted: #506b80;
  height: 100%;
  min-height: 0;
  overflow: auto;
  display: flex;
  flex-direction: column;
  gap: 12px;
  color: var(--ink);
}

.workspace-bar, .canvas-panel, .inspector {
  background: #fff;
  border: 1px solid var(--stroke);
  border-radius: 12px;
  min-width: 0;
}

.workspace-bar, .open-controls, .save-controls, .editor-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 9px;
}

.workspace-bar { padding: 8px 12px; column-gap: 14px; }
.open-controls { flex: 0 1 auto; }
.save-controls { flex: 1 1 245px; flex-wrap: nowrap; }
.workspace-bar label { display: flex; align-items: center; gap: 7px; white-space: nowrap; }
.open-controls select { width: 180px; }
.save-controls label { flex: 1; }
.workspace-bar input, .workspace-bar select, .workspace-bar .button { height: 34px; min-height: 34px; }
label { display: grid; gap: 5px; min-width: 0; font-size: 12px; font-weight: 700; color: #38566c; }
input, select, button { font: inherit; }
input, select {
  width: 100%;
  min-width: 0;
  height: 38px;
  padding: 0 9px;
  border: 1px solid #bfcfdd;
  border-radius: 7px;
  background: #fff;
  color: var(--ink);
  font-size: 13px;
  font-weight: 500;
}

input::placeholder { color: #647c8f; }
input:focus, select:focus, button:focus-visible { outline: 2px solid #287d9b; outline-offset: 2px; }
button:disabled, input:disabled, select:disabled { opacity: .55; cursor: default; }
.button {
  min-height: 38px;
  padding: 0 12px;
  border: 1px solid transparent;
  border-radius: 7px;
  font-size: 13px;
  font-weight: 700;
  cursor: pointer;
  white-space: nowrap;
}

.primary { background: #165b75; color: #fff; }
.primary:hover:not(:disabled) { background: #10465c; }
.quiet { background: #f7fafc; color: #244f69; border-color: #cbdce8; }
.secondary { background: #e7f3f2; color: #155b55; border-color: #c0dfda; }
.quiet:hover:not(:disabled), .secondary:hover:not(:disabled) { filter: brightness(.96); }
.text-button { padding: 3px 0; border: 0; background: transparent; color: #1c617e; font-size: 12px; font-weight: 700; cursor: pointer; }
.text-button:hover:not(:disabled) { text-decoration: underline; }
.danger { color: #a92e3a; }
.error-banner, .form-error { color: #9b2536; font-size: 13px; }
.error-banner { display: flex; gap: 12px; align-items: center; padding: 8px 13px; border: 1px solid #efc7ce; border-radius: 8px; background: #fff7f8; }
.form-error { margin: 0; }

.work-area {
  flex: 1;
  min-height: 480px;
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(260px, 310px);
  gap: 12px;
}

.canvas-panel, .inspector { display: grid; grid-template-rows: auto minmax(0, 1fr); overflow: hidden; }
.panel-heading { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; padding: 13px 16px; border-bottom: 1px solid var(--stroke); }
.canvas-heading-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
.relation-filter { width: 126px; height: 32px; }
h3 { margin: 0; font-size: 16px; }
.panel-heading p { margin: 4px 0 0; color: var(--muted); font-size: 12px; }
.save-status { color: #3d6679; font-size: 12px; font-weight: 700; }
.save-status.pending { color: #885712; }
.panel-tabs { display: flex; gap: 18px; padding: 0 15px; border-bottom: 1px solid var(--stroke); }
.panel-tabs button { padding: 13px 6px 10px; border: 0; border-bottom: 3px solid transparent; background: transparent; color: var(--muted); font-size: 14px; font-weight: 700; cursor: pointer; }
.panel-tabs button[aria-pressed="true"] { color: #155d59; border-color: #25827b; }
.inspector-content { padding: 15px; overflow: auto; }
.editor-heading { display: flex; justify-content: space-between; align-items: center; gap: 6px; margin-bottom: 13px; }
.editor-form { display: grid; gap: 11px; }
.attributes { display: grid; gap: 9px; margin: 0; padding: 8px 10px 10px; min-width: 0; border: 1px solid var(--stroke); border-radius: 7px; }
.attributes legend { padding: 0 4px; color: #38566c; font-size: 12px; font-weight: 700; }
.attributes > button { justify-self: start; }
.attribute-row { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, .82fr) auto; align-items: end; gap: 7px; }
.attribute-row button { padding: 0 2px; height: 38px; }
.editor-actions { align-items: center; }
.endpoint-fields { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
.item-list { display: grid; gap: 6px; margin: 16px 0 0; padding: 12px 0 0; list-style: none; border-top: 1px solid var(--stroke); }
.item-list li { display: flex; flex-wrap: wrap; gap: 4px 8px; align-items: baseline; justify-content: space-between; min-width: 0; padding: 8px; overflow-wrap: anywhere; border: 1px solid #e0eaf0; border-radius: 6px; background: #f7fafc; color: #234b63; font-size: 13px; }
.item-list li.selected { border-color: #81b0a9; background: #eef8f6; }
.item-list small { color: var(--muted); }

@media (max-width: 700px) {
  .work-area { grid-template-columns: minmax(0, 1fr); }
  .canvas-panel { min-height: 405px; }
  .inspector { min-height: 300px; }
  .inspector-content { max-height: 550px; }
}

@media (max-width: 470px) {
  .open-controls label { flex: 1 1 150px; }
  .open-controls select { flex: 1; width: auto; }
  .workspace-bar { gap: 7px; }
}
</style>
