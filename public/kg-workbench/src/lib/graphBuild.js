const stages = {
  preview: '正在识别表头并匹配本体',
  submit: '正在提交抽取请求',
  verify: '正在核对表格和本体映射',
  receipt: '正在读取已完成的抽取结果',
  table: '正在抽取表格中的节点和关系',
  document: '正在抽取文档内容',
  image: '正在识别图片中的零件和技术要求',
  prepare: '正在整理抽取结果',
  wait: '正在等待写入图谱',
  ingest: '正在将节点写入图谱',
  ingestEdges: '正在将关系写入图谱',
  read: '正在读取最新图谱',
  link: '正在准备知识连接',
  linkText: '正在进行知识连接，计算节点文本向量',
  linkStructure: '正在进行知识连接，分析图谱结构',
  linkMatch: '正在进行知识连接，匹配相似节点',
  writeLinks: '正在将“相似”关系写入图谱',
  index: '正在更新检索索引',
  indexStructure: '正在更新检索索引，计算图谱结构',
  saveIndex: '正在保存检索索引',
  version: '正在保存图谱版本',
  sampleRecall: '入库完成，正在抽取原表 30% 的数据并查询 Neo4j',
  refresh: '正在刷新图谱信息',
};

export function stageText(stage, fileName = '') {
  return (fileName ? fileName + ' · ' : '') + (stages[stage] || '正在处理') + '…';
}

// Milestones estimate the relative cost of each phase. Only backend events
// advance the bar. A disabled linking phase contributes no weight.
const ranges = {
  submit: [1, 1], verify: [2, 3], table: [3, 12], document: [3, 12], image: [3, 12],
  prepare: [12, 14], wait: [14, 15], ingest: [15, 21], ingestEdges: [21, 26], read: [26, 30],
  link: [30, 31], linkText: [31, 57], linkStructure: [57, 60], linkMatch: [60, 68],
  writeLinks: [68, 70], index: [70, 92], indexStructure: [92, 95], saveIndex: [95, 97],
  version: [97, 98], sampleRecall: [98, 99], receipt: [98, 98], refresh: [99, 99],
};

export function importProgress(stage, event = {}, file = {}) {
  const { index = 0, count = 1, fileName = '', linkKnowledge = true } = file;
  const { completed, total, unit } = event;
  const measured = Number.isInteger(total) && total > 0 && Number.isInteger(completed)
    && completed >= 0 && completed <= total;
  const [start, end] = ranges[stage] || [0, 0];
  let local = start + (measured ? (end - start) * completed / total : 0);
  if (!linkKnowledge) local = (local - Math.min(40, Math.max(0, local - 30))) * 100 / 60;
  const percent = stage === 'refresh' ? 99 : Math.min(99, Math.floor((index * 100 + local) / count));
  const details = [];
  if (count > 1) details.push(`第 ${index + 1} / ${count} 个文件`);
  if (measured) details.push(`${completed.toLocaleString()} / ${total.toLocaleString()} ${unit || ''}`);
  return {
    step: stageText(stage, count > 1 ? fileName : ''), detail: details.join(' · '),
    preview: stage === 'preview', percent: stage === 'preview' && count === 1 ? null : percent,
  };
}

export function progressMarkup(progress, escape) {
  if (!progress) return '';
  const { step, detail, percent, done } = progress;
  return `<div class="import-progress${done ? ' import-progress--done' : ''}">
    <div class="import-progress__header">
      <span ${done ? '' : 'id="extraction-step"'} role="status">${escape(step)}</span>
      <strong id="extraction-percent">${percent == null ? '' : (done ? '100%' : '约 ' + percent + '%')}</strong>
    </div>
    <progress id="extraction-progress" aria-label="导入进度" max="100" ${percent == null ? '' : 'value="' + percent + '"'}></progress>
    <span id="extraction-detail">${escape(detail || '')}</span>
  </div>`;
}

export function completedProgress(results) {
  return results.length && results.every(result => result?.kgBuild?.status === 'ok' && !graphBuildError(result.kgBuild))
    ? { step: '导入完成', percent: 100, done: true } : null;
}

export function buildStatusText(result) {
  const build = result?.kgBuild;
  if (!build || build.status === 'skipped') {
    return result?.sourceType === 'image' && !result?.imageSummary?.partName
      ? '未识别到零件名称，已跳过入图和知识连接。'
      : '没有可入图的数据，已跳过知识连接。';
  }
  if (build.status !== 'ok') return '入图失败，请重试。';
  const { linking, postprocess } = build.summary || {};
  if (linking?.status === 'failed') return '抽取结果已入图，知识连接失败。';
  const status = linking?.status === 'disabled' ? '本次未开启知识连接'
    : linking?.status === 'completed' ? `知识连接完成，新增 ${Number(linking.writeback?.created_relationships || 0)} 条“相似”关系`
      : '未返回知识连接状态';
  return `抽取结果已入图，${status}${postprocess?.status === 'skipped' ? '，索引更新失败' : ''}。`;
}

export const graphBuildError = (build) => {
  if (!build || build.status === 'failed') return '图谱入库失败：' + (build?.error || '服务未返回入库结果');
  const { linking, postprocess } = build.summary || {};
  if (linking?.status === 'failed' || postprocess?.status === 'skipped') {
    return '抽取结果已入图，' + (linking?.status === 'failed' ? '知识连接失败' : '索引更新失败')
      + (postprocess?.error ? '：' + postprocess.error : '，请查看服务日志。');
  }
  return '';
};
