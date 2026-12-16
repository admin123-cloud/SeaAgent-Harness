const state = { incidents: [], current: null };
const $ = id => document.getElementById(id);

const statusLabel = {
  CREATED: '已创建',
  PLANNING: '规划中',
  DIAGNOSING: '诊断中',
  ACTING: '执行中',
  VERIFYING: '验证中',
  RESOLVED: '已解决',
  BLOCKED: '已阻塞',
  FAILED: '失败',
};

function esc(v) {
  return String(v ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
    "'": '&#39;',
  }[c]));
}

function time(v) {
  return v ? new Date(v).toLocaleString('zh-CN', { hour12: false }) : '';
}

async function api(path, opt = {}) {
  const r = await fetch(path, {
    headers: { 'Content-Type': 'application/json' },
    ...opt,
  });
  const d = await r.json();
  if (!r.ok) throw Error(d.error || '请求失败');
  return d;
}

async function loadList() {
  state.incidents = await api('/api/incidents');
  $('incident-list').innerHTML = state.incidents.map(i => `
    <div class="incident ${state.current && state.current.incident.incident_id === i.incident_id ? 'active' : ''}" data-id="${esc(i.incident_id)}">
      <div class="title">${esc(i.goal)}</div>
      <div class="meta">
        <span>${esc(i.incident_id.slice(0, 8))}</span>
        <span class="status status-${esc(i.status)}">${statusLabel[i.status] || i.status}</span>
      </div>
    </div>
  `).join('');
  document.querySelectorAll('.incident').forEach(x => {
    x.onclick = () => openIncident(x.dataset.id);
  });
}

async function openIncident(id) {
  state.current = await api('/api/incidents/' + encodeURIComponent(id));
  render();
  loadList();
}

function render() {
  const c = state.current;
  if (!c) return;

  $('page-title').textContent = c.incident.goal;
  $('page-id').textContent = c.incident.incident_id;
  $('delete-btn').hidden = false;

  $('incident-meta').innerHTML = `
    <div class="kv">
      <b>状态</b>
      <span class="status status-${esc(c.incident.status)}">${statusLabel[c.incident.status] || c.incident.status}</span>
      <b>阶段</b>
      <span>${esc(c.incident.stage || '尚未开始')}</span>
      <b>环境</b>
      <span>${esc(Object.entries(c.incident.environment || {}).map(([k, v]) => k + '=' + v).join('，') || '未填写')}</span>
      <b>更新时间</b>
      <span>${time(c.incident.updated_at)}</span>
    </div>
  `;

  const msgs = c.entries.filter(e => e.kind === 'message');
  $('workspace').innerHTML = `
    <div class="chat">
      ${msgs.map(m => `
        <div class="bubble ${m.role === 'user' ? 'user' : 'assistant'}">${esc(m.content)}<span class="time">${time(m.created_at)}</span></div>
      `).join('') || '<div class="empty" style="height:180px"><div>发送第一条消息，开始本次事件定位</div></div>'}
    </div>
    <div class="composer">
      <textarea id="message" placeholder="补充现象、日志或想让 Agent 核查的目标…"></textarea>
      <button class="send" id="send">发送</button>
    </div>
  `;
  $('send').onclick = sendMessage;
  $('message').addEventListener('keydown', e => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      sendMessage();
    }
  });

  const entries = c.entries.filter(e => e.kind !== 'message');
  const transitions = (c.incident.status_history || []).map(t => ({
    content: `状态：${statusLabel[t.from_status] || t.from_status} → ${statusLabel[t.to_status] || t.to_status}`,
    data: t.reason ? { reason: t.reason } : {},
    created_at: t.changed_at,
  }));
  const traces = entries
    .map(e => ({ content: e.content, data: e.data, created_at: e.created_at }))
    .concat(transitions)
    .sort((a, b) => new Date(a.created_at) - new Date(b.created_at));

  $('timeline').innerHTML = traces.map(e => `
    <div class="trace">
      <div class="trace-head">${esc(e.content)}</div>
      ${Object.keys(e.data || {}).length ? `<div class="trace-body">${esc(JSON.stringify(e.data, null, 2))}</div>` : ''}
      <div class="trace-time">${time(e.created_at)}</div>
    </div>
  `).join('') || '<div style="font-size:12px;color:#94a3b8">暂无过程记录</div>';

  $('evidence-list').innerHTML = c.incident.evidence.map(e => `
    <div class="evidence"><b>${esc(e.kind)} · ${esc(e.evidence_id)}</b>${esc(e.summary)}</div>
  `).join('') || '<div style="font-size:12px;color:#94a3b8">暂无证据</div>';
}

