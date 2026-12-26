import { requestJson } from './api/client.js?v=20261219-progress';
import { sourceMeta } from './config/sourceMeta.js';
import { state } from './state/store.js';
import { buildStatusText, completedProgress, graphBuildError, importProgress, progressMarkup } from './lib/graphBuild.js?v=table-recall-1';
import { mappingMarkup, refreshBindings, confirmationPayload } from './lib/ontologyTables.js?v=table-recall-1';
import { bindVersionComparison } from './lib/versionCompare.js';

const T = {
  pageOntology: '\u672c\u4f53\u6784\u5efa',
  pageExtract: '\u77e5\u8bc6\u62bd\u53d6',
  pageVersion: '\u7248\u672c\u7ba1\u7406',
  system: '\u667a\u80fd\u6392\u6545\u77e5\u8bc6\u56fe\u8c31\u7cfb\u7edf',
  frontDesk: '\u524d\u7aef\u5de5\u4f5c\u53f0',
  apiConnected: 'API \u5df2\u8fde\u63a5',
  operator: '\u5de5\u7a0b\u7ba1\u7406\u5458',
  relationSummaryTitle: '\u76f8\u5173\u5173\u7cfb\u6982\u89c8',
  relationSummaryOpen: '\u5c55\u5f00\u67e5\u770b',
  relationSummaryClose: '\u6536\u8d77',
  extractTitle: '\u591a\u6e90\u77e5\u8bc6\u62bd\u53d6\u5de5\u4f5c\u53f0',
  extractCompactTitle: '',
  extractDesc: '\u652f\u6301\u6587\u6863\u3001\u8868\u683c\u548c\u56fe\u50cf\u89e3\u6790\uff0c\u5148\u751f\u6210\u89e3\u6790\u9884\u89c8\u4e0e\u5b57\u6bb5\u6620\u5c04\uff0c\u518d\u8fdb\u884c\u77e5\u8bc6\u62bd\u53d6\u3002',
  extractSourceType: '\u89e3\u6790\u6e90',
  extractPrimaryFile: '\u4e3b\u6587\u4ef6',
  extractExtraFile: '\u9644\u52a0\u8868\u683c',
  extractChooseFile: '\u9009\u62e9\u6587\u4ef6',
  extractChooseExtra: '\u9009\u62e9\u9644\u52a0\u8868\u683c',
  extractNoFile: '\u672a\u9009\u62e9\u6587\u4ef6',
  extractRun: '\u6267\u884c\u77e5\u8bc6\u62bd\u53d6',
  extractReset: '\u91cd\u7f6e\u5f53\u524d\u8868\u5355',
  extractMappingTitle: '\u5b57\u6bb5\u6620\u5c04',
  extractSummaryTitle: '\u62bd\u53d6\u6982\u89c8',
  extractStatsTitle: '\u7edf\u8ba1\u6982\u89c8',
  extractCountsTriples: '\u4e09\u5143\u7ec4',
  extractCountsEntities: '\u5b9e\u4f53',
  extractCountsRelations: '\u5173\u7cfb',
  extractCountsNodes: '\u8282\u70b9\u6570',
  extractCountsEdges: '\u5173\u7cfb\u6570',
  extractResultsTitle: '\u62bd\u53d6\u7ed3\u679c',
  extractEntityResults: '\u5b9e\u4f53\u5217\u8868',
  extractRelationResults: '\u5173\u7cfb\u7edf\u8ba1',
  extractTripleResults: '\u4e09\u5143\u7ec4\u5217\u8868',
  extractSampleEntities: '\u5b9e\u4f53\u793a\u4f8b',
  extractSampleTriples: '\u4e09\u5143\u7ec4\u793a\u4f8b',
  extractNeedPrimary: '\u8bf7\u5148\u9009\u62e9\u4e3b\u6587\u4ef6',
  extracting: '\u6b63\u5728\u62bd\u53d6...',
  extractNoPreview: '\u5c1a\u672a\u751f\u6210\u89e3\u6790\u9884\u89c8',
  extractNoResult: '\u5c1a\u672a\u6267\u884c\u77e5\u8bc6\u62bd\u53d6',
  extractFileLabel: '\u5f53\u524d\u6587\u4ef6',
  extractRowCount: '\u89e3\u6790\u884c\u6570',
  extractMainTitle: '\u4e0a\u4f20\u6e90\u6587\u4ef6',
  extractReadyHint: '\u4e3b\u8868\u5df2\u4e0a\u4f20\uff0c\u53ef\u76f4\u63a5\u5f00\u59cb\u89e3\u6790\uff0c\u6216\u7ee7\u7eed\u4e0a\u4f20\u65b0\u8868\u683c\u3002',
  extractWaitingHint: '\u8bf7\u5148\u9009\u62e9\u9700\u8981\u89e3\u6790\u7684\u6587\u4ef6\u3002',
  extractPrimaryRole: '\u4f5c\u4e3a\u4e3b\u8868\u53c2\u4e0e\u89e3\u6790',
  extractContinueUpload: '\u6279\u91cf\u9009\u62e9\u8868\u683c',
  extractGeneratedOnly: '\u751f\u6210\u9884\u89c8\u6216\u62bd\u53d6\u540e\uff0c\u4e0b\u65b9\u624d\u4f1a\u663e\u793a\u6620\u5c04\u548c\u7ed3\u679c\u3002',
  extractActionText: '\u63d0\u53d6\u6587\u5b57',
  extractMoreActions: '\u66f4\u591a\u529f\u80fd',
  extractBatchHint: '\u6279\u91cf\u4e0a\u4f20\u548c\u89e3\u6790Excel\u8868\u683c',
  extractBatchFiles: '\u6279\u91cf\u8868\u683c',
  extractBatchCount: '\u5df2\u9009\u8868\u683c',
  extractPrimaryBatchRole: '\u7b2c\u4e00\u4e2a\u6587\u4ef6\u4f5c\u4e3a\u4e3b\u8868\uff0c\u5176\u4f59\u6587\u4ef6\u4f5c\u4e3a\u6279\u91cf\u8865\u5145\u8868\u683c',
  initFailed: '\u521d\u59cb\u5316\u5931\u8d25\uff1a',
};

const baseState = {
  currentPage: 'extract',
  sourceType: 'table',
  linkKnowledge: true,
  parseConfig: null,
  extractionResult: null,
  selectedFileName: '',
  selectedFile: null,
  selectedFiles: [],
  imagePreviewUrl: '',
  extraTableFiles: [],
  extraTableFileName: '',
  extraTableFile: null,
  versioning: {
    versions: [],
    compareIds: [],
    total: 0,
    saveAsNames: {},
    loaded: false,
    loading: false,
    rollbacking: false,
    savingVersionId: '',
    saveAsResult: null,
    error: '',
    lastRollback: null,
  },
  loading: false,
  importProgress: null,
  ontologies: [],
  ontologyId: '',
  ontologiesLoading: false,
  ontologyError: '',
  tablePreviews: [],
  tableCompleted: false,
};

function formatVersionTime(timestamp) {
  try {
    return new Date(timestamp).toLocaleString('zh-CN', {
      hour12: false,
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
    });
  } catch {
    return '';
  }
}

