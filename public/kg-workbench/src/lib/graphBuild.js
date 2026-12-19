const stages = {
  submit: '正在提交抽取请求',
  verify: '正在核对表格和本体映射',
  receipt: '正在读取已完成的抽取结果',
  table: '正在抽取表格中的节点和关系',
  document: '正在抽取文档内容',
  image: '正在识别图片中的零件和技术要求',
  prepare: '正在整理抽取结果',
  wait: '正在等待写入图谱',
  ingest: '正在将节点和关系写入图谱',
  read: '正在读取最新图谱',
  link: '正在准备知识连接',
  linkText: '正在进行知识连接，计算节点文本向量',
  linkStructure: '正在进行知识连接，分析图谱结构',
  linkMatch: '正在进行知识连接，匹配相似节点',
  writeLinks: '正在将“相似”关系写入图谱',
  index: '正在更新检索索引',
  version: '正在保存图谱版本',
  refresh: '正在刷新图谱信息',
};

export function stageText(stage, fileName = '') {
  return (fileName ? fileName + ' · ' : '') + (stages[stage] || '正在处理') + '…';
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
  const postprocess = build.summary?.postprocess;
  if (postprocess?.status === 'skipped' && postprocess.error) {
    return '抽取结果已入图，' + (build.summary.linking?.status === 'failed' ? '知识连接失败：' : '索引更新失败：') + postprocess.error;
  }
  return '';
};
