import { buildStatusText, completedProgress, progressMarkup } from './graphBuild.js?v=20261219-progress';

const escape = (value = '') => String(value).replaceAll('&', '&amp;').replaceAll('<', '&lt;')
  .replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&#39;');

export function nodeSlots(preview) {
  const types = new Map(preview.ontology.nodeTypes.map((type) => [type.id, type]));
  return preview.headers.flatMap((column) => {
    const target = preview.targets.find((item) => item.key === column.targetKey);
    if (target?.kind !== 'node') return [];
    const slots = [{ id: column.columnId, typeId: target.nodeTypeId, label: `${column.header} → ${target.label}` }];
    if (column.mode === 'pair' && types.has(column.ownerTypeId)) {
      slots.push({ id: `${column.columnId}:owner`, typeId: column.ownerTypeId,
        label: `${column.header} → 拆分对象：${types.get(column.ownerTypeId).name}` });
    }
    return slots;
  });
}

export function refreshBindings(preview) {
  const slots = nodeSlots(preview);
  preview.bindings = preview.ontology.relationTypes.map((relation) => {
    const previous = preview.bindings?.find((item) => item.relationId === relation.id);
    const sources = slots.filter((slot) => slot.typeId === relation.sourceType);
    const targets = slots.filter((slot) => slot.typeId === relation.targetType);
    const select = (options, selected) => options.some((item) => item.id === selected)
      ? selected : (options.length === 1 ? options[0].id : '');
    return { relationId: relation.id, enabled: previous?.enabled ?? Boolean(sources.length && targets.length),
      sourceColumnId: select(sources, previous?.sourceColumnId), targetColumnId: select(targets, previous?.targetColumnId) };
  });
  for (const column of preview.headers) {
    const target = preview.targets.find((item) => item.key === column.targetKey);
    const pairKind = (target?.name || '').replaceAll('级', '') === '组件故障模式' ? 'component' : 'generic';
    const pairPreview = column.pairPreviews?.[pairKind];
    if (pairPreview) {
      column.pairSamples = pairPreview.samples;
      column.pairWarnings = pairPreview.warnings;
    }
    if (target?.kind !== 'attribute') continue;
    const owners = slots.filter((slot) => slot.typeId === target.nodeTypeId);
    if (!owners.some((slot) => slot.id === column.ownerColumnId)) {
      column.ownerColumnId = owners.length === 1 ? owners[0].id : '';
    }
  }
}

export function confirmationPayload(preview) {
  const mappings = preview.headers.map(({ columnId, targetKey, mode, ownerTypeId, ownerColumnId }) =>
    ({ columnId, targetKey, mode, ownerTypeId, ownerColumnId }));
  if (!nodeSlots(preview).length) throw new Error(`${preview.fileName}：请至少选择一个节点列。`);
  for (const column of preview.headers) {
    const target = preview.targets.find((item) => item.key === column.targetKey);
    if (target?.kind === 'node' && column.mode === 'pair' && (!column.ownerTypeId || column.ownerTypeId === target.nodeTypeId)) {
      throw new Error(`${preview.fileName}：请为“${column.header}”选择不同的拆分对象类型。`);
    }
    if (target?.kind === 'attribute' && !column.ownerColumnId) {
      throw new Error(`${preview.fileName}：请为属性“${column.header}”选择所属节点列。`);
    }
  }
  const relationMappings = preview.bindings.filter((item) => item.enabled).map(({ relationId, sourceColumnId, targetColumnId }) => {
    if (!sourceColumnId || !targetColumnId || sourceColumnId === targetColumnId) {
      throw new Error(`${preview.fileName}：请补全启用关系的起终点，或取消该关系。`);
    }
    return { relationId, sourceColumnId, targetColumnId };
  });
  return { mappings, relationMappings };
}

const options = (items, selected, empty = '请选择') => `<option value="">${escape(empty)}</option>`
  + items.map((item) => `<option value="${escape(item.id)}" ${item.id === selected ? 'selected' : ''}>${escape(item.label)}</option>`).join('');