function escapeHtml(value = '') {
  return String(value)
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

function clearImagePreview() {
  if (state.imagePreviewUrl) URL.revokeObjectURL(state.imagePreviewUrl);
  state.imagePreviewUrl = '';
}

function setImagePreview(file) {
  clearImagePreview();
  state.imagePreviewUrl = file ? URL.createObjectURL(file) : '';
}

function sourceHint(type) {
  return sourceMeta[type]?.hint || '';
}

function mergeExtractionResults(results = [], sourceType = 'table') {
  if (results.length === 1) return results[0] || null;
  const entityMap = new Map();
  const relationCount = new Map();
  const tripleRows = [];

  results.forEach((result) => {
    (result?.entities || []).forEach((item) => {
      const key = item.id || `${item.name}__${item.type}__${item.scope || ''}`;
      if (!entityMap.has(key)) entityMap.set(key, item);
    });
    (result?.relations || []).forEach((item) => {
      relationCount.set(item.name, (relationCount.get(item.name) || 0) + Number(item.count || 0));
    });
    for (const item of (result?.tripleRows || [])) {
      tripleRows.push(item);
    }
  });

  return {
    fileName: sourceType === 'table' ? `批量表格（${results.length}）` : (results[0]?.fileName || ''),
    sourceType,
    entities: [...entityMap.values()],
    relations: [...relationCount.entries()].map(([name, count]) => ({ name, count })),
    tripleRows,
    rowReport: {
      inputRows: results.reduce((sum, item) => sum + (item.rowReport?.inputRows || 0), 0),
      retainedRows: results.reduce((sum, item) => sum + (item.rowReport?.retainedRows || 0), 0),
      skippedRows: results.reduce((sum, item) => sum + (item.rowReport?.skippedRows || 0), 0),
      issueRows: results.reduce((sum, item) => sum + (item.rowReport?.issueRows || 0), 0),
      rows: results.flatMap((item) => (item.rowReport?.rows || []).map((row) => ({ ...row, fileName: item.fileName }))),
    },
    appliedMappings: [],
    counts: {
      triples: tripleRows.length,
      entities: entityMap.size,
      relations: relationCount.size,
    },
  };
}

function kgExtractionCounts(result = {}) {
  const counts = result?.counts || {};
  return {
    entities: Number(counts.entities || (Array.isArray(result?.entities) ? result.entities.length : 0)),
    relations: Number(counts.relations || (Array.isArray(result?.relations) ? result.relations.length : 0)),
    triples: Number(counts.triples || (Array.isArray(result?.triples) ? result.triples.length : (Array.isArray(result?.tripleRows) ? result.tripleRows.length : 0))),
  };
}

function shouldBuildKgFromExtraction(result = null) {
  if (!result || result.error || result.kgBuild) return false;
  const counts = kgExtractionCounts(result);
  return Number(counts.triples || 0) > 0
    || Number(counts.entities || 0) > 0
    || (Array.isArray(result.tripleRows) && result.tripleRows.length > 0)
    || (Array.isArray(result.triples) && result.triples.length > 0)
    || (Array.isArray(result.entities) && result.entities.length > 0);
}

export function createApp(root, options = {}) {
  Object.assign(state, { ...baseState, ...state });
  if (['extract', 'versions'].includes(options.currentPage)) {
    state.currentPage = options.currentPage;
  }
  const embedded = Boolean(options.embedded);

  const pageTitle = () => ({
    extract: T.pageExtract,
    versions: T.pageVersion,
  }[state.currentPage] || T.pageExtract);

  const selectedGraph = () => state.graphs.find((item) => item.database === state.selectedGraphDatabase) || null;
  const versionMutationPending = () => Boolean(state.versioning.rollbacking || state.versioning.savingVersionId);
  const graphSelectionBusy = () => state.loading || state.graphsLoading || state.graphCreating || versionMutationPending();
  const graphRequestOptions = (options = {}) => {
    const database = String(state.selectedGraphDatabase || '').trim();
    if (!database) return options;
    return {
      ...options,
      headers: {
        ...(options.headers || {}),
        'X-KG-Database': database,
      },
    };
  };
  const requestGraphJson = (path, options = {}) => requestJson(path, graphRequestOptions(options));
  const importHeaders = () => {
    const bytes = window.crypto?.getRandomValues?.(new Uint8Array(16));
    return bytes ? { 'X-Import-ID': Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('') } : {};
  };
  const showImportError = (message, headers) => {
    const id = headers?.['X-Import-ID'];
    window.alert(message + (id ? '\n\n日志编号：' + id : ''));
  };
  const showStep = (stage, event = {}, file = {}) => {
    const progress = importProgress(stage, event, { linkKnowledge: state.linkKnowledge, ...file });
    if (progress.percent != null) progress.percent = Math.max(state.importProgress?.percent || 0, progress.percent);
    state.importProgress = progress;
    const label = root.querySelector('#extraction-step');
    if (label && label.textContent !== progress.step) label.textContent = progress.step;
    const detail = root.querySelector('#extraction-detail');
    if (detail) detail.textContent = progress.detail;
    const bar = root.querySelector('#extraction-progress');
    const percent = root.querySelector('#extraction-percent');
    if (bar && percent && progress.percent != null) {
      bar.value = progress.percent;
      percent.textContent = '约 ' + progress.percent + '%';
    }
  };
  const graphOptionMarkup = () => state.graphs.map((item) => `<option value="${escapeHtml(item.database)}" ${item.database === state.selectedGraphDatabase ? 'selected' : ''}>${escapeHtml(item.name)}${item.available === false ? '（不可用）' : ''}</option>`).join('');
  const graphPickerMarkup = ({ allowCreate = false, compact = false } = {}) => {
    const current = selectedGraph();
    return `<div class="graph-picker ${compact ? 'graph-picker--compact' : ''}">
      <div class="graph-picker__heading"><div><p class="panel__eyebrow">当前图谱</p><strong>${escapeHtml(current?.name || (state.graphsLoading ? '加载图谱列表中' : allowCreate ? '请先创建图谱' : '暂无可用图谱'))}</strong></div>${current ? `<span class="graph-picker__meta">${current.nodeCount || 0} 节点 / ${current.edgeCount || 0} 关系</span>` : ''}</div>
      <label class="graph-picker__field"><span class="field-label">存入/查看图谱</span><select id="graph-select" ${graphSelectionBusy() || !state.graphs.length ? 'disabled' : ''}>${state.graphs.length ? graphOptionMarkup() : '<option>暂无可用图谱</option>'}</select></label>
      ${allowCreate ? `<div class="graph-picker__create"><label><span class="field-label">新图谱名称</span><input id="graph-create-name" value="${escapeHtml(state.graphCreateName || '')}" maxlength="80" placeholder="例如：CZ-8A"></label><button class="secondary-btn" id="graph-create-btn" ${graphSelectionBusy() ? 'disabled' : ''}>${state.graphCreating ? '正在创建...' : '创建并选中'}</button></div>` : ''}
      ${state.graphError ? `<p class="graph-picker__error">${escapeHtml(state.graphError)}</p>` : ''}
    </div>`;
  };

  const setSelectedGraph = (database) => {
    if (database === state.selectedGraphDatabase) return;
    state.selectedGraphDatabase = database;
    if (database) localStorage.setItem('fmeafront-selected-graph', database);
    else localStorage.removeItem('fmeafront-selected-graph');
    state.versioning = { ...baseState.versioning, versions: [], saveAsNames: {} };
    state.tablePreviews = [];
    state.tableCompleted = false;
    state.linkKnowledge = true;
    state.extractionResult = null;
  };

  const fetchGraphs = async ({ renderAfter = true } = {}) => {
    state.graphsLoading = true;
    state.graphError = '';
    if (renderAfter) render();
    try {
      const result = await requestJson('/api/graphs');
      state.graphs = Array.isArray(result?.graphs) ? result.graphs : [];
      if (!selectedGraph()) {
        setSelectedGraph(String(result?.defaultDatabase || state.graphs[0]?.database || ''));
      }
    } catch (error) {
      state.graphError = error.message || '图谱列表读取失败';
    } finally {
      state.graphsLoading = false;
      if (renderAfter) render();
    }
  };

  const selectGraph = async (database) => {
    if (graphSelectionBusy() || !state.graphs.some((item) => item.database === database)) return;
    setSelectedGraph(database);
    render();
    if (state.currentPage === 'versions') await fetchKgVersions();
  };

  const createGraph = async () => {
    if (graphSelectionBusy()) return;
    const name = String(state.graphCreateName || '').trim();
    if (!name || state.graphCreating) return;
    state.graphCreating = true;
    state.graphError = '';
    render();
    try {
      const result = await requestJson('/api/graphs', {
        method: 'POST',
        body: JSON.stringify({ name }),
      });
      const database = String(result?.graph?.database || '').trim();
      state.graphCreateName = '';
      await fetchGraphs({ renderAfter: false });
      if (state.graphs.some((item) => item.database === database)) setSelectedGraph(database);
    } catch (error) {
      state.graphError = error.message || '图谱创建失败';
    } finally {
      state.graphCreating = false;
      render();
    }
  };

  const deleteGraph = async (database) => {
    if (graphSelectionBusy()) return;
    const target = state.graphs.find((item) => item.database === database);
    if (!target || target.isDefault) return;
    if (!window.confirm(`确定删除图谱“${target.name}”吗？该操作会永久删除图谱及其全部版本记录。`)) return;
    state.graphsLoading = true;
    state.graphError = '';
    render();
    try {
      await requestJson('/api/graphs/' + encodeURIComponent(database), { method: 'DELETE' });
      await fetchGraphs({ renderAfter: false });
      if (state.currentPage === 'versions') await fetchKgVersions();
    } catch (error) {
      state.graphError = error.message || '图谱删除失败';
    } finally {
      state.graphsLoading = false;
      render();
    }
  };

  const extractCounts = () => state.extractionResult?.counts || { triples: 0, entities: 0, relations: 0 };

  const fetchOntologies = async () => {
    state.ontologiesLoading = true;
    state.ontologyError = '';
    try {
      const result = await requestJson('/api/ontologies');
      state.ontologies = result.ontologies || [];
      if (!state.ontologies.some((item) => item.id === state.ontologyId)) state.ontologyId = '';
    } catch (error) {
      state.ontologyError = error.message || '本体列表读取失败';
    } finally {
      state.ontologiesLoading = false;
      render();
    }
  };

  const kgSourceText = (type = '') => ({
    table: '表格抽取',
    document: '文档抽取',
    image: '图片抽取',
    manual: '图谱展示',
  }[type] || type || '知识导入');

  const versionWriteText = (item = {}) => {
    const write = item.write || {};
    return [
      ['新增节点', write.createdNodes], ['新增关系', write.createdRelationships],
      ['修改节点', write.updatedNodes ?? write.matchedNodes], ['修改关系', write.updatedRelationships ?? write.matchedRelationships],
      ['删除节点', write.deletedNodes], ['删除关系', write.deletedRelationships],
    ].filter(([, count]) => count > 0).map(([label, count]) => label + ' ' + count).join('，') || '节点和关系无变化';
  };

  const versionDetails = (item) => {
    if (!item.changes) return '';
    const value = (v) => escapeHtml(v == null ? '（空）' : typeof v === 'string' ? v : JSON.stringify(v));
    const fields = item.changes.fields.map((field) =>
      `<li>${escapeHtml(field.node)} · ${escapeHtml(field.field)}　${value(field.before)} → ${value(field.after)}</li>`);
    const edges = item.changes.relationships.map((edge) =>
      `<li>${edge.created ? '新增' : '删除'}关系　${escapeHtml(edge.sourceName)} → ${escapeHtml(edge.relation)} → ${escapeHtml(edge.targetName)}</li>`);
    if (!fields.length && !edges.length) return '';
    return `<details class="version-details"><summary>查看变更明细</summary><ul>${fields.join('')}${edges.join('')}</ul></details>`;
  };

  const renderExtractClean = () => {
    if (state.currentPage !== 'extract') return '';
    const EXTRACT_SAMPLE_LIMIT = 20;
    if (!['table', 'document', 'image'].includes(state.sourceType)) state.sourceType = 'table';
    const isDocument = state.sourceType === 'document';
    const isImage = state.sourceType === 'image';
    const result = state.extractionResult;
    const counts = extractCounts();
    const relationRows = isImage ? [] : (result?.tripleRows || []);
    const relationSamples = [];
    const relationSampleKeys = new Set();
    for (const item of relationRows) {
      const key = `${item.subjectType}__${item.predicate}__${item.objectType}`;
      if (relationSampleKeys.has(key)) continue;
      relationSampleKeys.add(key);
      relationSamples.push({
        subject: item.subjectType || item.subject,
        predicate: item.predicate,
        object: item.objectType || item.object,
      });
      if (relationSamples.length >= EXTRACT_SAMPLE_LIMIT) break;
    }
    const relationSampleRows = relationSamples;
    const tripleRows = relationRows.slice(0, EXTRACT_SAMPLE_LIMIT);
    const selectedFiles = [state.selectedFile, ...(state.extraTableFiles || [])].filter(Boolean);
    const hasGeneratedContent = Boolean(result);
    const sourceLabels = { table: '表格抽取', document: '文档抽取', image: '图片抽取' };
    const sourceTabs = ['table', 'document', 'image'].map((type) => `<button class="tab-group__button ${state.sourceType === type ? 'tab-group__button--active' : ''}" data-source-type="${type}" ${state.loading ? 'disabled' : ''}>${sourceLabels[type]}</button>`).join('');
    const docSummary = result?.documentSummary || {};
    const imageSummary = result?.imageSummary || {};
    const imageRows = Array.isArray(result?.imageTableRows) ? result.imageTableRows : [];
    const imageName = imageSummary.imageName || imageSummary.drawingName || state.selectedFileName || '';
    const imageDisplayName = imageSummary.partName || imageName || '图片信息抽取结果';
    const imageSizeText = result?.width && result?.height
      ? `${result.width} x ${result.height}`
      : (result?.fileSize ? `${Math.ceil(result.fileSize / 1024)} KB` : '--');
    const resultScaleText = isDocument
      ? `${result?.charCount || 0} 字${result?.pageCount ? ` / ${result.pageCount} 页` : ''}`
      : (isImage ? imageSizeText : selectedFiles.length);
    const resultJsonPath = result?.tripleJsonPath || result?.documentJsonPath || result?.imageJsonPath || '';
    const resultExcelPath = result?.imageExcelPath || '';
    const docItemText = (item, keys) => {
      if (typeof item === 'string') return item;
      if (!item || typeof item !== 'object') return '';
      const texts = keys.map((key) => item[key]).filter((value) => String(value || '').trim()).map((value) => String(value).trim());
      return texts.length ? texts.join(' / ') : JSON.stringify(item);
    };
    const renderDocSummaryList = (title, items, keys) => {
      const rows = Array.isArray(items) ? items.slice(0, 5) : [];
      return `<article class="document-insight-card"><h4>${escapeHtml(title)}</h4>${rows.length ? `<ul>${rows.map((item) => `<li>${escapeHtml(docItemText(item, keys))}</li>`).join('')}</ul>` : `<p>暂无提取结果</p>`}</article>`;
    };
    const documentSummaryPanel = isDocument && result ? `<section class="panel">
      <div class="panel__header panel__header--compact"><div><p class="panel__eyebrow">文档知识</p><h3>${escapeHtml(docSummary.equipment || '说明书知识概括')}</h3></div></div>
      ${result.llmMessage ? `<div class="empty-state empty-state--compact">${escapeHtml(result.llmMessage)}</div>` : ''}
      <div class="document-insight-grid">
        ${renderDocSummaryList('功能', docSummary.functions, ['name', 'description'])}
        ${renderDocSummaryList('特点', docSummary.features, ['name', 'description'])}
        ${renderDocSummaryList('维修维护', docSummary.maintenance, ['task', 'method', 'cycle', 'warning'])}
        ${renderDocSummaryList('故障类型', docSummary.faultTypes, ['fault', 'phenomenon', 'cause', 'handling'])}
        ${renderDocSummaryList('安全注意事项', docSummary.safetyNotes, ['note', 'context'])}
        ${renderDocSummaryList('技术参数', docSummary.specifications, ['name', 'value', 'unit'])}
      </div>
    </section>` : '';
    const imageResultPanel = result ? `
      ${result.llmMessage ? `<div class="empty-state empty-state--compact">${escapeHtml(result.llmMessage)}</div>` : ''}
      <div class="image-result-title">
        <span>图片名称：${escapeHtml(imageName || '--')}</span>
        <strong>零件名称：${escapeHtml(imageSummary.partName || '--')}</strong>
      </div>
      <div class="table-block image-result-table">
        <table>
          <thead>
            <tr><th>序号</th><th>零件名称</th><th>技术要求</th></tr>
          </thead>
          <tbody>
            ${imageRows.length ? imageRows.map((item, index) => `<tr><td>${escapeHtml(item.index || String(index + 1))}</td><td>${escapeHtml(item.partName || imageSummary.partName || imageName || '--')}</td><td>${escapeHtml(item.technicalRequirement || item.requirement || item.imageText || item.text || '--')}</td></tr>`).join('') : '<tr><td colspan="3">暂无技术要求抽取结果</td></tr>'}
          </tbody>
        </table>
      </div>
      ${resultExcelPath ? `<div class="empty-state empty-state--compact">Excel结果：${escapeHtml(resultExcelPath)}</div>` : ''}
    ` : `<div class="image-result-empty"><div></div><p>${state.selectedFile ? '已选择图片，请点击开始处理' : '暂无处理结果，请上传图片后开始处理'}</p></div>`;
    const uploadPanel = isDocument ? `
            <div class="upload-box upload-box--stage">
              <div class="upload-visual"><div class="upload-icon upload-icon--stage">+</div><div><strong>上传使用说明书文档</strong><p class="upload-helper">支持 .pdf / .docx / .txt / .md，用大模型辅助提取功能、特点、维修维护、故障类型和关键参数。</p></div></div>
              <div class="upload-extra">
                <div class="toolbar-actions extract-stage__actions">
                  <button class="secondary-btn" id="extract-trigger-document-btn">选择文档</button>
                  <button class="tab-group__button tab-group__button--active" id="extract-run-btn" ${state.loading || state.graphCreating || !state.selectedFile || !selectedGraph() ? 'disabled' : ''}>${state.loading ? T.extracting : '执行文档抽取'}</button>
                </div>
                <label><span class="field-label">说明书文档</span><input id="extract-document-file" type="file" accept=".pdf,.docx,.txt,.md,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document,text/plain,text/markdown"></label>
                <div class="summary-bar summary-bar--file"><div><strong>当前文档</strong><span>${state.selectedFile ? escapeHtml(state.selectedFile.name) : '未选择文件'}</span></div><em>${state.selectedFile ? sourceHint('document') : '请先上传一份使用说明书文档'}</em></div>
              </div>
            </div>` : isImage ? `
            <div class="image-workflow-grid">
              <section class="image-workflow-panel">
                <h4>工作流图片处理</h4>
                <div class="image-form-row">
                  <span class="field-label field-label--required">上传图片</span>
                  <button class="image-upload-preview" id="extract-trigger-image-btn" type="button" aria-label="选择图片">
                    ${state.imagePreviewUrl ? `<img src="${escapeHtml(state.imagePreviewUrl)}" alt="上传图片预览">` : '<span class="image-upload-plus">+</span>'}
                  </button>
                  <p class="upload-helper">支持 jpg、png、jpeg、webp、bmp、tif 格式。</p>
                  <input id="extract-image-file" type="file" accept=".png,.jpg,.jpeg,.webp,.bmp,.tif,.tiff,image/*">
                </div>
                <label><span class="field-label field-label--required">图片名称</span><input class="image-name-input" value="${escapeHtml(imageName || state.selectedFileName || '')}" placeholder="上传图片后自动填充" readonly></label>
                <div class="toolbar-actions extract-stage__actions">
                  <button class="tab-group__button tab-group__button--active" id="extract-run-btn" ${state.loading || state.graphCreating || !state.selectedFile || !selectedGraph() ? 'disabled' : ''}>${state.loading ? T.extracting : '开始处理'}</button>
                  <button class="secondary-btn" id="extract-reset-btn" type="button">重置</button>
                </div>
              </section>
              <section class="image-workflow-panel image-workflow-panel--result">
                <h4>处理结果</h4>
                ${imageResultPanel}
              </section>
            </div>` : `
            <div class="upload-box upload-box--stage upload-box--table">
              <div class="upload-visual"><div class="upload-icon upload-icon--stage">+</div><div><strong>按本体抽取表格</strong><p class="upload-helper">选择本体并上传 .xlsx / .csv，先识别表头，确认映射后抽取并自动入库。</p></div></div>
              <div class="upload-extra">
                <label class="ontology-picker"><span class="field-label">使用本体</span><select id="table-ontology-select" ${state.loading || state.ontologiesLoading ? 'disabled' : ''}><option value="">${state.ontologiesLoading ? '正在读取本体…' : '请选择已保存的本体'}</option>${state.ontologies.map((item) => `<option value="${escapeHtml(item.id)}" ${item.id === state.ontologyId ? 'selected' : ''}>${escapeHtml(item.name)} · V${item.latestVersion}</option>`).join('')}</select></label>
                <details class="upload-helper"><summary>表格格式、准确率和召回率说明</summary>
                  <p>支持 XLSX 和 CSV，每个文件选择一个工作表。表头可占 1 至 10 行，列顺序不限。数据区每行一条记录，合并数据单元格请先展开并填齐。</p>
                  <p>确认至少一条关系的起点和终点后才能核算准确率。复合列可写成“连接器A：短路；连接器B：开路”，并选择拆分对象。抽取后按本体规则核对准确率。入库成功后，系统自动随机抽取原表 30% 的数据行，查询所选 Neo4j 图谱并显示召回率。</p>
                </details>
                <div class="toolbar-actions extract-stage__actions">
                  <button class="secondary-btn" id="table-refresh-ontologies" ${state.loading || state.ontologiesLoading ? 'disabled' : ''}>刷新本体列表</button>
                  <button class="secondary-btn" id="extract-trigger-batch-btn" ${state.loading ? 'disabled' : ''}>批量上传表格</button>
                  <button class="tab-group__button tab-group__button--active" id="table-preview-btn" ${state.loading || state.graphCreating || !state.selectedFile || !state.ontologyId || !selectedGraph() ? 'disabled' : ''}>${state.loading ? T.extracting : '识别表头并匹配本体'}</button>
                </div>
                <label><span class="field-label">批量文件</span><input id="extract-batch-files" type="file" multiple accept=".xlsx,.csv" ${state.loading ? 'disabled' : ''}></label>
                <div class="summary-bar summary-bar--file"><div><strong>当前文件</strong><span>${selectedFiles.length ? escapeHtml(selectedFiles.map((file) => file.name).join('、')) : '未选择文件'}</span></div><em>${selectedFiles.length ? `共 ${selectedFiles.length} 份文件，将分别抽取后自动合并` : '请先批量上传需要解析的表格'}</em></div>
                ${state.ontologyError ? `<p class="ontology-error" role="alert">${escapeHtml(state.ontologyError)}</p>` : !state.ontologiesLoading && !state.ontologies.length ? '<p>暂无本体，请先到“本体构建”定义节点和关系并保存。</p>' : ''}
              </div>
            </div>`;

    return `<section class="extract-page-stack extract-page-shell">
      <section class="extract-stage">
        <h3 class="extract-stage__title">${T.pageExtract}</h3>
        <div class="extract-stage__card">
          <section class="extract-stage__inner">
            <div class="extract-stage__header">
              <div>
                <p class="panel__eyebrow">数据导入</p>
                <h3>${isDocument ? '上传并执行文档知识抽取' : (isImage ? '上传并执行图片信息抽取' : '批量上传并执行表格解析')}</h3>
              </div>
              <div class="tab-group extract-stage__tabs">${sourceTabs}</div>
            </div>
            ${graphPickerMarkup({ allowCreate: true })}
            <div class="knowledge-linking">
              <label class="knowledge-linking__control">
                <input type="checkbox" role="switch" id="link-knowledge" aria-label="知识连接" aria-describedby="link-knowledge-hint"
                  ${state.linkKnowledge ? 'checked' : ''} ${state.loading ? 'disabled' : ''}>
                <strong>知识连接</strong>
                <span>${state.linkKnowledge ? '已开启' : '已关闭'}</span>
              </label>
              <span id="link-knowledge-hint">${state.linkKnowledge
                ? '本次抽取后，自动匹配当前图谱中的相似节点，并将“相似”关系写入图谱。'
                : '本次只写入抽取的节点和关系，保留图谱中已有的“相似”关系。'}</span>
            </div>
            ${uploadPanel}
            ${state.sourceType !== 'table' || state.importProgress?.preview ? progressMarkup(state.importProgress || completedProgress([result]), escapeHtml) : ''}
            ${result && !state.importProgress && state.sourceType !== 'table' ? `<p class="knowledge-linking__result" role="status">${escapeHtml(buildStatusText(result))}</p>` : ''}
          </section>
        </div>
      </section>
      ${state.sourceType === 'table' ? mappingMarkup(state.tablePreviews, { disabled: state.loading, completed: state.tableCompleted, linkKnowledge: state.linkKnowledge, progress: state.importProgress?.preview ? null : state.importProgress }) : ''}
      ${!isImage && hasGeneratedContent ? `<section class="extract-grid extract-grid--separated">
        <section class="panel">
          <div class="panel__header panel__header--compact"><div><p class="panel__eyebrow">${T.pageExtract}</p><h3>抽取统计</h3></div></div>
          <div class="table-block">
            <table>
              <thead>
                <tr><th>文件</th><th>抽取类型</th><th>${isDocument ? '文本规模' : (isImage ? '图片信息' : '文件数')}</th><th>节点数</th><th>关系数</th><th>三元组数</th></tr>
              </thead>
              <tbody>
                <tr>
                  <td>${escapeHtml(result?.fileName || state.selectedFileName || '--')}</td>
                  <td>${sourceLabels[state.sourceType] || '知识抽取'}</td>
                  <td>${escapeHtml(resultScaleText)}</td>
                  <td>${counts.entities || 0}</td>
                  <td>${counts.relations || 0}</td>
                  <td>${counts.triples || 0}</td>
                </tr>
              </tbody>
            </table>
          </div>
          ${resultJsonPath ? `<div class="empty-state empty-state--compact">结果文件：${escapeHtml(resultJsonPath)}</div>` : ''}
          ${state.sourceType === 'table' && result?.rowReport ? `<details class="table-block" open>
            <summary>逐行遗漏清单：输入 ${result.rowReport.inputRows} 行，保留 ${result.rowReport.retainedRows} 行，跳过 ${result.rowReport.skippedRows} 行，需核对 ${result.rowReport.issueRows} 行</summary>
            ${result.rowReport.rows.length ? `<table><thead><tr><th>文件 / 原始行号</th><th>系统树节点</th><th>状态</th><th>未抽取字段及原因</th></tr></thead><tbody>
              ${result.rowReport.rows.map((row) => `<tr><td>${escapeHtml(row.fileName || result.fileName)} / ${Number(row.rowNumber)}</td><td>${escapeHtml(row.machineName)}</td><td>${row.status === 'skipped' ? '未提取到知识' : '已保留明确知识'}</td><td>${row.omissions.map((item) => `<p><strong>${escapeHtml(item.field)}</strong>：${escapeHtml(item.reason)}<br>原文：${escapeHtml(item.rawText || '（空）')}</p>`).join('')}</td></tr>`).join('')}
            </tbody></table>` : '<p>未发现遗漏。</p>'}
          </details>` : ''}
        </section>
        <section class="panel config-panel">
          <div class="panel__header panel__header--compact"><div><p class="panel__eyebrow">${T.pageExtract}</p><h3>节点关系展示（前 ${EXTRACT_SAMPLE_LIMIT} 条样例）</h3></div></div>
          ${relationSampleRows.length ? `<div class="results-list">${relationSampleRows.map((item) => `<article class="results-item"><strong>${escapeHtml(item.subject)}</strong><p>${escapeHtml(item.predicate)} -> ${escapeHtml(item.object)}</p></article>`).join('')}</div>` : `<div class="empty-state">暂无关系概括</div>`}
        </section>
        <section class="result-stack">
          ${documentSummaryPanel}
          <section class="panel">
            <div class="panel__header panel__header--compact"><div><p class="panel__eyebrow">${T.pageExtract}</p><h3>三元组展示（前 ${EXTRACT_SAMPLE_LIMIT} 条样例）</h3></div></div>
            ${tripleRows.length ? `<div class="triple-list">${tripleRows.map((item) => `<article class="triple-item"><div class="triple-line"><span class="triple-node">${escapeHtml(item.subject)}</span><span class="triple-rel">${escapeHtml(item.predicate)}</span><span class="triple-node">${escapeHtml(item.object)}</span></div></article>`).join('')}</div>` : `<div class="empty-state">${T.extractNoResult}</div>`}
          </section>
        </section>
      </section>` : ``}
    </section>`;
  };

  const renderVersionManagement = () => {
    if (state.currentPage !== 'versions') return '';
    const versionState = state.versioning || {};
    const versions = Array.isArray(versionState.versions) ? versionState.versions : [];
    const latest = versions[0] || null;
    const currentGraph = selectedGraph();
    const graphRows = state.graphs || [];
    const rollbackSummary = versionState.lastRollback?.summary?.rollback || null;
    const rollbackIndexError = versionState.lastRollback?.summary?.postprocess?.error;
    const versionActionsDisabled = graphSelectionBusy() || versionState.loading;
    const canRollback = !versionActionsDisabled && currentGraph?.available !== false;
    return `<section class="version-page-stack extract-page-shell">
      <section class="panel">
        <div class="panel__header panel__header--compact">
          <div><p class="panel__eyebrow">${T.pageVersion}</p><h3>全部图谱</h3></div>
          <button class="secondary-btn" id="refresh-graphs-btn" ${graphSelectionBusy() ? 'disabled' : ''}>${state.graphsLoading ? '正在刷新...' : '刷新图谱列表'}</button>
        </div>
        ${graphPickerMarkup({ compact: true })}
        <div class="table-block graph-catalog-table">
          <table>
            <thead><tr><th>图谱名称</th><th>当前版本</th><th>节点</th><th>关系</th><th>最新变更</th><th>状态</th><th>操作</th></tr></thead>
            <tbody>${graphRows.length ? graphRows.map((item) => `<tr class="${item.database === state.selectedGraphDatabase ? 'graph-catalog-table__selected' : ''}"><td><strong>${escapeHtml(item.name || item.database)}</strong></td><td>${escapeHtml(item.versionLabel || '暂无版本')}</td><td>${Number(item.nodeCount || 0)}</td><td>${Number(item.edgeCount || 0)}</td><td>${escapeHtml(item.latestVersionAt ? formatVersionTime(item.latestVersionAt) : '--')}</td><td>${item.available === false ? `<span class="status-chip graph-status--error">不可用</span>` : '<span class="status-chip status-chip--online">可用</span>'}</td><td class="graph-catalog-actions"><button class="secondary-btn" data-graph-select="${escapeHtml(item.database)}" ${graphSelectionBusy() || item.database === state.selectedGraphDatabase ? 'disabled' : ''}>${item.database === state.selectedGraphDatabase ? '当前图谱' : '选择'}</button>${item.isDefault ? '' : `<button class="secondary-btn secondary-btn--danger" data-graph-delete="${escapeHtml(item.database)}" ${graphSelectionBusy() ? 'disabled' : ''}>删除</button>`}</td></tr>`).join('') : '<tr><td colspan="7">暂无图谱，请先在图谱构建页面创建。</td></tr>'}</tbody>
          </table>
        </div>
      </section>
      <section class="panel">
        <div class="panel__header panel__header--compact">
          <div><p class="panel__eyebrow">${T.pageVersion}</p><h3>${escapeHtml(currentGraph?.name || '当前图谱')}的修改记录</h3></div>
          <div class="toolbar-actions">
            <button class="secondary-btn" id="refresh-kg-versions-btn" ${versionActionsDisabled || !currentGraph ? 'disabled' : ''}>刷新</button>
            <button class="secondary-btn secondary-btn--danger" id="rollback-kg-version-btn" ${latest && currentGraph && canRollback ? '' : 'disabled'}>${versionState.rollbacking ? '正在回退...' : '回退上一版'}</button>
          </div>
        </div>
        ${versionState.error ? `<div class="empty-state" style="border-color: rgba(210,52,70,0.45); color:#9f1f2d;">${escapeHtml(versionState.error)}</div>` : ''}
        ${rollbackSummary?.rolled_back ? `<div class="empty-state empty-state--compact">已撤销 ${rollbackSummary.rolled_back_versions || 1} 次变更。删除关系 ${rollbackSummary.deleted_relationships || 0}，恢复关系 ${rollbackSummary.restored_relationships || 0}，删除节点 ${rollbackSummary.deleted_nodes || 0}，恢复节点 ${rollbackSummary.restored_nodes || 0}</div>` : ''}
        ${rollbackIndexError ? `<div class="empty-state empty-state--compact">图谱已回退，索引更新失败：${escapeHtml(rollbackIndexError)}</div>` : ''}
        ${versionState.saveAsResult ? `<div class="empty-state empty-state--compact">已将历史版本另存为图谱“${escapeHtml(versionState.saveAsResult.graph?.name || '')}”。</div>` : ''}
        ${versionState.saveAsResult?.index?.error ? `<div class="empty-state empty-state--compact">副本已保存，索引更新失败：${escapeHtml(versionState.saveAsResult.index.error)}</div>` : ''}
        <div class="table-block">
          <table>
            <thead>
              <tr><th>当前版本</th><th>最新版本时间</th><th>当前节点</th><th>当前关系类型</th><th>当前三元组</th></tr>
            </thead>
            <tbody>
              <tr>
                <td>${escapeHtml(latest?.versionLabel || currentGraph?.versionLabel || '暂无版本')}</td>
                <td>${latest ? escapeHtml(formatVersionTime(latest.createdAt)) : escapeHtml(currentGraph?.latestVersionAt ? formatVersionTime(currentGraph.latestVersionAt) : '--')}</td>
                <td>${currentGraph?.nodeCount ?? 0}</td>
                <td>${currentGraph?.relationTypeCount ?? 0}</td>
                <td>${currentGraph?.edgeCount ?? 0}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
      <section class="panel">
        <div class="panel__header panel__header--compact history-heading"><div><p class="panel__eyebrow">${T.pageVersion}</p><h3>版本历史 · 共 ${versionState.total || 0} 条</h3></div>
          ${versions.length ? `<div class="compare-controls">
            <span id="compare-selection" role="status"></span>
            <button type="button" class="compare-clear" id="clear-comparison" hidden>清空</button>
            <button type="button" class="primary-btn" id="compare-versions" disabled>比较版本</button>
          </div>` : ''}
        </div>
        ${versionState.loading && !versions.length ? `<div class="empty-state">正在读取版本记录...</div>` : (versions.length ? `<div class="version-list kg-version-list">${versions.map((item, index) => `
          <article class="version-card version-card--selectable ${index === 0 ? 'version-card--active' : ''}">
            <input type="checkbox" data-compare-id="${escapeHtml(item.versionId)}" aria-label="选择 ${escapeHtml(item.versionLabel)} 参与比较">
            <div>
              <strong><span class="version-number">${escapeHtml(item.versionLabel)}</span> ${escapeHtml(item.title || '图谱构建')}</strong>
              <p>${escapeHtml(formatVersionTime(item.createdAt))} · ${escapeHtml(kgSourceText(item.sourceType))}${item.operator ? ' · ' + escapeHtml(item.operator) : ''}</p>
              ${item.ontologyName ? `<p>本体　${escapeHtml(item.ontologyName)}${item.ontologyVersion ? ' · V' + escapeHtml(item.ontologyVersion) : ''}</p>` : ''}
              ${item.sourceType === 'manual' ? '' : `<p>节点 ${item.counts?.entities || 0} / 关系类型 ${item.counts?.relations || 0} / 三元组 ${item.counts?.triples || 0}</p>`}
              <p>${escapeHtml(versionWriteText(item))}</p>
              ${versionDetails(item)}
            </div>
            <div class="kg-version-actions">
              <label><span class="field-label">另存图谱名称</span><input data-kg-save-name="${escapeHtml(item.versionId || '')}" maxlength="80" placeholder="例如：${escapeHtml(currentGraph?.name || '图谱')}-${escapeHtml(item.versionLabel)}" value="${escapeHtml(versionState.saveAsNames?.[item.versionId] || '')}"></label>
              <button class="secondary-btn" data-kg-save-version="${escapeHtml(item.versionId || '')}" ${versionActionsDisabled || currentGraph?.available === false ? 'disabled' : ''}>${versionState.savingVersionId === item.versionId ? '正在另存...' : '另存为新图谱'}</button>
              ${index === 0 ? '<span>当前版本</span>' : `<button class="secondary-btn secondary-btn--danger" data-kg-rollback-version="${escapeHtml(item.versionId || '')}" ${canRollback ? '' : 'disabled'}>恢复到此版本</button>`}
            </div>
          </article>`).join('')}</div>` : `<div class="empty-state">暂无图谱版本记录</div>`)}
        ${versions.length && versions.length < versionState.total ? `<button id="older-versions-btn" class="secondary-btn" ${versionActionsDisabled ? 'disabled' : ''}>加载更早的版本</button>` : ''}
      </section>
    </section>`;
  };

  const render = () => {
    if (!['extract', 'versions'].includes(state.currentPage)) state.currentPage = 'extract';
    const sidebar = embedded ? '' : `<aside class="sidebar"><div class="brand"><div class="brand-logo">KG</div><div><p class="brand-subtitle">Knowledge Graph Platform</p><h1>${T.system}</h1></div></div><nav class="menu"><a class="menu-item" href="/ontology-builder">${T.pageOntology}</a><button class="menu-item ${state.currentPage === 'extract' ? 'active' : ''}" data-page="extract">${T.pageExtract}</button><button class="menu-item ${state.currentPage === 'versions' ? 'active' : ''}" data-page="versions">${T.pageVersion}</button></nav></aside>`;
    const topbar = embedded ? '' : `<header class="topbar"><div><p class="topbar-label">${T.frontDesk}</p><h2>${pageTitle()}</h2></div><div class="topbar-actions"><span class="status-chip status-chip--online">${T.apiConnected}</span><span class="status-chip">${T.operator}</span></div></header>`;
    root.innerHTML = `<div class="shell ${embedded ? 'shell--embedded' : ''}">${sidebar}<main class="content ${embedded ? 'content--embedded' : ''}">${topbar}${renderExtractClean()}${renderVersionManagement()}</main></div>`;
    bindEvents();
  };

  const resetExtractWorkspace = () => {
    if (state.loading) return;
    state.linkKnowledge = true;
    state.tablePreviews = [];
    state.tableCompleted = false;
    clearImagePreview();
    state.parseConfig = null;
    state.extractionResult = null;
    state.selectedFileName = '';
    state.selectedFile = null;
    state.selectedFiles = [];
    state.extraTableFiles = [];
    state.extraTableFileName = '';
    state.extraTableFile = null;
    state.loading = false;
    render();
  };

  const changeExtractSourceType = (type) => {
    if (state.loading || state.sourceType === type) return;
    state.linkKnowledge = true;
    state.tablePreviews = [];
    state.tableCompleted = false;
    clearImagePreview();
    state.sourceType = type;
    state.parseConfig = null;
    state.extractionResult = null;
    state.selectedFileName = '';
    state.selectedFile = null;
    state.selectedFiles = [];
    state.extraTableFiles = [];
    state.extraTableFileName = '';
    state.extraTableFile = null;
    render();
  };

  const previewTables = async (fileIndex = null) => {
    if (state.loading || state.graphCreating || !selectedGraph() || !state.ontologyId || !state.selectedFile) return;
    state.loading = true;
    state.tableCompleted = false;
    state.extractionResult = null;
    const files = [state.selectedFile, ...(state.extraTableFiles || [])].filter(Boolean);
    const previous = state.tablePreviews;
    if (fileIndex === null) state.tablePreviews = [];
    const count = fileIndex === null ? files.length : 1;
    const headers = importHeaders();
    state.importProgress = importProgress('preview', {}, { count, fileName: files[0].name });
    render();
    try {
      // Resolve one ontology version for the whole batch, even if it is edited during preview.
      let version = fileIndex === null ? null : previous[fileIndex]?.ontology.version;
      for (let index = 0; index < files.length; index++) {
        if (fileIndex !== null && index !== fileIndex) continue;
        showStep('preview', {}, { count, index: fileIndex === null ? index : 0, fileName: files[index].name });
        const settings = previous[index];
        const form = new FormData();
        form.append('sourceType', 'table');
        form.append('file', files[index]);
        form.append('ontologyId', state.ontologyId);
        if (version) form.append('ontologyVersion', String(version));
        if (settings && fileIndex !== null) {
          form.append('sheet', settings.sheet);
          form.append('headerRow', String(settings.headerRow));
          form.append('headerDepth', String(settings.headerDepth));
        }
        let preview;
        try {
          preview = await requestGraphJson('/api/parse-preview', { method: 'POST', body: form, headers });
        } catch (error) {
          throw new Error(`${files[index].name}：${error.message}`);
        }
        version = preview.ontology.version;
        refreshBindings(preview);
        state.tablePreviews[index] = preview;
      }
    } catch (error) {
      showImportError('表头识别失败：' + error.message, headers);
    } finally {
      state.importProgress = null;
      state.loading = false;
      render();
    }
  };

  const runConfirmedTables = async () => {
    if (state.loading || state.graphCreating || !selectedGraph() || state.tableCompleted) return;
    const linkKnowledge = state.linkKnowledge;
    const files = [state.selectedFile, ...(state.extraTableFiles || [])].filter(Boolean);
    const errors = [];
    let headers;
    try {
      if (!files.length || state.tablePreviews.length !== files.length || state.tablePreviews.some((item) => item.settingsDirty)) {
        throw new Error('请先为全部文件识别表头并确认映射。');
      }
      const payloads = state.tablePreviews.map(confirmationPayload);
      const pending = files.map((file, index) => ({ file, index })).filter(({ index }) =>
        !['ok', 'skipped'].includes(state.tablePreviews[index].extractionResult?.kgBuild?.status));
      headers = importHeaders();
      state.loading = true;
      state.importProgress = importProgress('submit', {}, { count: pending.length || 1, fileName: pending[0]?.file.name });
      render();
      root.querySelector('.import-progress')?.scrollIntoView?.({ block: 'nearest' });
      for (const [position, { index, file }] of pending.entries()) {
        const preview = state.tablePreviews[index];
        const onStage = (stage, event) => showStep(stage, event, {
          index: position, count: pending.length, fileName: file.name, linkKnowledge,
        });
        onStage('submit');
        const form = new FormData();
        form.append('sourceType', 'table');
        form.append('file', file);
        form.append('confirmed', 'true');
        form.append('linkKnowledge', String(linkKnowledge));
        form.append('previewToken', preview.previewToken);
        form.append('mappings', JSON.stringify(payloads[index].mappings));
        form.append('relationMappings', JSON.stringify(payloads[index].relationMappings));
        try {
          const result = await requestGraphJson('/api/extract', { method: 'POST', body: form, onStage, headers });
          if (result.error) throw new Error(result.error);
          preview.extractionResult = result;
          const error = graphBuildError(result.kgBuild);
          if (error) errors.push(file.name + '：' + error);
        } catch (error) {
          errors.push(file.name + '：' + error.message);
        }
      }
      const results = state.tablePreviews.map((item) => item.extractionResult).filter(Boolean);
      state.extractionResult = results.length ? mergeExtractionResults(results, 'table') : null;
      state.tableCompleted = state.tablePreviews.every((item) => ['ok', 'skipped'].includes(item.extractionResult?.kgBuild?.status));
      if (results.some((item) => item.kgBuild?.status === 'ok')) {
        showStep('refresh');
        await fetchGraphs({ renderAfter: false });
      }
    } catch (error) {
      errors.push(error.message);
    } finally {
      state.importProgress = null;
      state.loading = false;
      render();
    }
    root.querySelector('.table-accuracy')?.scrollIntoView?.({ block: 'nearest' });
    if (errors.length) showImportError('表格导入遇到问题\n\n' + errors.join('\n\n'), headers);
  };

  const runExtraction = async () => {
    if (state.loading || state.graphCreating || !selectedGraph() || !state.selectedFile) return;
    if (state.sourceType === 'table') return runConfirmedTables();
    const linkKnowledge = state.linkKnowledge;
    const headers = importHeaders();
    state.loading = true;
    state.importProgress = importProgress('submit', {}, { linkKnowledge });
    state.extractionResult = null;
    render();
    root.querySelector('.import-progress')?.scrollIntoView?.({ block: 'nearest' });
    let errorMessage = '';
    try {
      const form = new FormData();
      form.append('sourceType', state.sourceType);
      form.append('linkKnowledge', String(linkKnowledge));
      form.append('file', state.selectedFile);
      const result = await requestGraphJson('/api/extract', { method: 'POST', body: form, onStage: showStep, headers });
      if (result.error) throw new Error(result.error);
      state.extractionResult = result;
      if (shouldBuildKgFromExtraction(result)) {
        try {
          showStep('prepare');
          result.kgBuild = await requestGraphJson('/api/kg/build', {
            onStage: showStep,
            headers,
            method: 'POST',
            body: JSON.stringify({ extractionResult: result, recordVersion: true, linkKnowledge }),
          });
        } catch (error) {
          result.kgBuild = { status: 'failed', error: error.message };
        }
      }
      if (result.kgBuild) errorMessage = graphBuildError(result.kgBuild);
      if (result.kgBuild?.status === 'ok') {
        showStep('refresh');
        await fetchGraphs({ renderAfter: false });
      }
    } catch (error) {
      errorMessage = '知识抽取失败：' + error.message;
    } finally {
      state.importProgress = null;
      state.loading = false;
      render();
    }
    if (errorMessage) showImportError(errorMessage, headers);
  };

  const fetchKgVersions = async (append = false) => {
    const requestedDatabase = selectedGraph()?.database;
    if (!requestedDatabase || versionMutationPending()) return;
    const requestId = Symbol();
    state.versioning = { ...(state.versioning || {}), loading: true, error: '', requestId };
    render();
    try {
      const previous = append ? state.versioning.versions : [];
      const result = await requestGraphJson('/api/kg/versions?limit=10&offset=' + previous.length);
      if (state.versioning?.requestId !== requestId) return;
      const returnedDatabase = String(result?.graphDatabase || '').trim();
      if (returnedDatabase !== requestedDatabase) {
        throw new Error('版本记录与当前选中图谱不一致，请刷新后重试。');
      }
      if (previous.length && result.latestVersionId !== previous[0].versionId) {
        return fetchKgVersions();
      }
      state.versioning = {
        ...(state.versioning || {}),
        versions: previous.concat(Array.isArray(result?.versions) ? result.versions : []),
        compareIds: append ? state.versioning.compareIds : [],
        total: result.total,
        loaded: true,
        error: '',
      };
    } catch (error) {
      if (state.versioning?.requestId !== requestId) return;
      state.versioning = {
        ...(state.versioning || {}),
        loaded: false,
        versions: [],
        total: 0,
        error: error.message || '版本记录读取失败',
      };
    } finally {
      if (state.versioning?.requestId === requestId) {
        state.versioning.loading = false;
        render();
      }
    }
  };

  const rollbackKgVersion = async (targetVersionId = null) => {
    const graph = selectedGraph();
    const versions = state.versioning.versions;
    const latest = versions[0];
    if (!graph || graph.available === false || !latest || graphSelectionBusy() || state.versioning.loading) return;
    const target = versions.find((version) => version.versionId === targetVersionId);
    if (targetVersionId && (!target || target === latest)) return;
    const confirmation = target
      ? '将图谱“' + graph.name + '”恢复到 ' + target.versionLabel + '？将撤销并移除其后的 ' + versions.indexOf(target) + ' 个版本。'
      : '撤销图谱“' + graph.name + '”的 ' + latest.versionLabel + '？该版本将从历史中移除。';
    if (!window.confirm(confirmation)) return;
    state.versioning = { ...state.versioning, rollbacking: true, error: '', lastRollback: null };
    render();
    try {
      const result = await requestGraphJson('/api/kg/rollback', {
        method: 'POST',
        body: JSON.stringify({ targetVersionId, expectedLatestVersionId: latest.versionId }),
      });
      if (result.graphDatabase !== graph.database || result.history?.graphDatabase !== graph.database) {
        throw new Error('回退结果与当前图谱不一致，请刷新后重试。');
      }
      state.versioning.versions = result.history.versions;
      state.versioning.compareIds = [];
      state.versioning.total = result.history.total;
      state.versioning.lastRollback = result;
      await fetchGraphs({ renderAfter: false });
    } catch (error) {
      state.versioning.error = error.message || '版本回退失败';
    } finally {
      state.versioning.rollbacking = false;
      render();
    }
  };

  const saveKgVersionAsGraph = async (versionId) => {
    if (graphSelectionBusy() || state.versioning.loading || selectedGraph()?.available === false) return;
    const graphName = String(state.versioning.saveAsNames?.[versionId] || '').trim();
    if (!versionId || !graphName) {
      if (!graphName) {
        state.versioning = { ...(state.versioning || {}), error: '请输入另存后的新图谱名称。' };
        render();
      }
      return;
    }
    state.versioning = {
      ...(state.versioning || {}),
      savingVersionId: versionId,
      error: '',
      saveAsResult: null,
    };
    render();
    try {
      const result = await requestGraphJson('/api/kg/versions/save-as', {
        method: 'POST',
        body: JSON.stringify({ versionId, graphName }),
      });
      state.versioning = {
        ...(state.versioning || {}),
        saveAsResult: result,
        saveAsNames: { ...(state.versioning?.saveAsNames || {}), [versionId]: '' },
        error: '',
      };
      await fetchGraphs({ renderAfter: false });
    } catch (error) {
      state.versioning = {
        ...(state.versioning || {}),
        error: error.message || '历史版本另存失败',
      };
    } finally {
      state.versioning.savingVersionId = '';
      render();
    }
  };

  const bindEvents = () => {
    root.querySelector('#link-knowledge')?.addEventListener('change', (event) => {
      if (state.loading) return;
      state.linkKnowledge = event.target.checked;
      render();
      root.querySelector('#link-knowledge')?.focus({ preventScroll: true });
    });
    const ontologySelect = root.querySelector('.upload-box--table select');
    if (ontologySelect) ontologySelect.addEventListener('change', (event) => {
      if (state.loading) return;
      state.ontologyId = event.target.value;
      state.tablePreviews = [];
      state.tableCompleted = false;
      state.extractionResult = null;
      render();
    });
    root.querySelector('#table-refresh-ontologies')?.addEventListener('click', () => { void fetchOntologies(); });
    root.querySelector('#table-preview-btn')?.addEventListener('click', () => { void previewTables(); });
    root.querySelector('#table-confirm-extract')?.addEventListener('click', () => { void runConfirmedTables(); });
    root.querySelectorAll('[data-table-reparse]').forEach((button) => button.addEventListener('click', () => {
      void previewTables(Number(button.dataset.tableReparse));
    }));
    root.querySelectorAll('[data-table-settings]').forEach((input) => input.addEventListener('change', (event) => {
      const preview = state.tablePreviews[Number(input.dataset.tableSettings)];
      preview[input.dataset.tableSetting] = event.target.value;
      preview.settingsDirty = true;
      state.tableCompleted = false;
      render();
    }));
    root.querySelectorAll('[data-table-field]').forEach((input) => input.addEventListener('change', (event) => {
      const preview = state.tablePreviews[Number(input.dataset.tableFile)];
      const field = input.dataset.tableField;
      if (input.dataset.tableColumn !== undefined) {
        const column = preview.headers[Number(input.dataset.tableColumn)];
        column[field] = event.target.value;
        if (field === 'targetKey') {
          column.mode = 'value';
          column.ownerTypeId = '';
          column.ownerColumnId = '';
          column.matchReason = '用户指定';
        }
        refreshBindings(preview);
      } else {
        preview.bindings[Number(input.dataset.tableRelation)][field] = field === 'enabled' ? event.target.checked : event.target.value;
      }
      preview.extractionResult = null;
      state.tableCompleted = false;
      render();
    }));
    root.querySelector('#table-reuse-mappings')?.addEventListener('click', () => {
      const first = state.tablePreviews[0];
      for (const preview of state.tablePreviews.slice(1)) {
        if (['ok', 'skipped'].includes(preview.extractionResult?.kgBuild?.status)) continue;
        const corresponding = new Map();
        for (const column of preview.headers) {
          const matches = first.headers.filter((item) => item.header === column.header);
          if (matches.length !== 1 || preview.headers.filter((item) => item.header === column.header).length !== 1) continue;
          const source = matches[0];
          corresponding.set(source.columnId, column.columnId);
          Object.assign(column, { targetKey: source.targetKey, mode: source.mode, ownerTypeId: source.ownerTypeId, matchReason: '复用同名列映射' });
        }
        const remap = (id = '') => corresponding.get(id) || (id.endsWith(':owner') && corresponding.has(id.slice(0, -6)) ? corresponding.get(id.slice(0, -6)) + ':owner' : '');
        for (const source of first.headers) {
          const column = preview.headers.find((item) => item.columnId === corresponding.get(source.columnId));
          if (column) column.ownerColumnId = remap(source.ownerColumnId);
        }
        preview.bindings = first.bindings.map((binding) => ({ ...binding, sourceColumnId: remap(binding.sourceColumnId), targetColumnId: remap(binding.targetColumnId) }));
        refreshBindings(preview);
        preview.extractionResult = null;
      }
      render();
    });
    root.querySelectorAll('[data-page]').forEach((button) => button.addEventListener('click', () => {
      state.currentPage = button.dataset.page;
      render();
      if (state.currentPage === 'versions' && !state.versioning?.loaded) fetchKgVersions();
    }));
    root.querySelectorAll('[data-source-type]').forEach((button) => button.addEventListener('click', () => changeExtractSourceType(button.dataset.sourceType)));
    root.querySelectorAll('#graph-select').forEach((select) => select.addEventListener('change', (event) => {
      void selectGraph(event.target.value);
    }));
    root.querySelectorAll('[data-graph-select]').forEach((button) => button.addEventListener('click', () => {
      void selectGraph(button.dataset.graphSelect);
    }));
    root.querySelectorAll('[data-graph-delete]').forEach((button) => button.addEventListener('click', () => {
      void deleteGraph(button.dataset.graphDelete);
    }));
    const refreshGraphsBtn = root.querySelector('#refresh-graphs-btn');
    if (refreshGraphsBtn) refreshGraphsBtn.addEventListener('click', async () => {
      if (graphSelectionBusy()) return;
      await fetchGraphs();
      await fetchKgVersions();
    });
    const graphCreateName = root.querySelector('#graph-create-name');
    if (graphCreateName) graphCreateName.addEventListener('input', (event) => { state.graphCreateName = event.target.value; });
    const graphCreateBtn = root.querySelector('#graph-create-btn');
    if (graphCreateBtn) graphCreateBtn.addEventListener('click', () => { void createGraph(); });
    const extractBatchFiles = root.querySelector('#extract-batch-files');
    if (extractBatchFiles) extractBatchFiles.addEventListener('change', (event) => {
      if (state.loading) return;
      const files = [...(event.target.files || [])].filter((file) => !String(file.name || '').startsWith('~$'));
      const primary = files[0] || null;
      clearImagePreview();
      state.sourceType = 'table';
      state.selectedFile = primary;
      state.selectedFileName = primary?.name || '';
      state.selectedFiles = files;
      state.extraTableFiles = files.slice(1);
      state.extraTableFileName = state.extraTableFiles.map((file) => file.name).join('、');
      state.parseConfig = null;
      state.tablePreviews = [];
      state.tableCompleted = false;
      state.extractionResult = null;
      render();
    });
    const extractTriggerBatchBtn = root.querySelector('#extract-trigger-batch-btn');
    if (extractTriggerBatchBtn && extractBatchFiles) extractTriggerBatchBtn.addEventListener('click', () => extractBatchFiles.click());
    const extractDocumentFile = root.querySelector('#extract-document-file');
    if (extractDocumentFile) extractDocumentFile.addEventListener('change', (event) => {
      if (state.loading) return;
      const file = [...(event.target.files || [])].find((item) => !String(item.name || '').startsWith('~$')) || null;
      clearImagePreview();
      state.sourceType = 'document';
      state.selectedFile = file;
      state.selectedFileName = file?.name || '';
      state.selectedFiles = file ? [file] : [];
      state.extraTableFiles = [];
      state.extraTableFileName = '';
      state.extraTableFile = null;
      state.parseConfig = null;
      state.extractionResult = null;
      render();
    });
    const extractTriggerDocumentBtn = root.querySelector('#extract-trigger-document-btn');
    if (extractTriggerDocumentBtn && extractDocumentFile) extractTriggerDocumentBtn.addEventListener('click', () => extractDocumentFile.click());
    const extractImageFile = root.querySelector('#extract-image-file');
    if (extractImageFile) extractImageFile.addEventListener('change', (event) => {
      if (state.loading) return;
      const file = [...(event.target.files || [])].find((item) => !String(item.name || '').startsWith('~$')) || null;
      setImagePreview(file);
      state.sourceType = 'image';
      state.selectedFile = file;
      state.selectedFileName = file?.name || '';
      state.selectedFiles = file ? [file] : [];
      state.extraTableFiles = [];
      state.extraTableFileName = '';
      state.extraTableFile = null;
      state.parseConfig = null;
      state.extractionResult = null;
      render();
    });
    const extractTriggerImageBtn = root.querySelector('#extract-trigger-image-btn');
    if (extractTriggerImageBtn && extractImageFile) extractTriggerImageBtn.addEventListener('click', () => extractImageFile.click());
    const extractRunBtn = root.querySelector('#extract-run-btn');
    if (extractRunBtn) extractRunBtn.addEventListener('click', runExtraction);
    const extractResetBtn = root.querySelector('#extract-reset-btn');
    if (extractResetBtn) extractResetBtn.addEventListener('click', resetExtractWorkspace);
    const refreshKgVersionsBtn = root.querySelector('#refresh-kg-versions-btn');
    if (refreshKgVersionsBtn) refreshKgVersionsBtn.addEventListener('click', async () => {
      await fetchGraphs({ renderAfter: false });
      await fetchKgVersions();
    });
    root.querySelector('#older-versions-btn')?.addEventListener('click', () => fetchKgVersions(true));
    if (state.currentPage === 'versions') {
      bindVersionComparison(root, state.versioning, selectedGraph(), requestGraphJson,
        graphSelectionBusy() || state.versioning.loading);
    }
    const rollbackKgVersionBtn = root.querySelector('#rollback-kg-version-btn');
    if (rollbackKgVersionBtn) rollbackKgVersionBtn.addEventListener('click', () => { void rollbackKgVersion(); });
    root.querySelectorAll('[data-kg-rollback-version]').forEach((button) => button.addEventListener('click', () => {
      void rollbackKgVersion(button.dataset.kgRollbackVersion);
    }));
    root.querySelectorAll('[data-kg-save-name]').forEach((input) => input.addEventListener('input', (event) => {
      const versionId = event.target.dataset.kgSaveName;
      state.versioning.saveAsNames = { ...(state.versioning.saveAsNames || {}), [versionId]: event.target.value };
    }));
    root.querySelectorAll('[data-kg-save-version]').forEach((button) => button.addEventListener('click', () => {
      void saveKgVersionAsGraph(button.dataset.kgSaveVersion);
    }));
  };

  const bootstrap = async () => {
    await Promise.all([fetchGraphs({ renderAfter: false }), state.currentPage === 'extract' ? fetchOntologies() : Promise.resolve()]);
    render();
    if (state.currentPage === 'versions' && !state.versioning?.loaded) {
      fetchKgVersions();
    }
  };

  bootstrap().catch((error) => {
    root.innerHTML = `<div style="padding:32px;font-family:Segoe UI, sans-serif;">${T.initFailed}${escapeHtml(error.message || '')}</div>`;
  });
}
