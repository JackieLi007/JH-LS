const actions = { added: '新增', deleted: '删除', modified: '修改' };
const kinds = { node: '节点', relationship: '关系' };
const escape = value => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;')
  .replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&#39;');

export function bindVersionComparison(root, history, graph, request, busy) {
  const compare = root.querySelector('#compare-versions');
  if (!compare || !graph) return;
  const clear = root.querySelector('#clear-comparison');
  const boxes = root.querySelectorAll('[data-compare-id]');
  const selected = () => history.versions.filter(v => history.compareIds.includes(v.versionId)).reverse();
  const sync = () => {
    const versions = selected();
    const count = versions.length;
    for (const box of boxes) {
      box.checked = history.compareIds.includes(box.dataset.compareId);
      box.disabled = busy || (!box.checked && count >= 3);
    }
    clear.hidden = !count;
    clear.disabled = busy;
    compare.disabled = busy || count < 2 || count > 3;
    root.querySelector('#compare-selection').textContent = history.total < 2 ? '至少需要 2 个历史版本'
      : !count ? '勾选 2–3 个版本进行比较'
        : '已选 ' + versions.map(v => v.versionLabel).join('、') + (count === 1 ? '，请再选 1–2 个' : '');
  };
  for (const box of boxes) {
    box.addEventListener('change', () => {
      history.compareIds = Array.from(boxes).filter(input => input.checked)
        .map(input => input.dataset.compareId).slice(0, 3);
      sync();
    });
  }
  clear.addEventListener('click', () => {
    history.compareIds = [];
    sync();
  });
  compare.addEventListener('click', () => {
    if (!compare.disabled) openComparison(root, graph, selected(), request);
  });
  sync();
}

function display(value) {
  if (value == null) return '（无）';
  if (value === '') return '（空字符串）';
  return escape(typeof value === 'string' ? value : JSON.stringify(value));
}

function renderFields(row) {
  const fields = row.fields.map(item => {
    const value = row.action === 'modified'
      ? `<del>${display(item.before)}</del> → <ins>${display(item.after)}</ins>`
      : display(row.action === 'deleted' ? item.before : item.after);
    return `<div><b>${escape(item.field)}</b> ${value}</div>`;
  });
  if (!fields.length) return '<span class="diff-muted">—</span>';
  if (fields.length <= 2) return fields.join('');
  return `${fields[0]}<details><summary>另有 ${fields.length - 1} 个字段</summary>${fields.slice(1).join('')}</details>`;
}

export function comparisonRows(rows) {
  return rows.map(row => {
    const node = row.kind === 'node';
    const name = node ? escape(row.name)
      : `${escape(row.source)} <span class="diff-arrow">→</span> ${escape(row.target)}`;
    const id = node ? row.id : row.sourceId + ' → ' + row.targetId;
    return `<tr>
      <td><span class="diff-action diff-${row.action}">${actions[row.action]}</span></td>
      <td><span class="diff-muted">${kinds[row.kind]}</span> ${escape(row.type)}</td>
      <td class="diff-name" title="${escape(id)}">${name}</td>
      <td class="diff-fields">${renderFields(row)}</td>
    </tr>`;
  }).join('');
}

