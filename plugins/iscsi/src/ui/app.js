(function () {
'use strict';
const doc = window.XiaomiPluginClient ? window.XiaomiPluginClient.document : document;
const byId = id => doc.getElementById(id);
const client = window.XiaomiPluginClient;
const VERSION = '1.0.0';
const PLUGIN = 'iscsi';
const CGI = 'iscsi.cgi';
let toastTimer = null, busy = false, statusData = null, configData = null;
let targetsDirty = false, dirTarget = null, dirPath = '';

function timer(callback, delay) {
  return client ? client.setTimer(callback, delay) : setTimeout(callback, delay);
}
function clearTimer(handle) {
  if (client) client.clearTimer(handle); else clearTimeout(handle);
}
// 新建 Target 的默认 IQN 带一段随机后缀，避免同名或跨设备重名冲突。
function randomSuffix() {
  const bytes = new Uint8Array(4);
  if (window.crypto && window.crypto.getRandomValues) {
    window.crypto.getRandomValues(bytes);
  } else {
    for (let i = 0; i < bytes.length; i++) bytes[i] = Math.floor(Math.random() * 256);
  }
  return Array.prototype.map.call(bytes, b => ('0' + b.toString(16)).slice(-2)).join('');
}
async function api(action, data) {
  const controller = new AbortController();
  const guard = timer(() => controller.abort(), 60000);
  try {
    const options = { method: 'POST', credentials: 'same-origin', cache: 'no-store',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data || {}),
      signal: controller.signal };
    const response = client
      ? await client.request({ plugin: PLUGIN, cgi: CGI, action, options })
      : await fetch(CGI + '?action=' + action, options);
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
  if (box) { box.textContent = message; box.hidden = false; }
  notify(message, true);
}
function clearError() {
  byId('error').hidden = true;
  const te = byId('targetError'); if (te) te.hidden = true;
}
function setBusy(on) {
  busy = on;
  doc.querySelectorAll('button').forEach(b => { b.disabled = on; });
}
function esc(text) {
  return String(text == null ? '' : text).replace(/[&<>"']/g, c => (
    {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
function pill(text, ok) {
  const cls = ok === true ? 'ok' : ok === false ? 'bad' : '';
  return '<span class="status-pill ' + cls + '">' + esc(text) + '</span>';
}

function renderStatus() {
  const state = statusData && statusData.state;
  const limits = statusData && statusData.limits || {};
  const svc = state && state.service || {};
  const targets = (state && state.targets) || [];
  const luncount = targets.reduce((n, t) => n + ((t.luns || []).length), 0);
  const sess = targets.reduce((n, t) => n + (t.sessions || 0), 0);
  const enabled = configData && configData.global && configData.global.enabled;
  byId('stGlobal').innerHTML = pill(enabled ? '开启' : '关闭', !!enabled);
  byId('stService').innerHTML = pill(svc.active ? '运行中' : '已停止', !!svc.active);
  byId('stPort').textContent = limits.port || 3260;
  byId('stThreads').textContent = svc.ioThreads != null ? svc.ioThreads : '—';
  byId('stTargets').textContent = targets.length;
  byId('stLuns').textContent = luncount;
  byId('stSessions').textContent = sess;
  byId('stRevision').textContent = state ? state.appliedRevision : '—';
  byId('stApplied').textContent = state ? (state.appliedAt || '—') : '—';
  const rows = targets.map(t =>
    '<tr><td>' + esc(t.name) + '</td><td>' + esc(t.tid) + '</td><td class="wd-mono">' + esc(t.iqn) +
    '</td><td>' + pill(t.enabled ? '启用' : '停用', !!t.enabled) + '</td><td>' + (t.luns || []).length +
    '</td><td>' + (t.sessions || 0) + '</td></tr>').join('');
  byId('stTargetRows').innerHTML = rows || '<tr><td colspan="6">暂无 Target，请在「Target 管理」添加</td></tr>';
  const pending = byId('pending');
  if (statusData && statusData.pending) {
    pending.textContent = '配置已保存，等待 root 代理应用（最长约 15 秒）…';
    pending.hidden = false;
  } else pending.hidden = true;
  if (statusData && statusData.errors && statusData.errors.length) {
    showError('应用错误：' + statusData.errors.join('；'));
  }
  // settings reflect desired config
  if (configData) {
    byId('cfgEnabled').checked = !!configData.global.enabled;
    byId('cfgThreads').value = configData.global.ioThreads || 4;
    byId('cfgGlobalPill').textContent = configData.global.enabled ? '开启' : '关闭';
  }
}

function renderSessions() {
  const state = statusData && statusData.state;
  // tgtadm exposes per-nexus initiator IQN + IP + sid via state when available.
  const nexus = (state && state.nexus) || [];
  if (!nexus.length) {
    byId('sessionRows').innerHTML = '<p class="note">当前没有活动的 iSCSI 会话</p>';
    return;
  }
  const targets = (state && state.targets) || [];
  const nameOf = iqn => {
    const hit = targets.filter(t => t.iqn === iqn)[0];
    return hit ? hit.name : '—';
  };
  byId('sessionRows').innerHTML =
    '<p class="note">断开会立即终止该 initiator 的连接（未写入的数据可能丢失），对方需重新连接。</p>' +
    '<div class="wd-table-wrap"><table class="wd-table"><thead><tr><th>Target</th><th>Target IQN</th>' +
    '<th>Initiator IQN</th><th>来源 IP</th><th>会话 ID</th><th>操作</th></tr></thead><tbody>' +
    nexus.map(n => {
      const canKick = Number.isInteger(n.tid) && Number.isInteger(n.sid);
      return '<tr><td>' + esc(nameOf(n.target)) + '</td><td class="wd-mono">' + esc(n.target) +
        '</td><td class="wd-mono">' + esc(n.initiator) + '</td><td>' + esc(n.ip) + '</td><td>' +
        (canKick ? esc(n.sid) : '—') + '</td><td>' +
        (canKick ? '<button type="button" class="session-kick" data-tid="' + n.tid +
          '" data-sid="' + n.sid + '">断开会话</button>' : '—') + '</td></tr>';
    }).join('') + '</tbody></table></div>';
}

async function disconnectSession(tid, sid) {
  if (!window.confirm('确定断开这个会话？该 initiator 会立即失去磁盘连接，未写入数据可能丢失。')) return;
  const requestId = 'kick-' + Date.now() + '-' + Math.floor(Math.random() * 100000);
  try {
    setBusy(true);
    await api('disconnect_session', {tid: tid, sid: sid, requestId: requestId});
    notify('断开请求已提交，等待 root 代理执行…');
    // Poll the published state for the matched result (agent runs ~15s).
    for (let i = 0; i < 20; i++) {
      await new Promise(resolve => timer(resolve, 1500));
      statusData = await api('status');
      const result = statusData.state && statusData.state.commandResult;
      if (result && result.requestId === requestId) {
        notify(result.message, !result.ok);
        renderStatus(); renderSessions();
        return;
      }
    }
    notify('已提交，但尚未收到执行结果，请稍后刷新会话', true);
  } catch (e) {
    showError(e.message);
  } finally { setBusy(false); }
}

function lunCardHtml(lun, li) {
  return '<div class="wd-lun lun-card" data-lun="' + li + '">' +
    '<div class="lun-card-head"><div class="lun-card-title"><span class="lun-badge">LUN ' + esc(li + 1) + '</span><span>磁盘镜像</span></div>' +
      '<button type="button" class="lun-remove btn-quiet-danger">移除</button></div>' +
    '<div class="iscsi-form-grid">' +
      '<label class="field"><span>LUN 名称</span><input type="text" class="lun-name" style="box-sizing:border-box!important;min-height:44px!important;padding:10px 12px!important;border:1px solid #e4eaf2!important;border-radius:8px!important;background:var(--bg,#f5f7fb)!important;color:var(--text,#20242a)!important;font-family:var(--font-ui,inherit)!important;font-size:16px!important;font-weight:400!important;line-height:24px!important;box-shadow:none!important;outline:0!important;appearance:none!important;-webkit-appearance:none!important" value="' + esc(lun.name || '') + '" placeholder="如 disk01" maxlength="32"></label>' +
      '<label class="field"><span>容量（GB）</span><input type="number" class="lun-size" style="box-sizing:border-box!important;min-height:44px!important;padding:10px 12px!important;border:1px solid #e4eaf2!important;border-radius:8px!important;background:var(--bg,#f5f7fb)!important;color:var(--text,#20242a)!important;font-family:var(--font-ui,inherit)!important;font-size:16px!important;font-weight:400!important;line-height:24px!important;box-shadow:none!important;outline:0!important;appearance:none!important;-webkit-appearance:none!important" min="1" max="16384" step="1" value="' + esc(lun.sizeGB || 10) + '"></label>' +
      '<label class="field"><span>存储池</span><input type="text" class="lun-pool" style="box-sizing:border-box!important;min-height:44px!important;padding:10px 12px!important;border:1px solid #e4eaf2!important;border-radius:8px!important;background:var(--bg,#f5f7fb)!important;color:var(--text,#20242a)!important;font-family:var(--font-ui,inherit)!important;font-size:16px!important;font-weight:400!important;line-height:24px!important;box-shadow:none!important;outline:0!important;appearance:none!important;-webkit-appearance:none!important" value="' + esc((configData && configData.defaultPool) || 'pool0') + '" readonly aria-readonly="true"><small>本机仅此一个存储池</small></label>' +
      '<label class="field wide"><span>磁盘目录</span><span class="dir-picker"><input type="text" class="lun-dir" style="box-sizing:border-box!important;min-height:44px!important;padding:10px 12px!important;border:1px solid #e4eaf2!important;border-radius:8px!important;background:var(--bg,#f5f7fb)!important;color:var(--text,#20242a)!important;font-family:var(--font-ui,inherit)!important;font-size:16px!important;font-weight:400!important;line-height:24px!important;box-shadow:none!important;outline:0!important;appearance:none!important;-webkit-appearance:none!important" value="' + esc(lun.dir || 'data/ISCSI') + '" maxlength="255" readonly aria-readonly="true"><button type="button" class="dir-pick">浏览…</button></span><small>在你自己的数据盘中选择文件夹</small></label>' +
    '</div>' +
  '</div>';
}

function targetCard(t, idx) {
  const chap = t.chapEnabled;
  const acl = t.aclMode === 'custom';
  const luns = (t.luns || []).map((l, li) => lunCardHtml(l, li)).join('');
  const aclList = (t.acl || []).join('\n');
  return '<section class="panel target-card" data-idx="' + idx + '">' +
    '<div class="card-heading target-heading"><div><h2>Target #' + (idx + 1) + '</h2><p>一个 Target 可挂载多个 LUN，供客户端独立发现与连接。</p></div>' +
      '<button type="button" class="target-remove btn-quiet-danger">删除此 Target</button></div>' +
    '<div class="panel-body">' +
      '<div class="iscsi-form-grid">' +
        '<label class="field"><span>名称</span><input type="text" class="t-name" style="box-sizing:border-box!important;min-height:44px!important;padding:10px 12px!important;border:1px solid #e4eaf2!important;border-radius:8px!important;background:var(--bg,#f5f7fb)!important;color:var(--text,#20242a)!important;font-family:var(--font-ui,inherit)!important;font-size:16px!important;font-weight:400!important;line-height:24px!important;box-shadow:none!important;outline:0!important;appearance:none!important;-webkit-appearance:none!important" value="' + esc(t.name || '') + '" maxlength="32" placeholder="如 storage"></label>' +
        '<label class="field"><span>TID（1-64，唯一）</span><input type="number" class="t-tid" style="box-sizing:border-box!important;min-height:44px!important;padding:10px 12px!important;border:1px solid #e4eaf2!important;border-radius:8px!important;background:var(--bg,#f5f7fb)!important;color:var(--text,#20242a)!important;font-family:var(--font-ui,inherit)!important;font-size:16px!important;font-weight:400!important;line-height:24px!important;box-shadow:none!important;outline:0!important;appearance:none!important;-webkit-appearance:none!important" min="1" max="64" step="1" value="' + esc(t.tid || (idx + 1)) + '"></label>' +
        '<label class="field wide"><span>IQN</span><input type="text" class="t-iqn" style="box-sizing:border-box!important;min-height:44px!important;padding:10px 12px!important;border:1px solid #e4eaf2!important;border-radius:8px!important;background:var(--bg,#f5f7fb)!important;color:var(--text,#20242a)!important;font-family:var(--font-ui,inherit)!important;font-size:16px!important;font-weight:400!important;line-height:24px!important;box-shadow:none!important;outline:0!important;appearance:none!important;-webkit-appearance:none!important" value="' + esc(t.iqn || '') + '" placeholder="iqn.YYYY-MM.local.<主机名>:<账号>:<名称>-<随机后缀>"></label>' +
      '</div>' +
      '<div class="iscsi-section">' +
        '<label class="setting-row"><span>启用此 Target<small>停用会从系统移除 Target，但保留 LUN 文件。</small></span><input type="checkbox" class="t-enabled" ' + (t.enabled !== false ? 'checked' : '') + '></label>' +
        '<label class="setting-row"><span>启用 CHAP 认证<small>客户端连接需提供用户名与 12-16 位字母数字密码。</small></span><input type="checkbox" class="t-chap" ' + (chap ? 'checked' : '') + '></label>' +
        '<div class="chap-fields" ' + (chap ? '' : 'hidden') + '><div class="iscsi-form-grid">' +
          '<label class="field"><span>CHAP 用户名</span><input type="text" class="t-chapuser" style="box-sizing:border-box!important;min-height:44px!important;padding:10px 12px!important;border:1px solid #e4eaf2!important;border-radius:8px!important;background:var(--bg,#f5f7fb)!important;color:var(--text,#20242a)!important;font-family:var(--font-ui,inherit)!important;font-size:16px!important;font-weight:400!important;line-height:24px!important;box-shadow:none!important;outline:0!important;appearance:none!important;-webkit-appearance:none!important" value="' + esc(t.chapUser || '') + '" maxlength="32"></label>' +
          '<label class="field"><span>CHAP 密码（12-16 位字母数字）</span><input type="text" class="t-chapsecret" style="box-sizing:border-box!important;min-height:44px!important;padding:10px 12px!important;border:1px solid #e4eaf2!important;border-radius:8px!important;background:var(--bg,#f5f7fb)!important;color:var(--text,#20242a)!important;font-family:var(--font-ui,inherit)!important;font-size:16px!important;font-weight:400!important;line-height:24px!important;box-shadow:none!important;outline:0!important;appearance:none!important;-webkit-appearance:none!important" value="' + esc(t.chapSecret || '') + '" maxlength="16" autocomplete="off"></label>' +
        '</div></div>' +
      '</div>' +
      '<div class="iscsi-section">' +
        '<div class="section-heading"><h3>访问控制</h3><p>决定哪些客户端可以连接此 Target。</p></div>' +
        '<label class="field"><span>允许范围</span><select class="t-aclmode"><option value="all" ' + (!acl ? 'selected' : '') + '>允许所有主机</option><option value="custom" ' + (acl ? 'selected' : '') + '>仅允许的 Initiator</option></select></label>' +
        '<div class="acl-fields" ' + (acl ? '' : 'hidden') + '><label class="field"><span>允许的 Initiator IQN（每行一个）</span><textarea class="t-acl" rows="3" placeholder="iqn.1991-05.com.microsoft:pc1">' + esc(aclList) + '</textarea></label></div>' +
      '</div>' +
      '<div class="iscsi-section luns-section">' +
        '<div class="section-heading"><h3>LUN 列表</h3><p>每个 LUN 是一块独立磁盘镜像，存放在你选定的数据目录。</p></div>' +
        '<div class="wd-luns">' + (luns || '<p class="note lun-empty">尚无 LUN</p>') + '</div>' +
        '<button type="button" class="lun-add">+ 添加 LUN</button>' +
      '</div>' +
    '</div>' +
  '</section>';
}

function renderTargets() {
  const editor = byId('targetEditor');
  const list = (configData && configData.targets) || [];
  if (!list.length) {
    editor.innerHTML = '<p class="note">还没有 Target。点击「添加 Target」开始。</p>';
    return;
  }
  editor.innerHTML = list.map((t, i) => targetCard(t, i)).join('');
  editor.querySelectorAll('.target-card').forEach(card => {
    const chap = card.querySelector('.t-chap');
    chap.addEventListener('change', () => {
      card.querySelector('.chap-fields').hidden = !chap.checked;
      targetsDirty = true;
    });
    const aclMode = card.querySelector('.t-aclmode');
    aclMode.addEventListener('change', () => {
      card.querySelector('.acl-fields').hidden = aclMode.value !== 'custom';
      targetsDirty = true;
    });
    card.querySelectorAll('input, select, textarea').forEach(el => {
      el.addEventListener('input', () => { targetsDirty = true; });
      el.addEventListener('change', () => { targetsDirty = true; });
    });
    card.querySelector('.t-name').addEventListener('change', syncIqn);
    card.querySelector('.target-remove').addEventListener('click', () => {
      card.remove(); targetsDirty = true;
    });
    card.querySelector('.lun-add').addEventListener('click', () => {
      const box = card.querySelector('.wd-luns');
      const empty = box.querySelector('.lun-empty'); if (empty) empty.remove();
      const n = box.querySelectorAll('.wd-lun').length;
      const div = doc.createElement('div');
      div.innerHTML = lunCardHtml({ name: '', sizeGB: 10, dir: 'data/ISCSI' }, n);
      const added = div.firstElementChild;
      box.appendChild(added);
      bindLunRemove(added);
      const pick = added.querySelector('.dir-pick');
      if (pick) pick.addEventListener('click', () => openDirPicker(div.querySelector('.lun-dir')));
      targetsDirty = true;
    });
    card.querySelectorAll('.lun-remove').forEach(bindLunRemove);
    card.querySelectorAll('.dir-pick').forEach(button => {
      button.addEventListener('click', () => openDirPicker(button.parentNode.querySelector('.lun-dir')));
    });
  });
  function bindLunRemove(btn) {
    const el = btn.classList && btn.classList.contains('lun-remove') ? btn : btn.querySelector('.lun-remove');
    if (el) el.addEventListener('click', () => { el.closest('.wd-lun').remove(); targetsDirty = true; });
  }
  function syncIqn() {
    const name = card.querySelector('.t-name').value.trim();
    const iqnField = card.querySelector('.t-iqn');
    const suggest = configData.suggestIqn || 'iqn.local.nas:target';
    if (name && (!iqnField.value || iqnField.dataset.auto !== '0')) {
      const safeName = name.replace(/[^A-Za-z0-9_-]/g, '') || 'target';
      iqnField.value = suggest + ':' + safeName + '-' + randomSuffix();
      iqnField.dataset.auto = '1';
    }
  }
}

function collectTargets() {
  const cards = doc.querySelectorAll('#targetEditor .target-card');
  const result = [];
  cards.forEach(card => {
    const luns = [];
    card.querySelectorAll('.wd-lun').forEach((lun, i) => {
      luns.push({
        lun: i + 1,
        name: lun.querySelector('.lun-name').value.trim(),
        sizeGB: parseInt(lun.querySelector('.lun-size').value, 10),
        pool: lun.querySelector('.lun-pool').value.trim() || 'pool0',
        dir: lun.querySelector('.lun-dir').value.trim() || 'data/ISCSI',
      });
    });
    const chap = card.querySelector('.t-chap').checked;
    result.push({
      tid: parseInt(card.querySelector('.t-tid').value, 10),
      name: card.querySelector('.t-name').value.trim(),
      iqn: card.querySelector('.t-iqn').value.trim(),
      enabled: card.querySelector('.t-enabled').checked,
      chapEnabled: chap,
      chapUser: chap ? card.querySelector('.t-chapuser').value.trim() : '',
      chapSecret: chap ? card.querySelector('.t-chapsecret').value.trim() : '',
      aclMode: card.querySelector('.t-aclmode').value,
      acl: card.querySelector('.t-acl').value.split('\n').map(s => s.trim()).filter(Boolean),
      luns: luns,
    });
  });
  return result;
}

async function loadAll() {
  setBusy(true);
  try {
    const st = await api('status');
    statusData = st;
    const cfg = await api('get_config');
    configData = cfg.config || {};
    configData.suggestIqn = cfg.suggestIqn;
    configData.defaultPool = cfg.defaultPool;
    targetsDirty = false;
    renderStatus();
    renderTargets();
    renderSessions();
    clearError();
  } catch (e) {
    showError('加载失败：' + e.message);
  } finally { setBusy(false); }
}

async function saveTargets() {
  const te = byId('targetError');
  try {
    clearError();
    setBusy(true);
    const targets = collectTargets();
    const payload = {
      global: {
        enabled: byId('cfgEnabled').checked,
        ioThreads: parseInt(byId('cfgThreads').value, 10) || 4,
      },
      targets: targets,
    };
    const r = await api('save_config', payload);
    const box = byId('targetSaveResult');
    box.textContent = r.message || '已保存'; box.hidden = false;
    notify('已保存，等待生效');
    await loadAll();
  } catch (e) {
    showError(e.message, 'targetError');
  } finally { setBusy(false); }
}

async function saveSettings() {
  try {
    clearError();
    setBusy(true);
    const payload = {
      global: {
        enabled: byId('cfgEnabled').checked,
        ioThreads: parseInt(byId('cfgThreads').value, 10) || 4,
      },
      targets: (configData && configData.targets) || [],
    };
    const r = await api('save_config', payload);
    notify(r.message || '已保存');
    await loadAll();
  } catch (e) {
    showError(e.message);
  } finally { setBusy(false); }
}

async function resetConfig() {
  if (!window.confirm('确定恢复默认？将停用全部 Target（LUN 文件保留）。')) return;
  try {
    setBusy(true);
    const r = await api('reset_config');
    notify(r.message || '已恢复默认');
    await loadAll();
  } catch (e) { showError(e.message); }
  finally { setBusy(false); }
}

async function loadAudit() {
  try {
    const r = await api('audit');
    const items = r.entries || [];
    byId('auditRows').innerHTML = items.length
      ? items.map(e => '<div class="event"><time>' + esc(e.at) + '</time><span>' + esc(e.action) +
        '</span><span>' + esc(e.summary) + '</span><span class="event-result">' + esc(e.result) + '</span></div>').join('')
      : '<p class="note">暂无操作记录</p>';
  } catch (e) { showError(e.message); }
}

async function showCapabilities() {
  try {
    const r = await api('capabilities');
    const l = r.limits || {};
    const rows = [
      ['服务端口', l.port + (l.portFixed ? '（固定）' : '')],
      ['IO 线程范围', (l.ioThreadsRange || []).join(' - ')],
      ['TID 范围', (l.tidRange || []).join(' - ')],
      ['单 LUN 容量', (l.sizeRangeGB || []).join(' - ') + ' GB'],
      ['应用周期', (l.applyIntervalSeconds || 15) + ' 秒'],
      ['内核 LIO 支持', l.kernelLio ? '是' : '否（使用用户态 tgtd）'],
    ];
    byId('capResult').innerHTML = '<ul class="wd-checks">' +
      rows.map(x => '<li><span>' + esc(x[0]) + '</span><strong>' + esc(x[1]) + '</strong></li>').join('') +
      '</ul><p class="note">' + esc(r.note || '') + '</p>';
  } catch (e) { showError(e.message); }
}

function openDialog(dialog) {
  if (client && typeof client.openDialog === 'function') client.openDialog(dialog);
  else if (typeof dialog.showModal === 'function') dialog.showModal();
  else dialog.hidden = false;
}
function closeDialog(dialog) {
  if (typeof dialog.close === 'function' && dialog.open) dialog.close();
  else dialog.hidden = true;
}
async function loadDirPicker() {
  const dialog = byId('dirPicker');
  try {
    const result = await api('browse_dir', {path: dirPath});
    dirPath = result.path || '';
    byId('dirCurrent').textContent = dirPath ? '/nas/' + (configData.defaultPool || 'pool0') + '/' +
      (statusData && statusData.account || '') + '/' + dirPath : '数据目录（根）';
    byId('dirUp').disabled = !dirPath;
    // The account root is only for navigation; LUN images must live in a
    // named sub-directory (backend validation requires a non-empty path).
    byId('dirSelect').disabled = !dirPath;
    const entries = result.entries || [];
    byId('dirEntries').innerHTML = entries.length
      ? '<ul class="wd-dir-list">' + entries.map(e =>
          '<li><button type="button" class="wd-dir-entry" data-path="' + esc(e.path) + '">' +
          '<span class="wd-dir-icon" aria-hidden="true">▣</span>' + esc(e.name) + '</button></li>').join('') + '</ul>'
      : '<p class="note">该目录暂时没有可选的子文件夹，可直接选中当前目录或新建一个。</p>';
  } catch (e) { showError(e.message); }
}
function openDirPicker(input) {
  dirTarget = input;
  dirPath = input.value || '';
  openDialog(byId('dirPicker'));
  loadDirPicker();
}
function bindDirPicker() {
  const dialog = byId('dirPicker');
  byId('dirCancel').addEventListener('click', () => closeDialog(dialog));
  dialog.querySelector('[data-dir-close]').addEventListener('click', () => closeDialog(dialog));
  byId('dirUp').addEventListener('click', () => {
    dirPath = dirPath.includes('/') ? dirPath.slice(0, dirPath.lastIndexOf('/')) : '';
    loadDirPicker();
  });
  byId('dirEntries').addEventListener('click', event => {
    const item = event.target && event.target.closest && event.target.closest('.wd-dir-entry');
    if (item) { dirPath = item.dataset.path || ''; loadDirPicker(); }
  });
  byId('dirSelect').addEventListener('click', () => {
    if (!dirTarget) return;
    dirTarget.value = dirPath;
    targetsDirty = true;
    closeDialog(dialog);
    notify('已选择目录：' + (dirPath || '数据目录（根）'));
  });
  byId('dirMkdir').addEventListener('click', async () => {
    const field = byId('dirNewName');
    const name = field.value.trim();
    if (!name) { notify('请先填写文件夹名称', true); return; }
    try {
      const result = await api('mkdir_dir', {path: dirPath, name: name});
      field.value = '';
      notify(result.message || '文件夹已创建');
      await loadDirPicker();
    } catch (e) { showError(e.message); }
  });
}

function switchPage(page) {
  doc.querySelectorAll('.tab').forEach(t => t.classList.toggle('active', t.dataset.page === page));
  doc.querySelectorAll('.page').forEach(p => p.classList.toggle('active', p.id === 'page-' + page));
  if (page === 'sessions') renderSessions();
  if (page === 'audit') loadAudit();
}

function bind() {
  byId('refresh').addEventListener('click', loadAll);
  doc.querySelectorAll('.tab').forEach(t => t.addEventListener('click', () => switchPage(t.dataset.page)));
  byId('addTarget').addEventListener('click', () => {
    const list = (configData.targets || [])
    const used = list.map(t => t.tid);
    let tid = 1; while (used.indexOf(tid) >= 0) tid++;
    const cfg = configData || {};
    const t = { tid: tid, name: 'target' + tid,
      iqn: (cfg.suggestIqn || 'iqn.local.nas:target') + ':target' + tid + '-' + randomSuffix(),
      enabled: true, chapEnabled: false, chapUser: '', chapSecret: '',
      aclMode: 'all', acl: [], luns: [{ lun: 1, name: 'disk' + tid, sizeGB: 10, pool: cfg.defaultPool || 'pool0', dir: 'data/ISCSI' }] };
    configData.targets = list.concat([t]);
    renderTargets();
    targetsDirty = true;
    notify('已添加 Target，请检查 IQN 与 LUN 后保存');
  });
  byId('reloadTargets').addEventListener('click', loadAll);
  byId('saveTargets').addEventListener('click', saveTargets);
  byId('saveSettings').addEventListener('click', saveSettings);
  byId('resetConfig').addEventListener('click', resetConfig);
  byId('loadAudit').addEventListener('click', loadAudit);
  byId('showCapabilities').addEventListener('click', showCapabilities);
  byId('refreshSessions').addEventListener('click', async () => {
    try { statusData = await api('status'); renderSessions(); }
    catch (e) { showError(e.message); }
  });
  byId('sessionRows').addEventListener('click', event => {
    const button = event.target && event.target.closest && event.target.closest('.session-kick');
    if (button) disconnectSession(parseInt(button.dataset.tid, 10), parseInt(button.dataset.sid, 10));
  });
  const perm = byId('aboutPermission');
  if (perm) perm.textContent = '插件页面以你的 u 账号运行，不申请 sudo、不使用权限组件；系统变更由 root 应用代理在严格校验后执行。CHAP 密码只保存在你自己的数据目录。';
  const ver = byId('pluginVersion');
  if (ver) ver.textContent = '插件版本 ' + VERSION + ' · iSCSI Target 控制台';
}

bind();
bindDirPicker();
loadAll();
})();