export function mappingMarkup(previews, { disabled = false, completed = false, linkKnowledge = true, progress = null } = {}) {
  if (!previews.length) return '';
  const step = progress?.step;
  return `<section class="panel ontology-mapping" aria-label="表头映射确认">
    <div class="panel__header"><div><p class="panel__eyebrow">${step ? '正在处理' : completed ? '已确认并执行' : '等待用户确认'}</p><h3>表头与本体映射</h3></div>
    <button class="secondary-btn" id="table-reuse-mappings" ${disabled || completed ? 'disabled' : ''}>复用首个文件的同名列映射</button></div>
    <p>表头决定节点类型，单元格内容生成实体。请核对列映射和关系方向，忽略的列不会抽取。每个文件仅处理下方选中的工作表。</p>
    ${previews.map((preview, fileIndex) => {
      const slots = nodeSlots(preview);
      const types = new Map(preview.ontology.nodeTypes.map((type) => [type.id, type]));
      const data = (columnIndex, field) => `data-table-file="${fileIndex}" data-table-column="${columnIndex}" data-table-field="${field}"`;
      return `<article class="ontology-file"><h4>${escape(preview.fileName)} · ${escape(preview.ontology.name)} V${preview.ontology.version} · ${preview.rowCount} 行</h4>
        <fieldset ${disabled || completed || ['ok', 'skipped'].includes(preview.extractionResult?.kgBuild?.status) ? 'disabled' : ''}><legend>表头位置与映射</legend>
        <div class="ontology-settings">
          ${preview.sheets.length ? `<label>工作表<select data-table-settings="${fileIndex}" data-table-setting="sheet">${options(preview.sheets.map((name) => ({ id: name, label: name })), preview.sheet)}</select></label>` : ''}
          <label>表头起始行<input type="number" min="1" value="${preview.headerRow}" data-table-settings="${fileIndex}" data-table-setting="headerRow"></label>
          <label>表头行数<input type="number" min="1" max="10" value="${preview.headerDepth}" data-table-settings="${fileIndex}" data-table-setting="headerDepth"></label>
          <button class="secondary-btn" data-table-reparse="${fileIndex}">按此位置重新识别</button>
        </div>
        ${preview.settingsDirty ? '<p class="ontology-error">表头位置已改变，请先重新识别。</p>' : ''}
        <div class="table-block"><table><thead><tr><th>列 / 原始表头</th><th>样例值</th><th>对应本体节点或属性</th><th>推荐依据</th><th>处理方式 / 所属对象</th></tr></thead><tbody>
        ${preview.headers.map((column, columnIndex) => {
          const target = preview.targets.find((item) => item.key === column.targetKey);
          const owners = target?.kind === 'attribute' ? slots.filter((slot) => slot.typeId === target.nodeTypeId) : [];
          return `<tr><td>${column.columnIndex + 1} / ${escape(column.header)}</td><td class="ontology-samples">${column.samples.map(escape).join('<br>') || '（空）'}
            ${column.mode === 'pair' ? `<small>拆分预览：${(column.pairSamples || []).map((pair) => `${escape(pair.owner)} → ${escape(pair.value)}`).join('；') || '未识别到明确的对象和内容，将计入遗漏清单'}${column.pairWarnings?.length ? '<br>部分内容不明确，将计入遗漏清单。' : ''}</small>` : ''}</td>
            <td><select ${data(columnIndex, 'targetKey')}>${options(preview.targets.map((item) => ({ id: item.key, label: item.label })), column.targetKey, '忽略此列')}</select></td>
            <td>${escape(column.matchReason)}${column.candidates?.length ? `<small>候选：${column.candidates.map((candidate) => {
              const match = preview.targets.find((item) => item.key === candidate.targetKey);
              return `${escape(match?.label)} ${Math.round(candidate.score * 100)}%`;
            }).join('；')}</small>` : ''}</td>
            <td>${target?.kind === 'node' ? `<select ${data(columnIndex, 'mode')}>${options([{ id: 'value', label: '整格作为一个节点' }, { id: 'pair', label: '拆分“对象：内容”' }], column.mode).replace('<option value="">请选择</option>', '')}</select>
              ${column.mode === 'pair' ? `<label>拆分对象类型<select ${data(columnIndex, 'ownerTypeId')}>${options(preview.ontology.nodeTypes.filter((type) => type.id !== target.nodeTypeId).map((type) => ({ id: type.id, label: type.name })), column.ownerTypeId)}</select></label>` : ''}`
              : target?.kind === 'attribute' ? `<label>所属节点列<select ${data(columnIndex, 'ownerColumnId')}>${options(owners, column.ownerColumnId)}</select></label>` : '不抽取'}</td></tr>`;
        }).join('')}</tbody></table></div>
        <h4>按本体定义建立关系</h4>
        <div class="table-block"><table><thead><tr><th>抽取</th><th>本体关系及方向</th><th>起点列</th><th>终点列</th></tr></thead><tbody>
        ${preview.bindings.map((binding, index) => {
          const relation = preview.ontology.relationTypes.find((item) => item.id === binding.relationId);
          const relationData = (field) => `data-table-file="${fileIndex}" data-table-relation="${index}" data-table-field="${field}"`;
          return `<tr><td><input type="checkbox" ${relationData('enabled')} ${binding.enabled ? 'checked' : ''} aria-label="抽取${escape(relation.name)}"></td>
          <td>${escape(types.get(relation.sourceType)?.name)} → <strong>${escape(relation.name)}</strong> → ${escape(types.get(relation.targetType)?.name)}</td>
          <td><select ${relationData('sourceColumnId')}>${options(slots.filter((slot) => slot.typeId === relation.sourceType), binding.sourceColumnId)}</select></td>
          <td><select ${relationData('targetColumnId')}>${options(slots.filter((slot) => slot.typeId === relation.targetType), binding.targetColumnId)}</select></td></tr>`;
        }).join('') || '<tr><td colspan="4">本体未定义关系，将仅抽取节点。</td></tr>'}</tbody></table></div></fieldset>
        ${preview.extractionResult ? `<p class="knowledge-linking__result" role="status">${escape(buildStatusText(preview.extractionResult))}</p>` : ''}
      </article>`;
    }).join('')}
    ${progressMarkup(progress || (completed && completedProgress(previews.map(p => p.extractionResult))), escape)}
    <div class="toolbar-actions"><button class="primary-btn" id="table-confirm-extract" ${disabled || completed || previews.some((item) => item.settingsDirty) ? 'disabled' : ''}>${disabled ? '正在处理…' : completed ? '本次抽取已完成' : '确认并抽取入库'}</button>
    ${completed || step ? '' : `<span>${linkKnowledge ? '确认后入图并自动建立“相似”关系。' : '确认后仅将抽取结果入图，跳过知识连接。'}</span>`}</div>
  </section>`;
}