function openComparison(root, graph, versions, request) {
  const versionIds = versions.map(v => v.versionId);
  const pairs = [[versions[0], versions.at(-1)]];
  if (versions.length === 3) pairs.push(versions.slice(0, 2), versions.slice(1));
  const dialog = document.createElement('dialog');
  dialog.className = 'version-compare';
  dialog.setAttribute('aria-labelledby', 'compare-title');
  const options = labels => Object.entries(labels).map(([value, label]) =>
    `<option value="${value}">${label}</option>`).join('');
  dialog.innerHTML = `
    <header class="diff-header"><div><h2 id="compare-title">图谱版本比较</h2>
      <span class="diff-muted">${escape(graph.name || graph.database)} · 按较早版本到较新版本显示净变化</span></div>
      <button type="button" aria-label="关闭比较" class="diff-close" autofocus>×</button>
    </header>
    <div class="diff-body">
      <div class="diff-pairs" role="group" aria-label="比较区间">
        ${pairs.map(([a, b], i) => `<button type="button" data-pair="${i}">${escape(a.versionLabel)} → ${escape(b.versionLabel)}</button>`).join('')}
      </div>
      <div class="diff-warning" role="alert" hidden></div>
      <div class="diff-summary"></div>
      <form class="diff-filters" role="search">
        <select name="kind" aria-label="比较对象"><option value="">全部对象</option>${options(kinds)}</select>
        <select name="action" aria-label="变更方式"><option value="">全部变更</option>${options(actions)}</select>
        <select name="type" aria-label="节点或关系类型"><option value="">全部类型</option></select>
        <input type="search" name="query" maxlength="200" aria-label="搜索差异" placeholder="搜索名称、字段或属性值">
        <button type="button" class="compare-clear" data-reset>重置筛选</button>
      </form>
      <div class="diff-list" aria-live="polite"></div>
    </div>
    <footer class="diff-footer"><span role="status"></span>
      <div><button class="secondary-btn" data-page="-1">上一页</button>
        <span class="diff-page"></span><button class="secondary-btn" data-page="1">下一页</button></div>
    </footer>`;
  root.append(dialog);
  const find = selector => dialog.querySelector(selector);
  const form = find('form');
  const controls = form.elements;
  const list = find('.diff-list');
  const status = find('[role="status"]');
  const summary = find('.diff-summary');
  const warning = find('.diff-warning');
  const prev = find('[data-page="-1"]');
  const next = find('[data-page="1"]');
  let pair = 0;
  let page = 1;
  let timer;
  let pending;

  const load = async (newPage = 1) => {
    clearTimeout(timer);
    pending?.abort();
    const controller = new AbortController();
    pending = controller;
    const filters = Object.fromEntries(new FormData(form));
    for (const button of dialog.querySelectorAll('[data-pair]')) {
      button.setAttribute('aria-pressed', String(Number(button.dataset.pair) === pair));
    }
    list.setAttribute('aria-busy', 'true');
    prev.disabled = next.disabled = true;
    status.textContent = '正在比较版本…';
    try {
      const data = await request('/api/kg/versions/compare', {
        method: 'POST', signal: controller.signal,
        body: JSON.stringify({ versionIds, pair, page: newPage, ...filters }),
      });
      if (controller.signal.aborted) return;
      if (data.graphDatabase !== graph.database || data.pair !== pair) throw new Error('比较结果与所选图谱或版本不一致。');
      page = data.page;
      const pages = Math.max(1, Math.ceil(data.filtered / data.pageSize));
      const types = filters.kind ? data.types[filters.kind] : [...new Set(Object.values(data.types).flat())];
      controls.type.innerHTML = '<option value="">全部类型</option>' +
        types.map(t => `<option value="${escape(t)}">${escape(t)}</option>`).join('');
      controls.type.value = filters.type;
      warning.hidden = !data.incompleteVersions.length;
      warning.textContent = data.incompleteVersions.join('、') + ' 的历史变更明细不完整，仅显示可核对的差异。';
      summary.innerHTML = Object.entries(kinds).map(([kind, label]) => `<div><strong>${label}</strong>
        ${Object.entries(actions).map(([action, text]) =>
          `<button type="button" class="diff-${action}" data-kind="${kind}" data-action="${action}"
            title="筛选${text}${label}" aria-label="${text}${label} ${data.counts[kind][action]}" aria-pressed="${filters.kind === kind && filters.action === action}">
            ${text} <b>${data.counts[kind][action]}</b></button>`).join('')}</div>`).join('');
      list.innerHTML = data.filtered
        ? `<table><thead><tr><th>变更</th><th>对象类型</th><th>节点名称 / 关系方向</th><th>属性明细</th></tr></thead>
            <tbody>${comparisonRows(data.rows)}</tbody></table>`
        : `<p>${data.total ? '没有符合筛选条件的差异。' : warning.hidden ? '这两个版本的节点和关系没有差异。' : '暂无可核对的差异。'}</p>`;
      list.scrollTop = 0;
      status.textContent = data.filtered === data.total ? `共 ${data.total} 项差异` : `筛选出 ${data.filtered} 项，共 ${data.total} 项差异`;
      find('.diff-page').textContent = `${page} / ${pages}`;
      prev.disabled = page <= 1;
      next.disabled = page >= pages;
    } catch (error) {
      if (controller.signal.aborted) return;
      summary.innerHTML = '';
      warning.hidden = true;
      list.innerHTML = `<p role="alert">${escape(error.message || '版本比较失败。')}</p>`;
      status.textContent = '未能完成比较';
      find('.diff-page').textContent = '';
    } finally {
      if (!controller.signal.aborted) list.removeAttribute('aria-busy');
    }
  };
  form.addEventListener('submit', event => { event.preventDefault(); load(); });
  form.addEventListener('change', event => {
    if (event.target === controls.kind) controls.type.value = '';
    if (event.target !== controls.query) load();
  });
  controls.query.addEventListener('input', () => {
    clearTimeout(timer);
    timer = setTimeout(load, 250);
  });
  dialog.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (!button) return;
    if (button.classList.contains('diff-close')) return dialog.close();
    const data = button.dataset;
    if (data.page) return load(page + Number(data.page));
    if (data.pair !== undefined) {
      if (pair === Number(data.pair)) return;
      pair = Number(data.pair);
      summary.innerHTML = list.innerHTML = '';
      warning.hidden = true;
      controls.type.innerHTML = '<option value="">全部类型</option>';
      form.reset();
    } else if (data.kind) {
      const toggleOff = button.getAttribute('aria-pressed') === 'true';
      controls.kind.value = toggleOff ? '' : data.kind;
      controls.action.value = toggleOff ? '' : data.action;
      controls.type.value = '';
    } else if (data.reset !== undefined) {
      form.reset();
    } else return;
    load();
  });
  dialog.addEventListener('close', () => {
    clearTimeout(timer);
    pending?.abort();
    dialog.remove();
  });
  dialog.showModal();
  load();
}
