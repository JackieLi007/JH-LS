import assert from 'node:assert/strict'
import test from 'node:test'
import { buildStatusText, completedProgress, graphBuildError, importProgress, stageText } from '../public/kg-workbench/src/lib/graphBuild.js'

test('live extraction decodes stage counts and split UTF-8 results', async () => {
  globalThis.window = {}
  const { requestJson } = await import('../public/kg-workbench/src/api/client.js')
  const text = '{"stage":"table","completed":8,"total":10,"unit":"行"}\n\n{"stage":"linkMatch"}\n{"status":200,"result":{"name":"组件"}}\n'
  const bytes = new TextEncoder().encode(text)
  globalThis.fetch = async (_, options) => {
    assert.equal(options.headers.Accept, 'application/x-ndjson')
    return new Response(new ReadableStream({
      start(controller) {
        for (let i = 0; i < bytes.length; i += 3) controller.enqueue(bytes.slice(i, i + 3))
        controller.close()
      },
    }), { headers: { 'Content-Type': 'application/x-ndjson' } })
  }
  const messages = []
  const result = await requestJson('/api/extract', { onStage: (stage, event) => {
    if (stage === 'table') assert.equal(importProgress(stage, event).detail, '8 / 10 行')
    messages.push(stageText(stage, '表格.csv'))
  } })
  assert.deepEqual(messages, ['表格.csv · 正在抽取表格中的节点和关系…', '表格.csv · 正在进行知识连接，匹配相似节点…'])
  assert.deepEqual(result, { name: '组件' })
})

test('batch progress keeps advancing across files, weights enabled stages and reserves completion for success', () => {
  for (const linkKnowledge of [false, true]) {
    let last = 0
    for (let index = 0; index < 3; index++) {
      const file = { count: 3, index, linkKnowledge, fileName: '数据.csv' }
      const stages = ['submit', 'table', 'prepare', 'ingest', 'ingestEdges', 'read',
        ...(linkKnowledge ? ['linkText', 'linkStructure', 'linkMatch', 'writeLinks'] : []),
        'index', 'indexStructure', 'saveIndex', 'version']
      for (const stage of stages) {
        for (const completed of [0, 6, 10]) {
          const progress = importProgress(stage, { completed, total: 10 }, file)
          assert.ok(progress.percent >= last && progress.percent < 100)
          assert.ok(progress.detail.includes('第 ' + (index + 1) + ' / 3 个文件'))
          last = progress.percent
        }
      }
    }
  }
  assert.ok(importProgress('index', {}, { linkKnowledge: false }).percent < importProgress('index').percent)
  assert.equal(importProgress('preview').percent, null)
  const ok = { kgBuild: { status: 'ok' } }
  const partial = { kgBuild: { status: 'ok', summary: { postprocess: { status: 'skipped', error: 'missing' } } } }
  assert.equal(completedProgress([ok, ok]).percent, 100)
  const failedLink = { kgBuild: { status: 'ok', summary: { linking: { status: 'failed' } } } }
  for (const other of [partial, failedLink, null, { kgBuild: { status: 'failed' } }, { kgBuild: { status: 'skipped' } }]) {
    assert.equal(completedProgress([ok, other]), null)
  }
})

test('an extraction error or truncated stream never looks like successful completion', async () => {
  const { requestJson } = await import('../public/kg-workbench/src/api/client.js')
  for (const [data, expected] of [['{"status":400,"result":{"error":"映射错误"}}\n', /映射错误/],
                                  ['{"stage":"ingest"}\n', /未收到处理结果/]]) {
    globalThis.fetch = async () => new Response(data, { headers: { 'Content-Type': 'application/x-ndjson' } })
    await assert.rejects(requestJson('/api/extract', { onStage() {} }), expected)
  }
})

test('link results distinguish a disabled run, zero new links and failed postprocessing', () => {
  const result = { kgBuild: { status: 'ok', summary: { linking: { status: 'disabled' } } } }
  const summary = result.kgBuild.summary
  assert.match(buildStatusText(result), /未开启知识连接/)
  summary.linking = { status: 'completed', writeback: { created_relationships: 0 } }
  assert.match(buildStatusText(result), /新增 0 条/)
  summary.linking.writeback.created_relationships = 3
  summary.postprocess = { status: 'skipped', error: 'error' }
  assert.match(buildStatusText(result), /新增 3 条.*索引更新失败/)
  assert.match(graphBuildError(result.kgBuild), /索引更新失败/)
  summary.linking = { status: 'failed' }
  assert.match(buildStatusText(result), /知识连接失败/)
  assert.match(graphBuildError(result.kgBuild), /知识连接失败/)
  assert.match(buildStatusText({ sourceType: 'image' }), /跳过入图/)
})

test('one switch controls extraction and its follow-up build, and stays locked in flight', async () => {
  globalThis.window = {}
  globalThis.localStorage = { getItem: () => 'sample' }
  const graph = { database: 'sample', name: '示例' }
  const requests = []
  globalThis.fetch = async (path, options) => {
    if (path === '/api/graphs') return Response.json({ graphs: [graph] })
    if (path === '/api/ontologies') return Response.json({ ontologies: [] })
    assert.equal(options.headers['X-KG-Database'], 'sample')
    if (path === '/api/extract') {
      requests.push(options.body.get('linkKnowledge'))
      return Response.json({ sourceType: 'document', tripleRows: [{ subject: '组件' }] })
    }
    assert.equal(path, '/api/kg/build')
    requests.push(JSON.parse(options.body).linkKnowledge)
    return Response.json({ status: 'ok', summary: { linking: { status: 'disabled' } } })
  }
  const { createApp } = await import('../public/kg-workbench/src/app.js')
  const controls = {}
  function control(key) {
    return { addEventListener(_, fn) { controls[key] = fn }, focus() {} }
  }
  const root = {
    querySelector: selector => control(selector),
    querySelectorAll: selector => selector === '[data-source-type]'
      ? [{ ...control('document'), dataset: { sourceType: 'document' } }]
      : [],
  }
  createApp(root, { currentPage: 'extract', embedded: true })
  await new Promise(resolve => setImmediate(resolve))
  controls.document()
  assert.match(root.innerHTML, /role="switch"[^>]*checked/)
  controls['#link-knowledge']({ target: { checked: false } })
  controls['#extract-document-file']({ target: { files: [new File(['test'], 'test.txt')] } })
  const running = controls['#extract-run-btn']()
  assert.match(root.innerHTML, /role="switch"[^>]*disabled/)
  assert.match(root.innerHTML, /正在提交抽取请求/)
  assert.match(root.innerHTML, /<progress /)
  await running
  assert.doesNotMatch(root.innerHTML, /id="extraction-step"/)
  assert.match(root.innerHTML, /100%/)
  assert.deepEqual(requests, ['false', false])
  assert.match(root.innerHTML, /本次未开启知识连接/)
})