async function sendMessage() {
  const input = $('message');
  const content = input.value.trim();
  const btn = $('send');
  if (!content) return;
  btn.disabled = true;
  try {
    state.current = await api(
      '/api/incidents/' + encodeURIComponent(state.current.incident.incident_id) + '/messages',
      { method: 'POST', body: JSON.stringify({ content }) }
    );
    render();
    loadList();
  } catch (e) {
    alert(e.message);
  } finally {
    btn.disabled = false;
  }
}

function renderMcpResult(ok, data) {
  const box = $('mcp-result');
  const dot = $('mcp-dot');
  box.className = 'mcp-result ' + (ok ? 'ok' : 'err');
  if (ok) {
    dot.className = 'mcp-dot ok';
    dot.title = '连接正常';
    const pods = Array.isArray(data.pods) ? data.pods : [];
    const rows = pods.map(p => `
      <tr>
        <td>${esc(p.name || '-')}</td>
        <td>${esc(p.phase || p.status || '-')}</td>
        <td>${esc(p.restarts ?? '-')}</td>
      </tr>
    `).join('');
    box.innerHTML = `
      <div class="mcp-head">
        <span>连接成功（Namespace: ${esc(data.namespace || '-')}）</span>
        <span class="mcp-badge ok">共 ${esc(data.pod_count ?? pods.length)} 个 Pod</span>
      </div>
      ${pods.length ? `
        <table class="pod-table">
          <thead><tr><th>Pod</th><th>阶段</th><th>重启</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
      ` : '<div style="color:#475569">该 Namespace 下暂无 Pod</div>'}
    `;
  } else {
    dot.className = 'mcp-dot err';
    dot.title = '连接失败';
    const cat = data.error_category || 'request_failed';
    const msg = data.message || data.error || '连接测试失败，请检查 kubeconfig 路径与集群权限';
    box.innerHTML = `
      <div class="mcp-head">
        <span>连接失败</span>
        <span class="mcp-badge err">${esc(cat)}</span>
      </div>
      <div>${esc(msg)}</div>
    `;
  }
}

$('mcp-btn').onclick = () => {
  $('mcp-modal').classList.remove('hidden');
  $('mcp-kubeconfig').focus();
};

$('mcp-close-btn').onclick = () => {
  $('mcp-modal').classList.add('hidden');
};

$('mcp-form').onsubmit = async e => {
  e.preventDefault();
  const btn = $('mcp-test-btn');
  const kubeconfig_path = $('mcp-kubeconfig').value.trim();
  const namespace = $('mcp-namespace').value.trim();
  if (!kubeconfig_path || !namespace) return;
  btn.disabled = true;
  btn.textContent = '测试中…';
  try {
    const r = await fetch('/api/mcp/test-connection', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ kubeconfig_path, namespace }),
    });
    const d = await r.json();
    renderMcpResult(Boolean(r.ok && d.ok !== false), d);
  } catch (err) {
    renderMcpResult(false, {
      error_category: 'network_error',
      message: err.message || '无法连接本地 Web 服务',
    });
  } finally {
    btn.disabled = false;
    btn.textContent = '测试连接';
  }
};

$('new-btn').onclick = () => {
  $('modal').classList.remove('hidden');
  $('goal').focus();
};

$('cancel-btn').onclick = () => {
  $('modal').classList.add('hidden');
};

$('new-form').onsubmit = async e => {
  e.preventDefault();
  try {
    const environment = {};
    if ($('namespace').value.trim()) environment.namespace = $('namespace').value.trim();
    if ($('resource').value.trim()) environment.resource = $('resource').value.trim();
    const d = await api('/api/incidents', {
      method: 'POST',
      body: JSON.stringify({ goal: $('goal').value, environment }),
    });
    $('modal').classList.add('hidden');
    e.target.reset();
    await loadList();
    await openIncident(d.incident_id);
  } catch (err) {
    alert(err.message);
  }
};

$('delete-btn').onclick = async () => {
  if (!state.current || !confirm('确定删除该事件及其全部过程记录吗？')) return;
  try {
    await api('/api/incidents/' + encodeURIComponent(state.current.incident.incident_id), {
      method: 'DELETE',
    });
    state.current = null;
    $('delete-btn').hidden = true;
    $('page-title').textContent = '选择一个事件开始';
    $('page-id').textContent = '';
    $('workspace').innerHTML = '<div class="empty"><div><strong>还没有打开事件</strong>从左侧新建或选择一个 SRE 事件</div></div>';
    $('timeline').innerHTML = '<div style="font-size:12px;color:#94a3b8">暂无过程记录</div>';
    $('incident-meta').textContent = '选择事件后显示';
    $('evidence-list').innerHTML = '<div style="font-size:12px;color:#94a3b8">暂无证据</div>';
    await loadList();
  } catch (e) {
    alert(e.message);
  }
};

loadList();
