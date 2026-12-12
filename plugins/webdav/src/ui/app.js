(function () {
'use strict';
const doc = window.XiaomiPluginClient ? window.XiaomiPluginClient.document : document;
const byId = id => doc.getElementById(id);
const client = window.XiaomiPluginClient;
const VERSION = '1.0.0';
let toastTimer = null, busy = false, statusData = null, desiredConfig = null;
let userRowsDirty = false;

function timer(callback, delay) {
  return client ? client.setTimer(callback, delay) : setTimeout(callback, delay);
}
function clearTimer(handle) {
  if (client) client.clearTimer(handle); else clearTimeout(handle);
}
async function api(action, data) {
  const controller = new AbortController();
  const guard = timer(() => controller.abort(), 60000);
  try {
    const options = { method: 'POST', credentials: 'same-origin', cache: 'no-store',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data || {}),
      signal: controller.signal };
    const response = client
      ? await client.request({ plugin: 'webdav', cgi: 'webdav.cgi', action, options })
      : await fetch('webdav.cgi?action=' + action, options);
    const raw = await response.text();
    let result;
    try { result = JSON.parse(raw); }
    catch (_) { throw new Error(raw.trim().startsWith('<')
      ? '接口返回了网页，请重新打开插件刷新客户端授权。'
      : '设备返回的数据格式异常，请稍后刷新。'); }
    if (!response.ok || !result.ok) throw new Error(result.error || '操作失败');
    return result;
  } finally { clearTimer(guard); }
}
async function apiText(action, data) {
  const options = { method: 'POST', credentials: 'same-origin', cache: 'no-store',
    headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data || {}) };
  const response = client
    ? await client.request({ plugin: 'webdav', cgi: 'webdav.cgi', action, options })
    : await fetch('webdav.cgi?action=' + action, options);
  const raw = await response.text();
  if (!response.ok || raw.trim().startsWith('{')) {
    let message = '导出失败';
    try { message = JSON.parse(raw).error || message; } catch (_) { /* keep default */ }
    throw new Error(message);
  }
  return raw;
}
function notify(message, error) {
  clearTimer(toastTimer);
  const toast = byId('toast');
  toast.textContent = message;
  toast.classList.toggle('error', !!error);
  toast.hidden = false;
  toastTimer = timer(() => { toast.hidden = true; }, error ? 12000 : 6000);
}
function showError(message, target) {
  const box = byId(target || 'error');
  box.textContent = message;
  box.hidden = false;
  notify(message, true);
}
function clearError() {
  byId('error').hidden = true;
  byId('cfgError').hidden = true;
}
function setBusy(on) {
  busy = on;
  doc.querySelectorAll('button').forEach(button => { button.disabled = on; });
  byId('refresh').classList.toggle('is-loading', on);
  doc.querySelector('.shell').setAttribute('aria-busy', on ? 'true' : 'false');
}
async function perform(action, data, after) {
  if (busy) return null;
  setBusy(true); clearError();
  try {
    const result = await api(action, data);
    if (after) after(result);
    if (result.message) notify(result.message);
    return result;
  } catch (error) {
    showError(error.name === 'AbortError' ? '操作超时，请刷新状态后再重试' : error.message);
    return null;
  } finally { setBusy(false); }
}
function switchPage(page) {
  doc.querySelectorAll('.tab[data-page]').forEach(tab => {
    const active = tab.dataset.page === page;
    tab.classList.toggle('active', active);
    tab.setAttribute('aria-current', active ? 'page' : 'false');
  });
  doc.querySelectorAll('.page').forEach(panel => panel.classList.toggle('active', panel.id === 'page-' + page));
  doc.querySelector('.shell').scrollTop = 0;
}
function pill(element, text, state) {
  element.textContent = text;
  if (state) element.dataset.state = state; else delete element.dataset.state;
}
function cell(row, text, className) {
  const td = doc.createElement('td');
  td.textContent = text;
  if (className) td.className = className;
  row.appendChild(td);
  return td;
}
function renderStatus(result) {
  statusData = result;
  desiredConfig = result.desired;
  const state = result.state || {};
  const effective = state.effective || {};
  const glob = effective.global || desiredConfig.global;
  const service = state.service || {};
  pill(byId('stGlobal'), glob.enabled ? '已开启' : '已关闭', glob.enabled ? 'on' : 'off');
  pill(byId('stService'), service.active ? '运行中' : '已停止', service.active ? 'on' : 'off');
  byId('stFixed').textContent = String(state.service ? state.service.fixedHttpsPort : 5000) + '（固定）';
  byId('stHttp').textContent = String(glob.httpPort);
  byId('stHttps').textContent = String(glob.httpsPort);
  byId('stListening').textContent = (service.listening || []).length
    ? (service.listening || []).join(' / ') : '未检测到';
  byId('stRevision').textContent = state.appliedRevision !== undefined
    ? String(state.appliedRevision) : '尚未应用';
  byId('stApplied').textContent = state.appliedAt || '—';
  const pending = byId('pending');
  if (result.pending || !result.hasState) {
    pending.textContent = result.hasState
      ? '配置已提交，正在等待 root 应用代理落地（最长约 15 秒）。'
      : 'root 应用代理尚未写出状态，请确认已按安装说明执行 installer/deploy.sh。';
    pending.hidden = false;
  } else { pending.hidden = true; }
  if (result.errors && result.errors.length) showError(result.errors.join('；'));
  const body = byId('stUsers');
  body.textContent = '';
  const users = result.users || [];
  const stateUsers = state.users || {};
  if (!users.length) {
    const row = doc.createElement('tr'); cell(row, '未发现 u 账号'); row.lastChild.colSpan = 4; body.appendChild(row);
  }
  users.forEach(name => {
    const item = stateUsers[name] || {};
    const row = doc.createElement('tr');
    const first = doc.createElement('td'); first.className = 'wd-account'; first.textContent = name; row.appendChild(first);
    cell(row, item.enabled === false ? '已禁用' : '启用', item.enabled === false ? 'wd-result-no' : 'wd-result-ok');
    cell(row, item.root || '/pool0/data/');
    cell(row, item.hasPassword === false ? '未设置系统密码' : '已设置');
    body.appendChild(row);
  });
  renderConfigForm(result);
  renderUserRows(result);
  byId('aboutPermission').textContent = result.limits.permissionModel;
  const account = byId('logAccount');
  const known = new Set(Array.from(account.options).map(option => option.value));
  users.forEach(name => {
    if (known.has(name)) return;
    const option = doc.createElement('option'); option.value = name; option.textContent = name; account.appendChild(option);
    known.add(name);
  });
}
function renderConfigForm(result) {
  const config = result.desired || desiredConfig;
  byId('cfgEnabled').checked = config.global.enabled;
  byId('cfgHttpPort').value = config.global.httpPort;
  byId('cfgHttpsPort').value = config.global.httpsPort;
  pill(byId('cfgGlobalPill'), config.global.enabled ? '已开启' : '已关闭', config.global.enabled ? 'on' : 'off');
}
function renderUserRows(result) {
  // A background status refresh must never wipe edits the user has not saved.
  if (userRowsDirty) return;
  const body = byId('userRows');
  body.textContent = '';
  const users = result.users || [];
  const config = result.desired || {};
  const stateUsers = (result.state && result.state.users) || {};
  users.forEach(name => {
    const saved = (config.users || {})[name] || {};
    const row = doc.createElement('tr');
    const first = doc.createElement('td'); first.className = 'wd-account'; first.textContent = name; row.appendChild(first);
    const enableCell = doc.createElement('td');
    const checkbox = doc.createElement('input');
    checkbox.type = 'checkbox'; checkbox.checked = saved.enabled !== false;
    checkbox.dataset.user = name; checkbox.dataset.field = 'enabled';
    checkbox.setAttribute('aria-label', '启用 ' + name + ' 的 WebDAV');
    checkbox.addEventListener('change', () => { userRowsDirty = true; });
    enableCell.appendChild(checkbox); row.appendChild(enableCell);
    const rootCell = doc.createElement('td');
    const input = doc.createElement('input');
    input.type = 'text'; input.value = saved.root || '/pool0/data/';
    input.dataset.user = name; input.dataset.field = 'root';
    input.setAttribute('aria-label', name + ' 的 WebDAV 根路径');
    input.addEventListener('input', () => { userRowsDirty = true; });
    rootCell.appendChild(input); row.appendChild(rootCell);
    const stateItem = stateUsers[name] || {};
    cell(row, stateItem.hasPassword === false ? '未设置密码，无法登录' : '可登录');
    body.appendChild(row);
  });
  const list = byId('urlList');
  list.textContent = '';
  if (!Object.keys(stateUsers).length) {
    const p = doc.createElement('p'); p.className = 'note'; p.textContent = '生效后显示'; list.appendChild(p);
  }
  Object.keys(stateUsers).sort().forEach(name => {
    const item = stateUsers[name];
    if (item.enabled === false) return;
    const row = doc.createElement('div'); row.className = 'wd-url-row';
    const strong = doc.createElement('strong'); strong.textContent = name; row.appendChild(strong);
    const code = doc.createElement('code'); code.textContent = item.url || '—'; row.appendChild(code);
    const button = doc.createElement('button'); button.type = 'button'; button.textContent = '复制';
    button.onclick = () => copyText(item.url || '', button);
    row.appendChild(button);
    const http = doc.createElement('code'); http.textContent = item.httpUrl || '—'; row.appendChild(http);
    list.appendChild(row);
  });
}
function copyText(text, button) {
  const done = () => { button.textContent = '已复制'; timer(() => { button.textContent = '复制'; }, 2000); };
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(done).catch(() => notify('复制失败，请手动选中地址', true));
  } else {
    notify('当前环境不支持自动复制，请手动选中地址', true);
  }
}
function normalizeRoot(value) {
  let root = String(value || '').trim();
  if (!root.startsWith('/')) root = '/' + root;
  root = root.replace(/\/{2,}/g, '/');
  if (!root.endsWith('/')) root += '/';
  return root;
}
function collectConfig() {
  const users = {};
  doc.querySelectorAll('#userRows input[data-user]').forEach(input => {
    const name = input.dataset.user;
    users[name] = users[name] || { enabled: true, root: '/pool0/data/' };
    if (input.dataset.field === 'enabled') users[name].enabled = input.checked;
    else users[name].root = normalizeRoot(input.value);
  });
  return {
    global: {
      enabled: byId('cfgEnabled').checked,
      httpPort: Number(byId('cfgHttpPort').value),
      httpsPort: Number(byId('cfgHttpsPort').value)
    },
    users: users
  };
}
function validateLocally(config) {
  const range = (statusData && statusData.limits && statusData.limits.portRange) || [5001, 60000];
  const fixed = (statusData && statusData.limits && statusData.limits.fixedPort) || 5000;
  for (const key of ['httpPort', 'httpsPort']) {
    const value = config.global[key];
    if (!Number.isInteger(value) || value < range[0] || value > range[1]) {
      return (key === 'httpPort' ? 'HTTP' : 'HTTPS') + ' 端口必须是 ' + range[0] + '~' + range[1] + ' 的整数';
    }
    if (value === fixed) return '端口不能占用系统固定的 ' + fixed;
  }
  if (config.global.httpPort === config.global.httpsPort) return 'HTTP 与 HTTPS 端口不能相同';
  for (const name of Object.keys(config.users)) {
    const root = config.users[name].root;
    if (!/^\/(pool[0-9]+|usb[A-Za-z0-9_-]*)\/[^/]+(?:\/[^/]+)*\/$/.test(root)) {
      return name + ' 的根路径需形如 /pool0/data/ 或 /pool0/data/子目录/';
    }
    if (root.indexOf('..') >= 0) return name + ' 的根路径不能包含 ..';
  }
  return null;
}
function setResult(id, text, ok) {
  const box = byId(id);
  box.textContent = text;
  box.className = ok ? 'notice info' : 'notice error';
  box.hidden = false;
}
function renderPortCheck(result) {
  const box = byId('portCheckResult');
  box.textContent = '';
  (result.results || []).forEach(item => {
    const node = doc.createElement('div');
    node.className = 'wd-check-item';
    node.textContent = item.message;
    node.style.color = item.state === 'occupied' || item.state === 'invalid'
      ? 'var(--red)' : item.state === 'reserved' ? 'var(--amber)' : 'var(--success)';
    box.appendChild(node);
  });
  const summary = doc.createElement('div');
  summary.className = 'wd-check-item';
  summary.textContent = result.safe
    ? '检测通过：两个端口都没有冲突，可以保存。'
    : '存在冲突或无效端口，请先更换后再保存。';
  box.appendChild(summary);
  if (result.note) {
    const note = doc.createElement('p');
    note.className = 'note';
    note.textContent = result.note;
    box.appendChild(note);
  }
}
function logFilters(format) {
  return {
    account: byId('logAccount').value,
    kind: byId('logKind').value,
    result: byId('logResult').value,
    keyword: byId('logKeyword').value.trim(),
    limit: Number(byId('logLimit').value) || 120,
    format: format || 'json'
  };
}
function renderLogs(result) {
  byId('logNote').textContent = (result.note || '') + ' 本次返回 ' + result.total +
    ' 条，其中未认证探测 ' + (result.unauthenticated || 0) + ' 条。';
  const body = byId('logRows');
  body.textContent = '';
  if (!result.entries.length) {
    const row = doc.createElement('tr'); cell(row, '没有匹配的记录'); row.lastChild.colSpan = 7; body.appendChild(row);
    return;
  }
  result.entries.forEach(item => {
    const row = doc.createElement('tr');
    cell(row, item.time); cell(row, item.account); cell(row, item.source); cell(row, item.method);
    cell(row, item.path);
    const resultCell = cell(row, item.result + ' (' + item.status + ')',
      item.status < 300 ? 'wd-result-ok' : 'wd-result-no');
    resultCell.setAttribute('title', 'HTTP ' + item.status);
    cell(row, item.duration);
    body.appendChild(row);
  });
}
function renderAudit(result) {
  const box = byId('auditRows');
  box.textContent = '';
  if (!result.entries.length) {
    const p = doc.createElement('p'); p.className = 'note'; p.textContent = '暂无操作记录'; box.appendChild(p);
    return;
  }
  result.entries.forEach(item => {
    const line = doc.createElement('div'); line.className = 'wd-audit-item';
    const when = doc.createElement('span'); when.textContent = item.time || ''; line.appendChild(when);
    const who = doc.createElement('span'); who.textContent = item.account || ''; line.appendChild(who);
    const what = doc.createElement('strong'); what.textContent = item.action || ''; line.appendChild(what);
    const detail = doc.createElement('span'); detail.textContent = (item.summary || '') + ' · ' + (item.result || '');
    line.appendChild(detail);
    box.appendChild(line);
  });
}
function renderSelfTest(result, capabilities) {
  const box = byId('selftestResult');
  box.textContent = '';
  if (capabilities) {
    const item = doc.createElement('div'); item.className = 'wd-check-item';
    item.textContent = capabilities.note;
    box.appendChild(item);
  }
  Object.keys(result.ports || {}).forEach(port => {
    const item = doc.createElement('div'); item.className = 'wd-check-item';
    item.textContent = port + '：' + result.ports[port];
    box.appendChild(item);
  });
  if (result.note) {
    const item = doc.createElement('div'); item.className = 'wd-check-item';
    item.textContent = result.note;
    box.appendChild(item);
  }
}
async function reloadAll() {
  const result = await perform('status', {}, renderStatus);
  if (result) {
    byId('pluginVersion').textContent = '插件版本 ' + VERSION + ' · 系统账号 WebDAV 控制台';
  }
}
doc.querySelectorAll('.tab[data-page]').forEach(tab => { tab.onclick = () => switchPage(tab.dataset.page); });
byId('refresh').onclick = () => {
  if (window.XiaomiPluginWorkbench && window.XiaomiPluginWorkbench.refresh) {
    return window.XiaomiPluginWorkbench.refresh(byId('refresh'), reloadAll);
  }
  return reloadAll();
};
function announceSave(text, ok) {
  // Persistent inline result on BOTH pages: a transient toast at the bottom of
  // a scrolled panel is easy to miss, which used to look like "no feedback".
  setResult('configSaveResult', text, ok);
  setResult('userSaveResult', text, ok);
}
async function saveFrom() {
  const config = collectConfig();
  const problem = validateLocally(config);
  if (problem) {
    showError(problem, 'cfgError');
    announceSave('保存失败：' + problem, false);
    return;
  }
  const result = await perform('save_config', config);
  if (!result) {
    announceSave('保存失败：' + (byId('error').textContent || '请求未完成，请重试'), false);
    return;
  }
  const saved = result.saved || config;
  desiredConfig = saved;
  userRowsDirty = false;
  renderConfigForm({ desired: saved });
  renderUserRows({ users: (statusData && statusData.users) || [], desired: saved,
                   state: (statusData && statusData.state) || {} });
  const roots = Object.keys(saved.users || {}).map(name => name + ' → ' + saved.users[name].root).join('；');
  announceSave('已保存：' + (result.message || '配置已提交') +
               (roots ? ' 根路径：' + roots : '') + ' 配置会在约 15 秒内生效，刷新不会还原。', true);
  await reloadAll();
}
byId('saveConfig').onclick = saveFrom;
byId('saveUsers').onclick = saveFrom;
byId('checkPorts').onclick = async () => {
  const result = await perform('check_ports', {
    httpPort: Number(byId('cfgHttpPort').value),
    httpsPort: Number(byId('cfgHttpsPort').value)
  });
  if (result) renderPortCheck(result);
};
byId('resetConfig').onclick = async () => {
  const result = await perform('reset_config', {});
  if (result) {
    userRowsDirty = false;
    announceSave('已恢复：' + (result.message || '已恢复默认配置'), true);
    await reloadAll();
  } else {
    announceSave('恢复默认失败：' + (byId('error').textContent || '请求未完成'), false);
  }
};
byId('refreshUsers').onclick = () => {
  userRowsDirty = false;
  byId('userSaveResult').hidden = true;
  reloadAll();
};
byId('loadLogs').onclick = async () => {
  const result = await perform('logs', logFilters(), renderLogs);
  if (result) switchPage('logs');
};
byId('exportLogs').onclick = async () => {
  if (busy) return;
  setBusy(true); clearError();
  try {
    const text = await apiText('logs', logFilters('csv'));
    const blob = new Blob([text], { type: 'text/csv;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = doc.createElement('a');
    link.href = url; link.download = 'webdav-access-' + Date.now() + '.csv';
    doc.body.appendChild(link); link.click(); doc.body.removeChild(link);
    timer(() => URL.revokeObjectURL(url), 3000);
    notify('日志已导出');
  } catch (error) { showError(error.message); }
  finally { setBusy(false); }
};
byId('loadAudit').onclick = () => perform('audit', {}, renderAudit);
byId('doSelftest').onclick = () => perform('selftest', {}, result => renderSelfTest(result));
byId('showCapabilities').onclick = async () => {
  const result = await perform('capabilities', {});
  if (result) {
    const self = await api('selftest', {}).catch(() => ({ ports: {} }));
    renderSelfTest(self, result);
    notify('已显示能力边界，请查看「端口连通自检」区域');
  }
};
reloadAll();
})();
