// ==============================================================================
// VPS CLUSTER MANAGER - CLIENT-SIDE APPLICATION SCRIPT
// ==============================================================================

let draggedCard = null;

const state = {
  config: { global: {}, servers: [] },
  filter: 'all',
  search: '',
  selectedIds: new Set(),
  activeTaskId: null,
  pollTimer: null,
  activeServerId: null,
  cmdTargetIds: [],
  lastExecutedCmd: '',
  lastCmdResults: [],
  activeCmdTab: 'all'
};

function getVisibleServers() {
  const servers = state.config.servers || [];
  return servers.filter(s => {
    // Status filter
    if (state.filter === 'online' && s.status !== 'online') return false;
    if (state.filter === 'idle' && s.status !== 'idle') return false;
    if (state.filter === 'error' && (s.status !== 'error' && s.status !== 'warning')) return false;

    // Search query
    if (state.search) {
      const q = state.search.toLowerCase();
      const matchName = (s.name || '').toLowerCase().includes(q);
      const matchHost = (s.host || '').toLowerCase().includes(q);
      const matchTag = (s.tag_main || '').toLowerCase().includes(q);
      const matchDomain = (s.domain || '').toLowerCase().includes(q);
      return matchName || matchHost || matchTag || matchDomain;
    }
    return true;
  });
}

// ------------------------------------------------------------------------------
// Utility: Toast Notifications
// ------------------------------------------------------------------------------
function showToast(message, type = 'info') {
  const container = document.getElementById('toast-container');
  if (!container) return;

  const toast = document.createElement('div');
  toast.className = `toast toast-${type}`;
  const span = document.createElement('span');
  span.textContent = String(message ?? '');
  toast.appendChild(span);
  container.appendChild(toast);

  // Trigger animation
  requestAnimationFrame(() => toast.classList.add('show'));

  setTimeout(() => {
    toast.classList.remove('show');
    setTimeout(() => toast.remove(), 300);
  }, 3500);
}

// ------------------------------------------------------------------------------
// Modal Controls
// ------------------------------------------------------------------------------
function openModal(modalId) {
  const modal = document.getElementById(modalId);
  if (modal) {
    modal.style.setProperty('display', 'flex', 'important');
    modal.style.setProperty('opacity', '1', 'important');
    modal.style.setProperty('pointer-events', 'auto', 'important');
    modal.style.setProperty('visibility', 'visible', 'important');
    modal.style.setProperty('z-index', '999999', 'important');
    modal.classList.add('open');

    const dialog = modal.querySelector('.modal-dialog');
    if (dialog) {
      dialog.style.setProperty('pointer-events', 'auto', 'important');
      dialog.style.setProperty('z-index', '1000000', 'important');
      dialog.style.setProperty('transform', 'scale(1)', 'important');
    }

    if (!modal._hasBackdropListener) {
      modal._hasBackdropListener = true;
      modal.addEventListener('click', (e) => {
        if (e.target === modal) {
          closeModal(modalId);
        }
      });
    }
  } else {
    console.warn(`[openModal] Modal with ID '${modalId}' not found in DOM`);
  }
}
window.openModal = openModal;

function closeModal(modalId) {
  const modal = document.getElementById(modalId);
  if (modal) {
    modal.classList.remove('open');
    modal.style.setProperty('opacity', '0', 'important');
    modal.style.setProperty('pointer-events', 'none', 'important');
    modal.style.setProperty('visibility', 'hidden', 'important');
    setTimeout(() => {
      if (!modal.classList.contains('open')) {
        modal.style.setProperty('display', 'none', 'important');
      }
      if (modalId === 'modal-terminal') {
        stopTerminalPolling();
      }
    }, 180);
  }
}
window.closeModal = closeModal;

// Global Escape key listener to close topmost open modal
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') {
    const openModals = document.querySelectorAll('.modal-backdrop.open');
    if (openModals.length > 0) {
      const topModal = openModals[openModals.length - 1];
      closeModal(topModal.id);
    }
  }
});

// ------------------------------------------------------------------------------
// Data Fetch & Synchronization
// ------------------------------------------------------------------------------
async function loadConfig() {
  try {
    const res = await fetch('/api/config');
    const data = await res.json();
    state.config = data;

    // Cache servers in client-side localStorage as double insurance
    const servers = state.config.servers || [];
    if (servers.length > 0) {
      try {
        localStorage.setItem('vps_cm_servers_backup', JSON.stringify(servers));
        if (state.config.global) {
          localStorage.setItem('vps_cm_global_backup', JSON.stringify(state.config.global));
        }
      } catch (e) {}
      const banner = document.getElementById('client-backup-restore-banner');
      if (banner) banner.style.display = 'none';
    } else {
      checkClientBackupBanner();
    }

    updateStats();
    renderServers();
  } catch (err) {
    showToast(`加载集群配置失败: ${err.message}`, 'error');
  }
}

function clearClientBackupsOnLogout() {
  try {
    localStorage.removeItem('vps_cm_servers_backup');
    localStorage.removeItem('vps_cm_global_backup');
  } catch (e) {}
}
window.clearClientBackupsOnLogout = clearClientBackupsOnLogout;

function checkClientBackupBanner() {
  const banner = document.getElementById('client-backup-restore-banner');
  if (!banner) return;

  const raw = localStorage.getItem('vps_cm_servers_backup');
  if (!raw) {
    banner.style.display = 'none';
    return;
  }

  try {
    const cached = JSON.parse(raw);
    if (Array.isArray(cached) && cached.length > 0) {
      banner.style.display = 'flex';
      const titleEl = document.getElementById('client-backup-banner-title');
      const btnEl = document.getElementById('client-backup-btn');
      if (titleEl) {
        titleEl.textContent = `检测到浏览器本地存有历史 VPS 备份数据（共 ${cached.length} 台主机）`;
      }
      if (btnEl) {
        btnEl.textContent = `⚡ 立即一键还原 (${cached.length}台)`;
      }
    } else {
      banner.style.display = 'none';
    }
  } catch (e) {
    banner.style.display = 'none';
  }
}

async function restoreFromClientBackup() {
  const raw = localStorage.getItem('vps_cm_servers_backup');
  if (!raw) {
    showToast('本地浏览器中没有找到 VPS 缓存备份', 'warning');
    return;
  }

  try {
    const servers = JSON.parse(raw);
    if (!Array.isArray(servers) || servers.length === 0) {
      showToast('本地缓存备份为空', 'warning');
      return;
    }

    showToast(`正在还原本地备份的 ${servers.length} 台 VPS 至服务器...`, 'info');
    const res = await fetch('/api/server/sync_client_backup', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ servers: servers })
    });
    const data = await res.json();
    if (data.success) {
      showToast(data.message || `已成功恢复 ${servers.length} 台 VPS！`, 'success');
      const banner = document.getElementById('client-backup-restore-banner');
      if (banner) banner.style.display = 'none';
      await loadConfig();
    } else {
      showToast(`恢复失败: ${data.message}`, 'error');
    }
  } catch (err) {
    showToast(`恢复出错: ${err.message}`, 'error');
  }
}
window.restoreFromClientBackup = restoreFromClientBackup;

// ------------------------------------------------------------------------------
// 资产概览：总价值 / 即将到期 / 月均支出 / 单机成本（汇率折算人民币）
// ------------------------------------------------------------------------------
// 实时汇率 (USD/EUR -> CNY), 后端 /api/fx 6小时缓存, 失败回退默认值
const FX_TO_CNY = { '¥': 1, '￥': 1, 'CNY': 1, 'rmb': 1, 'RMB': 1,
                   '$': 7.2, 'USD': 7.2, 'usd': 7.2,
                   '€': 7.8, 'EUR': 7.8, 'eur': 7.8 };
let _fxMeta = { source: 'fallback', time: null };
async function loadFxRates() {
  try {
    const r = await fetch('/api/fx', { cache: 'no-store' });
    const d = await r.json();
    if (d && d.success && d.rates) {
      const usd = Number(d.rates.USD) || 7.2;
      const eur = Number(d.rates.EUR) || 7.8;
      FX_TO_CNY['$'] = FX_TO_CNY['USD'] = FX_TO_CNY['usd'] = usd;
      FX_TO_CNY['€'] = FX_TO_CNY['EUR'] = FX_TO_CNY['eur'] = eur;
      _fxMeta = { source: d.source || 'api', time: new Date().toLocaleString('zh-CN') };
      if (typeof updateAssetOverview === 'function') updateAssetOverview();
      if (typeof renderServers === 'function') renderServers();
      if (typeof renderExpirePanel === 'function') renderExpirePanel();
    }
  } catch (e) { /* 静默回退默认值 */ }
}
function cnyText(price, cur) {
  const n = Number(price);
  if (isNaN(n) || n === 0) return '';
  const c = String(cur || '¥').trim();
  if (FX_TO_CNY[c] === 1) return '';
  const v = n * (FX_TO_CNY[c] || 1);
  return ' ≈ ¥' + (v >= 100 ? v.toFixed(0) : v.toFixed(1));
}
// 编辑弹窗价格预览: 输入价格/切换币种时实时显示人民币
function updatePricePreview() {
  const el = document.getElementById('arch-price-preview');
  if (!el) return;
  const p = document.getElementById('arch-price').value;
  const c = document.getElementById('arch-currency').value;
  const t = cnyText(p, c);
  el.textContent = t ? ('折算人民币 ' + t.replace(' ≈ ', ' ') + '  (汇率: ' + (_fxMeta.source || '默认') + ')') : '';
}

let _expireData = [];

function _archOf(s) {
  const ku = s.komari_uuid ? (komariStatus[s.komari_uuid] || null) : null;
  return {
    price: (ku && ku.price != null ? ku.price : s.price),
    currency: (ku && ku.currency ? ku.currency : s.currency) || '¥',
    cycle: (ku && ku.billing_cycle != null ? ku.billing_cycle : s.billing_cycle),
    expired: (ku && ku.expired_at ? ku.expired_at : s.expired_at),
    name: s.name || s.host,
  };
}

function _toCny(price, cur) {
  const n = Number(price) || 0;
  const rate = FX_TO_CNY[String(cur).trim()] || 1;
  return n * rate;
}

function _daysLeft(expired) {
  if (!expired) return null;
  const t = Date.parse(String(expired).slice(0, 10));
  if (isNaN(t)) return null;
  return Math.ceil((t - Date.now()) / 86400000);
}

function updateAssetOverview() {
  const servers = state.config.servers || [];
  let totalCny = 0, monthlyCny = 0, priced = 0;
  _expireData = [];
  servers.forEach(s => {
    const a = _archOf(s);
    const p = Number(a.price);
    if (!isNaN(p) && p > 0) {
      const cny = _toCny(p, a.currency);
      totalCny += cny;
      const cyc = Number(a.cycle) || 365;
      monthlyCny += cny / (cyc / 30);
      priced++;
    }
    const d = _daysLeft(a.expired);
    if (d != null) _expireData.push({ name: a.name, days: d, expired: a.expired, price: a.price, currency: a.currency, cycle: a.cycle });
  });
  _expireData.sort((a, b) => a.days - b.days);
  const within30 = _expireData.filter(x => x.days >= 0 && x.days <= 30);
  const within7 = _expireData.filter(x => x.days >= 0 && x.days <= 7);
  const set = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = v; };
  set('asset-total', '¥' + totalCny.toFixed(0));
  set('asset-total-sub', priced + ' 台有价格 · 已折算人民币');
  set('asset-expiring', within30.length + ' 台');
  set('asset-expiring-sub', within30.length ? '点击查看明细' : '未来30天无到期');
  set('asset-monthly', '¥' + monthlyCny.toFixed(0) + '/月');
  set('asset-avg', priced ? '¥' + (totalCny / priced).toFixed(0) : '--');
  set('asset-avg-sub', priced ? '按 ' + priced + ' 台计' : '--');
  set('asset-urgent', within7.length + ' 台');
  const expItem = document.getElementById('asset-expire-item');
  if (expItem) expItem.classList.toggle('has-urgent', within7.length > 0);
  renderExpireList();
}

function renderExpireList() {
  const box = document.getElementById('expire-list');
  if (!box) return;
  const items = _expireData.filter(x => x.days <= 90);
  if (!items.length) { box.innerHTML = '<div class="expire-empty">未来90天内暂无到期 VPS</div>'; return; }
  box.innerHTML = items.map(x => {
    const cls = x.days < 0 ? 'expired' : x.days <= 7 ? 'urgent' : x.days <= 30 ? 'warn' : 'ok';
    const dayTxt = x.days < 0 ? '已过期' + (-x.days) + '天' : x.days === 0 ? '今天到期' : '剩 ' + x.days + ' 天';
    return '<div class="expire-row ' + cls + '">' +
      '<span class="expire-name">' + String(x.name).replace(/</g,'&lt;') + '</span>' +
      '<span class="expire-date">' + String(x.expired||'').slice(0,10) + '</span>' +
      '<span class="expire-price">' + (x.price||'-') + (x.currency||'') + (x.cycle?('/'+x.cycle+'天'):'') + cnyText(x.price, x.currency) + '</span>' +
      '<span class="expire-days">' + dayTxt + '</span>' +
    '</div>';
  }).join('');
}

function toggleExpirePanel() {
  const p = document.getElementById('expire-detail');
  if (!p) return;
  const showing = p.style.display !== 'none';
  p.style.display = showing ? 'none' : 'block';
  if (!showing) renderExpireList();
}

function updateStats() {
  const servers = state.config.servers || [];
  const total = servers.length;
  const online = servers.filter(s => s.status === 'online').length;
  const idle = servers.filter(s => s.status === 'idle').length;
  const error = servers.filter(s => s.status === 'error' || s.status === 'warning').length;

  document.getElementById('stat-total').textContent = total;
  document.getElementById('stat-online').textContent = online;
  document.getElementById('stat-idle').textContent = idle;
  document.getElementById('stat-error').textContent = error;

  document.getElementById('count-all').textContent = total;
  document.getElementById('count-online').textContent = online;
  document.getElementById('count-idle').textContent = idle;
  document.getElementById('count-error').textContent = error;
  if (typeof updateAssetOverview === 'function') updateAssetOverview();
  if (typeof updateValueRanking === 'function') updateValueRanking();
}


// ------------------------------------------------------------------------------
// 性价比排行：VPSHub 0-100 评分（基准机归一化 + 边际递减 + 月均价映射）
// 基准: 1核/1GB/20GB/500Mbps/1000GB, 权重 CPU30%/内存25%/硬盘15%/流量15%(带宽缺失不计)
// ------------------------------------------------------------------------------
let _valueData = [];

function _vpsValueScore(n) {
  const cpu = parseFloat(n.cpu_cores || 0);
  const mem = (n.mem_total || 0) / 1073741824;   // bytes -> GB
  const disk = (n.disk_total || 0) / 1073741824;
  const traf = (n.traffic_limit || 0) / 1073741824;
  const price = parseFloat(n.price || 0);
  const cur = String(n.currency || '¥').trim();
  const cyc = parseFloat(n.billing_cycle || 365);
  const monthly = cyc > 0 ? (price * (FX_TO_CNY[cur] || 1)) / (cyc / 30) : 0;
  const dims = [];
  if (cpu > 0) dims.push([0.30, Math.pow(cpu / 1, 0.85)]);
  if (mem > 0) dims.push([0.25, Math.pow(mem / 1, 0.75)]);
  if (disk > 0) dims.push([0.15, Math.pow(disk / 20, 0.65)]);
  if (traf > 0) dims.push([0.15, Math.log2(1 + traf / 1000)]);
  if (!dims.length || monthly <= 0) return null;
  const hw = dims.reduce((a, d) => a + d[0] * d[1], 0) / dims.reduce((a, d) => a + d[0], 0);
  const ref = 30 * hw;
  return { score: 100 * ref / (ref + monthly), monthly: monthly, hw: hw };
}

function updateValueRanking() {
  const servers = state.config.servers || [];
  _valueData = [];
  servers.forEach(s => {
    // 优先 Komari 探针硬件数据
    const ku = s.komari_uuid ? (komariStatus[s.komari_uuid] || null) : null;
    const hw = {
      name: s.name || s.host,
      cpu_cores: ku && ku.cpu_cores != null ? ku.cpu_cores : s.cpu_cores,
      mem_total: ku && ku.mem_total != null ? ku.mem_total : s.mem_total,
      disk_total: ku && ku.disk_total != null ? ku.disk_total : s.disk_total,
      traffic_limit: ku && ku.traffic_limit != null ? ku.traffic_limit : s.traffic_limit,
      price: (ku && ku.price != null ? ku.price : s.price),
      currency: (ku && ku.currency ? ku.currency : s.currency) || '¥',
      billing_cycle: (ku && ku.billing_cycle != null ? ku.billing_cycle : s.billing_cycle),
    };
    const r = _vpsValueScore(hw);
    if (r) _valueData.push({ name: hw.name, score: r.score, monthly: r.monthly,
      cpu: hw.cpu_cores, mem: (hw.mem_total || 0) / 1073741824, disk: (hw.disk_total || 0) / 1073741824 });
  });
  _valueData.sort((a, b) => b.score - a.score);
  const topEl = document.getElementById('asset-value-top');
  if (topEl) topEl.textContent = _valueData.length ? ('最高 ' + _valueData[0].score.toFixed(0)) : '--';
  renderValueList();
}

function _valueGrade(sc) {
  if (sc >= 80) return { cls: 'excellent', txt: '极高' };
  if (sc >= 60) return { cls: 'high', txt: '高' };
  if (sc >= 40) return { cls: 'mid', txt: '主流' };
  return { cls: 'low', txt: '偏高' };
}

function renderValueList() {
  const box = document.getElementById('value-list');
  if (!box) return;
  if (!_valueData.length) { box.innerHTML = '<div class="value-empty">暂无可评分的 VPS（需有价格与硬件数据）</div>'; return; }
  box.innerHTML = _valueData.map((v, i) => {
    const g = _valueGrade(v.score);
    const medal = i === 0 ? '🥇' : i === 1 ? '🥈' : i === 2 ? '🥉' : (i + 1);
    return '<div class="value-row">' +
      '<span class="value-rank">' + medal + '</span>' +
      '<span class="value-name" title="' + String(v.name).replace(/"/g,'&quot;') + '">' + String(v.name).replace(/</g,'&lt;') + '</span>' +
      '<span class="value-bar"><span class="value-fill vg-' + g.cls + '" style="width:' + v.score.toFixed(1) + '%"></span></span>' +
      '<span class="value-score vg-' + g.cls + '">' + v.score.toFixed(1) + '</span>' +
      '<span class="value-grade vg-' + g.cls + '">' + g.txt + '</span>' +
      '<span class="value-spec">' + (v.cpu||'?') + '核/' + (v.mem?v.mem.toFixed(1):'?') + 'G/' + (v.disk?v.disk.toFixed(0):'?') + 'G</span>' +
      '<span class="value-price">¥' + v.monthly.toFixed(1) + '/月</span>' +
    '</div>';
  }).join('');
}

function toggleValuePanel() {
  const p = document.getElementById('value-detail');
  if (!p) return;
  const showing = p.style.display !== 'none';
  p.style.display = showing ? 'none' : 'block';
  if (!showing) renderValueList();
}

// ------------------------------------------------------------------------------
// Server List Rendering
// ------------------------------------------------------------------------------
// ==============================================================================
// Komari 探针集成
// ==============================================================================
let komariStatus = {}; // uuid -> 实时数据

async function saveKomariConfig() {
  const url = document.getElementById('cfg-komari-url').value.trim();
  const key = document.getElementById('cfg-komari-key').value.trim();
  const st = document.getElementById('cfg-komari-status');
  st.textContent = '保存中...';
  const body = {};
  if (url) body.url = url;
  if (key) body.api_key = key;
  try {
    const r = await fetch('/api/komari/config', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)});
    const d = await r.json();
    if (!d.success) throw new Error(d.message || '保存失败');
    st.textContent = '✅ 已保存，正在检测连通性...';
    st.style.color = '#6ee7b7';
    const t = await fetch('/api/komari/status');
    const td = await t.json();
    if (td.success) {
      st.textContent = `✅ 连接成功，探针上有 ${td.count} 台节点`;
      st.style.color = '#6ee7b7';
      komariStatus = {};
      (td.data || []).forEach(n => { if (n.uuid) komariStatus[n.uuid] = n; });
      renderServers();
      if (typeof updateAssetOverview === 'function') updateAssetOverview();
  if (typeof updateValueRanking === 'function') updateValueRanking();
    } else {
      st.textContent = '⚠️ 已保存但连接失败：' + (td.message || '');
      st.style.color = '#fca5a5';
    }
  } catch (e) {
    st.textContent = '❌ ' + e.message;
    st.style.color = '#fca5a5';
  }
}

async function loadKomariConfig() {
  try {
    const r = await fetch('/api/komari/config');
    const d = await r.json();
    if (d.success && d.data) {
      const u = document.getElementById('cfg-komari-url');
      const k = document.getElementById('cfg-komari-key');
      if (u) u.value = d.data.url || '';
      const st = document.getElementById('cfg-komari-status');
      if (st) st.textContent = d.data.api_key_set ? '✅ API Key 已配置' : '⚠️ 尚未配置 API Key';
    }
  } catch(e) {}
}

async function refreshKomariStatus(silent) {
  try {
    const r = await fetch('/api/komari/status');
    const d = await r.json();
    if (!d.success) { if (!silent) showToast('拉取探针状态失败：' + (d.message||'')); return; }
    komariStatus = {};
    (d.data || []).forEach(n => { if (n.uuid) komariStatus[n.uuid] = n; });
    renderServers();
    if (typeof updateAssetOverview === 'function') updateAssetOverview();
  if (typeof updateValueRanking === 'function') updateValueRanking();
    if (!silent) showToast('✅ 探针状态已刷新');
  } catch(e) { if (!silent) showToast('网络错误：' + e.message); }
}

// 账单周期下拉: 自定义时显示天数输入框
function toggleCycleCustom() {
  const v = document.getElementById('arch-cycle').value;
  document.getElementById('arch-cycle-custom').style.display = (v === 'custom') ? 'block' : 'none';
}

// 打开档案编辑弹窗
function openArchiveModal(id) {
  const s = (state.config.servers || []).find(x => String(x.id) === String(id));
  if (!s) return;
  document.getElementById('archive-server-id').value = id;
  document.getElementById('archive-server-name').textContent = s.name || s.host;
  document.getElementById('arch-name').value = s.komari_name || s.name || '';
  document.getElementById('arch-group').value = s.komari_group || '';
  document.getElementById('arch-price').value = s.price != null ? s.price : '';
  document.getElementById('arch-currency').value = s.currency || '¥';
  updatePricePreview();
  // 账单周期: 30=月 / 365=年 / 其他=自定义
  const cyc = (s.billing_cycle != null && s.billing_cycle !== '') ? String(s.billing_cycle) : '';
  const cycSel = document.getElementById('arch-cycle');
  const cycCustom = document.getElementById('arch-cycle-custom');
  if (cyc === '30' || cyc === '365') {
    cycSel.value = cyc; cycCustom.style.display = 'none';
  } else if (cyc) {
    cycSel.value = 'custom'; cycCustom.value = cyc; cycCustom.style.display = 'block';
  } else {
    cycSel.value = '30'; cycCustom.style.display = 'none';
  }
  document.getElementById('arch-expire').value = s.expired_at ? String(s.expired_at).slice(0,10) : '';
  // 流量上限: >=1TB 自动用 TB 单位显示
  const tlBytes = s.traffic_limit ? Number(s.traffic_limit) : 0;
  const gb = tlBytes / 1073741824;
  if (gb >= 1024) {
    document.getElementById('arch-traffic-unit').value = 'TB';
    document.getElementById('arch-traffic').value = (gb / 1024).toFixed(2).replace(/\.?0+$/, '');
  } else {
    document.getElementById('arch-traffic-unit').value = 'GB';
    document.getElementById('arch-traffic').value = gb ? gb.toFixed(1).replace(/\.0$/, '') : '';
  }
  document.getElementById('arch-tltype').value = s.traffic_limit_type || 'sum';
  openModal('modal-komari-archive');
}

async function saveArchive() {
  const id = document.getElementById('archive-server-id').value;
  if (!id) return;
  const trafficVal = Number(document.getElementById('arch-traffic').value || 0);
  const trafficUnit = document.getElementById('arch-traffic-unit').value;
  const trafficBytes = Math.round(trafficVal * (trafficUnit === 'TB' ? 1099511627776 : 1073741824));
  const cycSel = document.getElementById('arch-cycle').value;
  const billingCycle = cycSel === 'custom' ? document.getElementById('arch-cycle-custom').value.trim() : cycSel;
  const body = {
    komari_name: document.getElementById('arch-name').value.trim(),
    komari_group: document.getElementById('arch-group').value.trim(),
    price: document.getElementById('arch-price').value,
    currency: document.getElementById('arch-currency').value,
    billing_cycle: billingCycle,
    expired_at: document.getElementById('arch-expire').value,
    traffic_limit: trafficBytes,
    traffic_limit_type: document.getElementById('arch-tltype').value
  };
  try {
    const r = await fetch('/api/komari/archive/' + encodeURIComponent(id), {
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)
    });
    const d = await r.json();
    if (!d.success) throw new Error(d.message || '保存失败');
    showToast('✅ ' + d.message);
    closeModal('modal-komari-archive');
    await loadConfig();
  } catch (e) { showToast('❌ ' + e.message); }
}

// 给已关联探针的机器装/重装 Agent
async function deployKomariAgent(id) {
  const s = (state.config.servers || []).find(x => String(x.id) === String(id));
  if (!s) return;
  const isReinstall = !!(s.komari_agent_installed);
  if (!confirm(`确认${isReinstall?'重新部署':'部署'}「${s.name || s.host}」的探针 Agent？\n\n将通过 SSH 自动安装 komari-agent 并上线。`)) return;
  showToast('⏳ 正在下发 Agent 安装任务...');
  try {
    const r = await fetch('/api/komari/deploy_agent/' + encodeURIComponent(id), {method:'POST'});
    const d = await r.json();
    if (!d.success) throw new Error(d.message || '部署失败');
    showToast('✅ ' + d.message);
    pollKomariTask(d.task_id);
  } catch (e) { showToast('❌ ' + e.message); }
}

// 一键加入探针
async function addToKomari(id) {
  const s = (state.config.servers || []).find(x => String(x.id) === String(id));
  if (!s) return;
  if (!confirm(`确认将「${s.name || s.host}」加入 Komari 探针？\n\n将自动：创建节点 → 写入档案(价格/到期/流量) → SSH 安装 Agent → 上线。`)) return;
  const body = {
    name: s.komari_name || s.name || s.host,
    price: s.price || '', currency: s.currency || '', billing_cycle: s.billing_cycle || '',
    traffic_limit: s.traffic_limit || '', traffic_limit_type: s.traffic_limit_type || '',
    expired_at: s.expired_at || '', komari_group: s.komari_group || ''
  };
  showToast('⏳ 正在创建探针节点...');
  try {
    const r = await fetch('/api/komari/add/' + encodeURIComponent(id), {
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)
    });
    const d = await r.json();
    if (!d.success) throw new Error(d.message || '添加失败');
    showToast('✅ 节点已创建，Agent 正在后台安装（任务 ' + d.task_id + '）');
    closeModal('modal-global-config');
    await loadConfig();
    // 轮询任务完成后刷新探针状态
    pollKomariTask(d.task_id);
  } catch (e) { showToast('❌ ' + e.message); }
}

function pollKomariTask(taskId) {
  let n = 0;
  const t = setInterval(async () => {
    n++;
    try {
      const r = await fetch('/api/tasks/' + encodeURIComponent(taskId));
      const d = await r.json();
      const task = d.data || {};
      if (task.status === 'success' || task.status === 'done' || task.success === true) {
        clearInterval(t);
        showToast('✅ Agent 安装完成，刷新探针状态...');
        await refreshKomariStatus(true);
      } else if (task.status === 'failed' || task.success === false) {
        clearInterval(t);
        showToast('❌ Agent 安装失败：' + (task.error || '查看任务日志'));
      }
    } catch(e) {}
    if (n > 60) clearInterval(t);
  }, 3000);
}

// 从探针移除
async function removeFromKomari(id) {
  const s = (state.config.servers || []).find(x => String(x.id) === String(id));
  if (!confirm(`确认将「${s?.name || id}」从 Komari 探针移除？\n\n将删除探针节点并在后台卸载 Agent。`)) return;
  try {
    const r = await fetch('/api/komari/remove/' + encodeURIComponent(id), {method:'POST'});
    const d = await r.json();
    if (!d.success) throw new Error(d.message || '移除失败');
    showToast('✅ ' + d.message);
    await loadConfig();
    setTimeout(() => refreshKomariStatus(true), 4000);
  } catch (e) { showToast('❌ ' + e.message); }
}

// 工具：字节格式化
function fmtBytes(b) {
  if (!b || b <= 0) return '-';
  const u = ['B','KB','MB','GB','TB'];
  let i = 0;
  while (b >= 1024 && i < u.length - 1) { b /= 1024; i++; }
  return b.toFixed(i >= 3 ? 1 : 0) + u[i];
}

function fmtSpeed(b) {
  if (!b || b <= 0) return '0 B/s';
  const u = ['B','KB','MB','GB'];
  let i = 0;
  while (b >= 1024 && i < u.length - 1) { b /= 1024; i++; }
  return b.toFixed(i >= 2 ? 1 : 0) + u[i] + '/s';
}
function fmtUptime(sec) {
  if (!sec || sec <= 0) return '-';
  const d = Math.floor(sec / 86400);
  const h = Math.floor((sec % 86400) / 3600);
  return d > 0 ? `${d}天 ${h}小时` : `${h}小时 ${Math.floor((sec%3600)/60)}分`;
}

// 加载配置时自动拉一次探针状态


function renderServers() {
  const grid = document.getElementById('server-grid');
  const emptyState = document.getElementById('empty-state');
  if (!grid) return;
  grid.innerHTML = '';
  const servers = state.config.servers || [];
  const filtered = getVisibleServers();
  if (servers.length === 0) {
    emptyState.style.display = 'flex'; grid.style.display = 'none';
    updateSelectionUI(); return;
  } else {
    emptyState.style.display = 'none'; grid.style.display = 'grid';
  }
  if (filtered.length === 0) {
    grid.innerHTML = '<div style="grid-column:1/-1;text-align:center;padding:40px;color:var(--text-dim);">🔍 未找到符合条件的 VPS 主机</div>';
    updateSelectionUI(); return;
  }

  filtered.forEach(s => {
    const card = document.createElement('div');
    card.className = 'server-card v4';
    card.setAttribute('draggable', 'true');
    card.dataset.id = s.id;
    const isSelected = state.selectedIds.has(s.id);
    if (isSelected) card.classList.add('selected');

    let statusClass = 'idle', statusText = '待部署';
    if (s.status === 'online') { statusClass = 'online'; statusText = '在线运行'; }
    else if (s.status === 'warning') { statusClass = 'warning'; statusText = '进程异常'; }
    else if (s.status === 'error') { statusClass = 'error'; statusText = '连接异常'; }

    const ku = s.komari_uuid ? (komariStatus[s.komari_uuid] || null) : null;
    const inKomari = !!s.komari_uuid;
    const probeOn = inKomari && ku && ku.online;
    const pct = v => v == null ? null : Math.round(Number(v));
    const cpuPct = ku ? pct(ku.cpu_usage) : null;
    const memPct = (ku && ku.mem_total) ? pct(ku.mem_used / ku.mem_total * 100) : null;
    const diskPct = (ku && ku.disk_total) ? pct(ku.disk_used / ku.disk_total * 100) : null;
    const pc = v => v == null ? 'var(--text-dim)' : (v >= 85 ? '#f87171' : v >= 60 ? '#fbbf24' : '#34d399');

    // 徽章（放到机器名旁）
    const badges = [];
    if (s.sz_status) {
      const z = s.sz_status;
      const mk = (r, label) => {
        if (!r) return '';
        const lv = r.level || 'safe';
        const cls = lv === 'danger' ? 'badge-danger' : lv === 'warn' ? 'badge-warning' : 'badge-success';
        const txt = lv === 'danger' ? '送中' : lv === 'warn' ? '疑似' : '未送中';
        return `<span class="badge ${cls} badge-sm">${label} ${txt}</span>`;
      };
      const h = mk(z.native || {level:z.level}, '🏠'); if (h) badges.push(h);
      if (z.warp) { const w = mk(z.warp, '🌐'); if (w) badges.push(w); }
    }
    if (s.cn_status) {
      const c = s.cn_status;
      const reach = (c.reachable === undefined || c.reachable === null) ? !!c.tcp_ok : !!c.reachable;
      const blocked = !!c.proxy_port_blocked;
      const method = c.method || (c.tcp_ok ? 'tcp' : (c.ping_ms != null ? 'icmp' : 'none'));
      const tried = (c.ports_tried && c.ports_tried.length) ? c.ports_tried.join(',') : '-';
      const modeLabel = c.probe_mode === 'reverse' ? 'VPS反向国内三网探测' : '国内探针正向探测';
      const tip = `国内探活(${modeLabel}) ${c.checked_at||''}｜判定:${method}｜TCP${c.tcp_port ? ':' + c.tcp_port + ' ' : ''}${c.tcp_ms != null ? c.tcp_ms : '-'}ms｜ICMP ${c.ping_ms != null ? c.ping_ms : '-'}ms｜尝试端口:${tried}${c.err ? '｜' + c.err : ''}`;
      let cls = 'badge-danger';
      let txt = '无响应';
      if (blocked) {
        cls = 'badge-warning';
        txt = '代理端口不通';
      } else if (reach) {
        cls = 'badge-success';
        if (method === 'tcp') txt = `TCP ${c.tcp_ms ?? ''}ms`;
        else if (method === 'reverse_tcp') txt = `回程TCP ${c.tcp_ms ?? ''}ms`;
        else if (method === 'icmp') txt = `ICMP ${c.ping_ms ?? ''}ms`;
        else if (method === 'reverse_icmp') txt = `回程ICMP ${c.ping_ms ?? ''}ms`;
        else txt = '在线';
      }
      badges.push(`<span class="badge ${cls} badge-sm" title="${escapeHtml(tip)}">🇨🇳 ${escapeHtml(txt)}</span>`);
    }

    // 探针控制按钮
    let probeCtl;
    if (!inKomari) probeCtl = `<button class="probe-deploy-btn" onclick="event.stopPropagation();addToKomari('${s.id}')">➕ 加入探针</button>`;
    else if (probeOn) probeCtl = `<span class="badge badge-success badge-sm">📊 在线</span><button class="probe-mini-btn" onclick="event.stopPropagation();deployKomariAgent('${s.id}')" title="重装Agent">🔄</button>`;
    else probeCtl = `<button class="probe-deploy-btn" onclick="event.stopPropagation();deployKomariAgent('${s.id}')">⚡ 部署探针</button>`;


    // 三网延迟（成都电信/联通/移动）——从VPS ping国内三网IP
    let ispHtml = '';
    const ispData = s.isp_status;
    if (ispData && typeof ispData === 'object') {
      const ispOrder = ['电信','联通','移动'];
      const ispColor = {'电信':'🔵','联通':'🟢','移动':'🟡'};
      const rows = ispOrder.map(isp => {
        const d = ispData[isp];
        if (!d) return '';
        const ms = d.ms;
        const ok = d.ok && ms != null;
        const limited = (!ok) && d.icmp_limited === true;
        const statusTxt = ok ? '正常' : (limited ? 'ICMP被限' : '超时');
        const statusCls = ok ? 'ok' : (limited ? 'limited' : 'timeout');
        const msTxt = ms != null ? (ms + 'ms') : (limited && d.fallback_ms != null ? '国内通 ' + Math.round(d.fallback_ms) + 'ms' : '超时');
        const lossTxt = (d.loss != null ? d.loss : 100) + '%';
        // 绿红分段进度条: 3次ping逐次结果,绿=通红=丢; 兼容旧数据无probes
        let barHtml;
        if (d.probes && d.probes.length) {
          barHtml = '<span class="isp-bar isp-segs">' + d.probes.map(p =>
            '<span class="isp-seg ' + (p.ok ? 'seg-ok' : 'seg-bad') + '" title="' +
            (p.ok ? '通 ' + (p.ms!=null?p.ms+'ms':'') : '丢包') + '"></span>').join('') + '</span>';
        } else {
          const fillPct = ok ? Math.max(10, Math.min(100, 100 - Number(d.loss||0))) : 100;
          barHtml = '<span class="isp-bar"><span class="isp-fill ' + (ok?'ok':'timeout') +
            '" style="width:' + fillPct + '%"></span></span>';
        }
        const tip = isp + ' ' + (d.ip||'') + ' | 延迟 ' + (ms!=null?ms+'ms':'超时') + ' | 丢包 ' + lossTxt + ' | ' + (d.checked_at||'');
        return '<div class="isp-row" title="' + escapeHtml(tip) + '">' +
          '<span class="isp-name">' + isp + '</span>' +
          '<span class="isp-status ' + statusCls + '">' + statusTxt + '</span>' +
          barHtml +
          '<span class="isp-ms">' + msTxt + '</span>' +
          '<span class="isp-loss">' + lossTxt + '</span>' +
        '</div>';
      }).join('');
      const checked = ispData['电信'] && ispData['电信'].checked_at ? ispData['电信'].checked_at : '';
      ispHtml = '<div class="isp-latency-block">' +
        '<div class="isp-latency-title"><span>🇨🇳 成都三网延迟</span>' +
        '<span class="isp-refresh" onclick="event.stopPropagation();ispPingOne(\'' + s.id + '\')" title="重新探测">🔄 ' + escapeHtml(checked||'探测') + '</span></div>' +
        '<div class="isp-rows">' + rows + '</div>' +
      '</div>';
    } else {
      ispHtml = '<div class="isp-latency-block">' +
        '<div class="isp-latency-title"><span>🇨🇳 成都三网延迟</span>' +
        '<span class="isp-refresh" onclick="event.stopPropagation();ispPingOne(\'' + s.id + '\')" title="点击探测">🔄 点此探测</span></div>' +
        '<div class="isp-rows"><div class="isp-row" style="color:var(--text-dim);">未探测 · 电信/联通/移动</div></div>' +
      '</div>';
    }

    // 档案优先取探针实时数据(ku)，回退到本地档案(s)——探针为真相源
    const av = {
      price: (ku && ku.price != null ? ku.price : s.price),
      currency: (ku && ku.currency ? ku.currency : s.currency) || '¥',
      billing_cycle: (ku && ku.billing_cycle ? ku.billing_cycle : s.billing_cycle),
      expired_at: (ku && ku.expired_at ? ku.expired_at : s.expired_at),
      traffic_limit: (ku && ku.traffic_limit ? ku.traffic_limit : s.traffic_limit)
    };
    const archParts = [];
    let daysLeft = null;
    if (av.price != null && av.price !== '') archParts.push(`${av.currency}${av.price}` + cnyText(av.price, av.currency));
    if (av.billing_cycle) archParts.push(`${av.billing_cycle}天`);
    if (av.expired_at) {
      const expStr = String(av.expired_at);
      daysLeft = Math.ceil((new Date(expStr).getTime() - Date.now()) / 86400000);
      const left = daysLeft > 0 ? `剩${daysLeft}天` : '已过期';
      archParts.push(`到期 ${expStr.slice(0,10)} (@@LEFT@@${left}@@END@@)`);
    }
    if (av.traffic_limit) archParts.push(`流量 ${fmtBytes(Number(av.traffic_limit))}`);
    const archText = archParts.join(' · ');

    // 流量条（无限流量用 ∞ 满格渐变）
    let trafficHtml = '';
    if (inKomari && ku) {
      const used = ku.traffic_used != null ? Number(ku.traffic_used) : 0;
      const limit = (s.traffic_limit && Number(s.traffic_limit)>0) ? Number(s.traffic_limit) : (ku.traffic_limit ? Number(ku.traffic_limit) : 0);
      if (limit > 0) {
        const p = Math.min(100, Math.round(used / limit * 100));
        const col = p >= 90 ? '#f87171' : p >= 70 ? '#fbbf24' : '#34d399';
        trafficHtml = `<div class="v45-traffic">
          <div class="v45-traffic-head"><span>📊 SUM Limit</span><b style="color:${col}">${p}%</b></div>
          <div class="v45-traffic-bar"><i style="width:${p}%;background:${col}"></i></div>
          <div class="v45-traffic-foot"><span>${fmtBytes(used)}</span><span>/ ${fmtBytes(limit)}</span></div>
        </div>`;
      } else {
        // 无限流量：满格渐变条纹 + ∞
        trafficHtml = `<div class="v45-traffic traffic-unlimited">
          <div class="v45-traffic-head"><span>📊 SUM Limit</span><b class="infinity">∞</b></div>
          <div class="v45-traffic-bar"><i class="inf-bar"></i></div>
          <div class="v45-traffic-foot"><span>${fmtBytes(used)}</span><span>/ ∞</span></div>
        </div>`;
      }
    }

    // 三指标（带具体数值）
    const miniMetric = (label, val, detail) => `<div class="v46-metric">
      <span class="v46-metric-label">${escapeHtml(label)}</span>
      <div class="v46-metric-main">
        <div class="v46-metric-bar"><i style="width:${val||0}%;background:${pc(val)}"></i></div>
        <span class="v46-metric-detail">${escapeHtml(detail||'')}</span>
      </div>
      <b style="color:${pc(val)}">${val==null?'-':val+'%'}</b>
    </div>`;
    let cpuName = ku && ku.cpu_name ? ku.cpu_name : '';
    if (ku && (ku.cpu_cores || ku.cpu_physical_cores)) {
      const cores = ku.cpu_cores ? ku.cpu_cores+'核' : '';
      const physical = ku.cpu_physical_cores ? '('+ku.cpu_physical_cores+'物理核)' : '';
      cpuName = cpuName + ' · ' + cores + physical;
    }
    const memDetail = (ku && ku.mem_used!=null) ? `${fmtBytes(Number(ku.mem_used))}/${fmtBytes(Number(ku.mem_total))}` : '';
    const diskDetail = (ku && ku.disk_used!=null) ? `${fmtBytes(Number(ku.disk_used))}/${fmtBytes(Number(ku.disk_total))}` : '';

    // 详情菜单内容（次要信息收进来）
    const argoTransTag = (s.argo_transport || 'xhttp') === 'xhttp' ? 'XHTTP-H3' : ((s.argo_transport || '') === 'both' ? 'XHTTP-H3+WS' : 'WS');
    const tagText = [
      s.port_mode === 'nat' && s.port_range ? `NAT ${s.port_range}` : '全端口',
      s.domain ? `TLS ${s.domain}` : 'ECC 自签',
      s.argo_enabled ? `Argo(${argoTransTag}) ${s.argo_domain||'quick'}` : '',
      bbrLabel(s)
    ].filter(Boolean).join(' · ');
    const detailItems = `
      <button class="menu-item" onclick="openServerNodesModal('${s.id}')">🔗 查看/复制节点链接</button>
      <button class="menu-item" onclick="checkEnvServer('${s.id}')">🔍 测环境</button>
      <button class="menu-item" onclick="cnCheckServer('${s.id}')">🇨🇳 国内探活</button>
      <button class="menu-item" onclick="ispPingOne('${s.id}')">📶 三网延迟</button>
      <button class="menu-item" onclick="inspectSingleServer('${s.id}')">🩺 巡检</button>
      <button class="menu-item" onclick="restartSingleServer('${s.id}')">🔄 重启服务</button>
      <button class="menu-item" onclick="testUnlockServer('${s.id}')">🧪 解锁测试</button>
      <button class="menu-item" onclick="openCmdForSingleServer('${s.id}')">💻 远程命令</button>
      <button class="menu-item" onclick="refreshKomariStatus(true)">📊 刷新探针数据</button>
      <button class="menu-item" onclick="openManualLink('${s.id}')">🔗 手动匹配探针</button>
      <div class="menu-sep"></div>
      <button class="menu-item" onclick="editServer('${s.id}')">✏️ 编辑配置</button>
      ${inKomari?`<button class="menu-item danger" onclick="removeFromKomari('${s.id}')">📊 移出探针</button>`:''}
      <button class="menu-item danger" onclick="uninstallSingleServer('${s.id}')">🗑️ 卸载 Sing-box</button>
      <button class="menu-item danger" onclick="deleteServer('${s.id}')">✖ 移除面板</button>
    `;

    card.innerHTML = `
      <div class="ch-head">
        <div class="ch-left">
          <div class="ch-name-row">
            <span class="card-drag-handle" title="拖拽排序" onclick="event.stopPropagation();">
              <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="8" cy="6" r="1.5"></circle><circle cx="16" cy="6" r="1.5"></circle><circle cx="8" cy="12" r="1.5"></circle><circle cx="16" cy="12" r="1.5"></circle><circle cx="8" cy="18" r="1.5"></circle><circle cx="16" cy="18" r="1.5"></circle></svg>
            </span>
            <label class="custom-checkbox-wrapper card-chk-wrap" onclick="event.stopPropagation();">
              <input type="checkbox" class="server-chk" data-id="${s.id}" ${isSelected?'checked':''} onchange="toggleServerSelect('${s.id}', this.checked)">
              <span class="custom-checkmark"></span>
            </label>
            <span class="ch-name">${escapeHtml(s.name||s.host)}</span>
          </div>
          <div class="ch-meta-row">
            ${badges.map(b=>`<span class="ch-badge-wrap">${b}</span>`).join('')}
          </div>
          <div class="ch-meta-row ch-meta-row2">
            <span class="ch-addr" title="点击复制 IP" onclick="event.stopPropagation();copyToClipboard('${escapeHtml(s.host)}','已复制 IP')">${escapeHtml(s.host)}:${s.port} ⧉</span>
            ${s.os_info?`<span class="ch-os">${escapeHtml(s.os_info)}</span>`:''}
          </div>
        </div>
        <div class="ch-right">
          <span class="status-badge ${statusClass}"><span class="status-dot"></span>${statusText}</span>
          ${s.latency_ms?`<span class="ch-latency">${s.latency_ms}ms</span>`:''}
        </div>
      </div>

      ${ispHtml}
      <div class="v46-info">
        <div class="v46-info-line"><span class="v46-key">📋 探针</span><span class="v46-val">${escapeHtml((ku && ku.name) || s.komari_name || s.tag_main || s.name)}</span></div>
        <div class="v46-info-line"><span class="v46-key">🔌 端口</span><span class="v46-val">${escapeHtml(tagText)}</span></div>
      </div>

      ${inKomari ? `<div class="v45-probe">
        <div class="v45-probe-head"><span>📊 探针实时监控</span><span class="v45-probe-ctl">${probeCtl}</span></div>
        ${miniMetric('CPU', cpuPct, cpuName)}${miniMetric('内存', memPct, memDetail)}${miniMetric('磁盘', diskPct, diskDetail)}
        ${trafficHtml}
        <div class="v46-extra">
          <span>⚡ ↑${ku&&ku.net_out!=null?fmtSpeed(Number(ku.net_out)):'-'} ↓${ku&&ku.net_in!=null?fmtSpeed(Number(ku.net_in)):'-'}</span>
          <span>🖥 负载 ${ku&&ku.load!=null?Number(ku.load).toFixed(2):'-'} · ${ku&&ku.process||'-'}进程 · ${ku&&ku.connections||'-'}连接</span>
          <span>⏱ 在线 ${ku&&ku.uptime!=null?fmtUptime(Number(ku.uptime)):'-'}</span>
        </div>
      </div>` : `<div class="v4-notprobe"><span>未加入探针</span>${probeCtl}</div>`}

      ${archText ? (() => {
        let html = escapeHtml(archText);
        const dCls = daysLeft <= 0 || daysLeft <= 7 ? 'urgent' : daysLeft <= 30 ? 'warn' : '';
        html = html.replace('@@LEFT@@', '<span class="days-left '+dCls+'">').replace('@@END@@', '</span>');
        return `<div class="v4-archive"><span>💰 ${html}</span><button class="arch-edit" onclick="event.stopPropagation();openArchiveModal('${s.id}')">✏️</button></div>`;
      })() : `<button class="v4-archive-add" onclick="event.stopPropagation();openArchiveModal('${s.id}')">💰 设置档案</button>`}

      <div class="v4-actions">
        <button class="btn btn-sm btn-primary" onclick="deploySingleServer('${s.id}')">⚡ 部署</button>
        <button class="btn btn-sm btn-secondary" onclick="openServerNodesModal('${s.id}')" title="查看/复制节点链接、Mihomo YAML 或中转推送">🔗 节点</button>
        <button class="btn btn-sm btn-secondary" onclick="openArchiveModal('${s.id}')">💰 档案</button>
        <div class="more-wrap">
          <button class="btn btn-sm btn-secondary more-btn" onclick="event.stopPropagation();toggleCardMenu(this)">详情 ▾</button>
          <div class="card-menu v4-detail-menu">${detailItems}</div>
        </div>
      </div>
    `;
    setupCardDragEvents(card, s.id);
    grid.appendChild(card);
  });
  updateSelectionUI();
}

function bbrLabel(s) {
  const b = s.bbr_info || (s.last_check_result && s.last_check_result.bbr) || '';
  return (b && b !== 'unknown+unknown') ? '⚡ ' + b : '';
}

function toggleCardMenu(btn) {
  const menu = btn.nextElementSibling;
  const isOpen = menu && menu.classList.contains('open');
  document.querySelectorAll('.card-menu.open').forEach(m => m.classList.remove('open'));
  if (menu && !isOpen) menu.classList.add('open');
}
window.toggleCardMenu = toggleCardMenu;
document.addEventListener('click', function(e) {
  if (!e.target.closest('.more-wrap')) document.querySelectorAll('.card-menu.open').forEach(m => m.classList.remove('open'));
});

// 手动匹配 Komari 探针节点
let _manualLinkSelectedUuid = '';
async function openManualLink(serverId) {
  const s = (state.config.servers || []).find(x => String(x.id) === String(serverId));
  if (!s) return;
  document.getElementById('link-server-id').value = serverId;
  document.getElementById('link-server-name').textContent = s.name || s.host;
  const searchEl = document.getElementById('link-search');
  if (searchEl) searchEl.value = '';
  _manualLinkSelectedUuid = s.komari_uuid || '';
  const box = document.getElementById('link-options');
  if (box) box.innerHTML = '<div style="padding:12px;color:var(--text-dim);font-size:12px;">正在拉取探针节点列表...</div>';
  openModal('modal-manual-link');
  await refreshKomariStatus(true);
  renderLinkOptions();
}
window.openManualLink = openManualLink;

function renderLinkOptions() {
  const box = document.getElementById('link-options');
  if (!box) return;
  const kw = (document.getElementById('link-search')?.value || '').trim().toLowerCase();
  const list = Object.values(komariStatus || {}).filter(n => {
    if (!kw) return true;
    return (n.name || '').toLowerCase().includes(kw) || (n.uuid || '').toLowerCase().includes(kw);
  });
  if (!list.length) {
    box.innerHTML = '<div style="padding:12px;color:var(--text-dim);font-size:12px;">暂无可匹配的探针节点，请先在全局配置中设置 Komari API Key。</div>';
    return;
  }
  box.innerHTML = list.map(n => {
    const sel = String(n.uuid) === String(_manualLinkSelectedUuid);
    const dot = n.online ? '🟢' : '⚪';
    const bound = n.server_id ? ' <span style="opacity:.7;font-size:11px;">(已关联)</span>' : '';
    return `<label style="display:flex;align-items:center;gap:8px;padding:7px 9px;border-radius:6px;cursor:pointer;background:${sel?'rgba(6,182,212,0.14)':'transparent'};">
      <input type="radio" name="manual-link-radio" value="${escapeHtml(n.uuid)}" ${sel?'checked':''} onchange="_manualLinkSelectedUuid=this.value">
      <span style="flex:1;font-size:13px;">${dot} <strong>${escapeHtml(n.name||n.uuid)}</strong>${bound}</span>
      <code style="font-size:11px;color:var(--text-dim);">${escapeHtml((n.uuid||'').slice(0,8))}</code>
    </label>`;
  }).join('');
}
window.renderLinkOptions = renderLinkOptions;

async function saveManualLink() {
  const serverId = document.getElementById('link-server-id')?.value;
  const checked = document.querySelector('input[name="manual-link-radio"]:checked');
  const uuid = (checked ? checked.value : _manualLinkSelectedUuid || '').trim();
  if (!serverId || !uuid) {
    showToast('请先选择一个探针节点', 'warning');
    return;
  }
  try {
    const r = await fetch('/api/komari/link/' + encodeURIComponent(serverId), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ uuid })
    });
    const d = await r.json();
    if (!d.success) throw new Error(d.message || '匹配失败');
    showToast('✅ ' + d.message, 'success');
    closeModal('modal-manual-link');
    await loadConfig();
    await refreshKomariStatus(true);
  } catch (e) {
    showToast('❌ ' + e.message, 'error');
  }
}
window.saveManualLink = saveManualLink;


// ------------------------------------------------------------------------------
// Multi-Selection Controls
// ------------------------------------------------------------------------------
function toggleServerSelect(id, isChecked) {
  if (isChecked) {
    state.selectedIds.add(id);
  } else {
    state.selectedIds.delete(id);
  }
  updateSelectionUI();
  const chk = document.querySelector(`.server-chk[data-id="${id}"]`);
  if (chk) {
    const card = chk.closest('.server-card');
    if (card) {
      if (isChecked) card.classList.add('selected');
      else card.classList.remove('selected');
    }
  }
}
window.toggleServerSelect = toggleServerSelect;

function getSelectedIds() {
  return Array.from(state.selectedIds);
}
window.getSelectedIds = getSelectedIds;

function toggleSelectAll(isChecked) {
  const visible = getVisibleServers();
  visible.forEach(s => {
    if (isChecked) state.selectedIds.add(s.id);
    else state.selectedIds.delete(s.id);
  });
  renderServers();
}
window.toggleSelectAll = toggleSelectAll;

function invertSelection() {
  const visible = getVisibleServers();
  visible.forEach(s => {
    if (state.selectedIds.has(s.id)) {
      state.selectedIds.delete(s.id);
    } else {
      state.selectedIds.add(s.id);
    }
  });
  renderServers();
}
window.invertSelection = invertSelection;

function clearSelection() {
  state.selectedIds.clear();
  renderServers();
}
window.clearSelection = clearSelection;

function updateSelectionUI() {
  const count = state.selectedIds.size;
  const badge = document.getElementById('selection-status-badge');
  const quickActions = document.getElementById('selection-quick-actions');
  const floatBar = document.getElementById('floating-batch-bar');
  const floatCount = document.getElementById('float-selected-count');
  const chkAll = document.getElementById('chk-select-all');

  if (badge) badge.innerHTML = `已选择 <strong>${count}</strong> 台 VPS`;
  if (floatCount) floatCount.textContent = count;

  if (count > 0) {
    if (quickActions) quickActions.style.display = 'flex';
    if (floatBar) floatBar.style.display = 'block';
  } else {
    if (quickActions) quickActions.style.display = 'none';
    if (floatBar) floatBar.style.display = 'none';
  }

  const visible = getVisibleServers();
  if (chkAll) {
    if (visible.length > 0 && visible.every(s => state.selectedIds.has(s.id))) {
      chkAll.checked = true;
      chkAll.indeterminate = false;
    } else if (visible.some(s => state.selectedIds.has(s.id))) {
      chkAll.checked = false;
      chkAll.indeterminate = true;
    } else {
      chkAll.checked = false;
      chkAll.indeterminate = false;
    }
  }

  updateCmdTargetIndicator();
}
window.updateSelectionUI = updateSelectionUI;

// ------------------------------------------------------------------------------
// Card Drag and Drop Reordering Handlers
// ------------------------------------------------------------------------------
function setupCardDragEvents(card, serverId) {
  card.addEventListener('dragstart', (e) => {
    // Avoid dragging when clicking on inputs, buttons, checkboxes or labels
    if (['INPUT', 'BUTTON', 'A', 'LABEL', 'SELECT'].includes(e.target.tagName)) {
      e.preventDefault();
      return;
    }
    draggedCard = card;
    card.classList.add('dragging');
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/plain', serverId);
  });

  card.addEventListener('dragend', () => {
    if (draggedCard) {
      draggedCard.classList.remove('dragging');
      draggedCard = null;
    }
    const grid = document.getElementById('server-grid');
    if (!grid) return;
    const cards = Array.from(grid.querySelectorAll('.server-card'));
    const newOrder = cards.map(c => c.dataset.id).filter(Boolean);
    persistServerOrder(newOrder);
  });
}

async function persistServerOrder(newOrder) {
  if (!newOrder || newOrder.length === 0) return;

  const currentServers = state.config.servers || [];
  const oldOrder = currentServers.map(s => s.id);
  const isSame = oldOrder.length === newOrder.length && oldOrder.every((id, idx) => id === newOrder[idx]);
  if (isSame) return;

  // Reorder local state
  const map = new Map(currentServers.map(s => [s.id, s]));
  const reordered = [];
  newOrder.forEach(id => {
    if (map.has(id)) {
      reordered.push(map.get(id));
      map.delete(id);
    }
  });
  map.forEach(s => reordered.push(s));
  state.config.servers = reordered;

  try {
    localStorage.setItem('vps_cm_servers_backup', JSON.stringify(reordered));
  } catch(e) {}

  showToast('VPS 卡片顺序已更新', 'info');

  try {
    await fetch('/api/servers/reorder', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ server_ids: newOrder })
    });
  } catch (err) {
    console.error('Failed to save server reorder:', err);
  }
}
window.persistServerOrder = persistServerOrder;

// ------------------------------------------------------------------------------
// Remote Shell Command Execution Handlers
// ------------------------------------------------------------------------------
function updateCmdTargetIndicator() {
  const badge = document.getElementById('cmd-target-badge');
  const detail = document.getElementById('cmd-target-detail');
  if (!badge) return;

  const totalServers = (state.config.servers || []).length;
  const count = state.selectedIds.size;
  if (count > 0) {
    badge.textContent = `🎯 发送目标: 已勾选 ${count} 台 VPS`;
    badge.classList.add('badge-highlight');
    if (detail) detail.textContent = `(点击执行将下发至勾选的 ${count} 台机器)`;
  } else {
    badge.textContent = `🎯 发送目标: 全部 VPS`;
    badge.classList.remove('badge-highlight');
    if (detail) detail.textContent = `(共 ${totalServers} 台，可勾选单台或多台机器单独发送)`;
  }
}

function setAndRunQuickCmd(cmd) {
  const input = document.getElementById('quick-cmd-input');
  if (input) input.value = cmd;
  executeQuickCommand();
}
window.setAndRunQuickCmd = setAndRunQuickCmd;

function handleQuickCmdKeydown(e) {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault();
    executeQuickCommand();
  }
}
window.handleQuickCmdKeydown = handleQuickCmdKeydown;

function handleModalCmdKeydown(e) {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault();
    runModalCommand();
  }
}
window.handleModalCmdKeydown = handleModalCmdKeydown;

function openCmdForSingleServer(serverId) {
  const server = (state.config.servers || []).find(s => String(s.id) === String(serverId));
  state.cmdTargetIds = [serverId];
  openModal('modal-cmd-exec');

  const targetDesc = document.getElementById('cmd-modal-target-desc');
  if (targetDesc) {
    if (server) {
      targetDesc.textContent = `单机目标: [${server.name || server.host}] (${server.host}:${server.port})`;
    } else {
      targetDesc.textContent = `单机目标: [主机 ID: ${serverId}]`;
    }
  }
  const modalInput = document.getElementById('modal-cmd-input');
  if (modalInput) {
    setTimeout(() => {
      modalInput.focus();
      modalInput.select();
    }, 100);
  }
}
window.openCmdForSingleServer = openCmdForSingleServer;

function openCommandModalForSelected() {
  const selected = getSelectedIds();
  state.cmdTargetIds = selected;
  openModal('modal-cmd-exec');

  const targetDesc = document.getElementById('cmd-modal-target-desc');
  if (targetDesc) {
    if (selected.length > 0) {
      targetDesc.textContent = `批量目标: 已勾选 ${selected.length} 台 VPS`;
    } else {
      targetDesc.textContent = `全量目标: 全部 ${(state.config.servers || []).length} 台 VPS`;
    }
  }
  const modalInput = document.getElementById('modal-cmd-input');
  if (modalInput) {
    setTimeout(() => {
      modalInput.focus();
      modalInput.select();
    }, 100);
  }
}
window.openCommandModalForSelected = openCommandModalForSelected;

function executeQuickCommand() {
  const quickInput = document.getElementById('quick-cmd-input');
  const cmd = (quickInput ? quickInput.value : '').trim();
  if (!cmd) {
    showToast('请输入要执行的 Shell 命令', 'warning');
    if (quickInput) quickInput.focus();
    return;
  }

  const selected = getSelectedIds();
  state.cmdTargetIds = selected;

  const modalInput = document.getElementById('modal-cmd-input');
  if (modalInput) modalInput.value = cmd;

  openModal('modal-cmd-exec');
  dispatchCmdExecution(cmd, state.cmdTargetIds);
}
window.executeQuickCommand = executeQuickCommand;

function runModalCommand() {
  const modalInput = document.getElementById('modal-cmd-input');
  const cmd = (modalInput ? modalInput.value : '').trim();
  if (!cmd) {
    showToast('请输入要执行的 Shell 命令', 'warning');
    if (modalInput) modalInput.focus();
    return;
  }
  dispatchCmdExecution(cmd, state.cmdTargetIds);
}
window.runModalCommand = runModalCommand;

function reRunModalCmd() {
  if (!state.lastExecutedCmd) {
    showToast('当前没有可重新执行的命令', 'info');
    return;
  }
  const modalInput = document.getElementById('modal-cmd-input');
  if (modalInput) modalInput.value = state.lastExecutedCmd;
  dispatchCmdExecution(state.lastExecutedCmd, state.cmdTargetIds);
}
window.reRunModalCmd = reRunModalCmd;

async function dispatchCmdExecution(cmd, targetIds) {
  state.lastExecutedCmd = cmd;
  const statsEl = document.getElementById('cmd-modal-stats');
  const targetDesc = document.getElementById('cmd-modal-target-desc');
  const screen = document.getElementById('cmd-terminal-content');
  const tabsBar = document.getElementById('cmd-tabs-bar');
  const btnSend = document.getElementById('btn-modal-cmd-send');

  const targetsCount = targetIds && targetIds.length > 0 ? targetIds.length : (state.config.servers || []).length;
  if (targetDesc) {
    if (targetIds && targetIds.length === 1) {
      const s = (state.config.servers || []).find(x => String(x.id) === String(targetIds[0]));
      targetDesc.textContent = s ? `单机目标: [${s.name || s.host}]` : `目标: 1 台 VPS`;
    } else {
      targetDesc.textContent = targetIds && targetIds.length > 0 ? `批量目标: ${targetIds.length} 台 VPS` : `全量目标: 全部 ${targetsCount} 台 VPS`;
    }
  }

  if (statsEl) {
    statsEl.className = 'badge badge-info';
    statsEl.innerHTML = `⏳ 正在连接 ${targetsCount} 台服务器并发执行...`;
  }
  if (btnSend) btnSend.disabled = true;

  if (tabsBar) tabsBar.innerHTML = '';
  if (screen) {
    screen.innerHTML = `
      <div class="cmd-running-state">
        <div class="cmd-run-info-banner">
          <span>命令: <code>${escapeHtml(cmd)}</code></span>
          <span style="color:var(--color-cyan);">⏳ 正在并发建立 SSH 连接并执行命令...</span>
        </div>
        <div style="padding: 24px; text-align: center; color: var(--text-muted); font-size: 13px;">
          服务器执行中，请稍候...
        </div>
      </div>
    `;
  }

  try {
    const res = await fetch('/api/server/exec_cmd', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        cmd: cmd,
        server_ids: targetIds,
        timeout: 35
      })
    });
    const data = await res.json();
    if (!data.success) {
      if (statsEl) {
        statsEl.className = 'badge badge-danger';
        statsEl.textContent = `执行失败: ${data.message}`;
      }
      if (screen) {
        screen.innerHTML = `<div class="cmd-error-block">❌ 错误: ${escapeHtml(data.message)}</div>`;
      }
      return;
    }

    state.lastCmdResults = data.results || [];
    state.activeCmdTab = 'all';

    if (statsEl) {
      statsEl.className = data.fail_count === 0 ? 'badge badge-success' : (data.success_count === 0 ? 'badge badge-danger' : 'badge badge-warning');
      statsEl.textContent = `共 ${data.total} 台 | 🟢 成功 ${data.success_count} | 🔴 失败 ${data.fail_count}`;
    }

    renderCmdTabsAndScreen();
  } catch (err) {
    if (statsEl) {
      statsEl.className = 'badge badge-danger';
      statsEl.textContent = `网络错误: ${err.message}`;
    }
    if (screen) {
      screen.innerHTML = `<div class="cmd-error-block">❌ 客户端通信异常: ${escapeHtml(err.message)}</div>`;
    }
  } finally {
    if (btnSend) btnSend.disabled = false;
  }
}

function renderCmdTabsAndScreen() {
  const tabsBar = document.getElementById('cmd-tabs-bar');
  const results = state.lastCmdResults || [];
  if (!tabsBar) return;

  tabsBar.innerHTML = '';

  // Tab: All Summary
  const allTab = document.createElement('button');
  allTab.type = 'button';
  allTab.className = `cmd-tab ${state.activeCmdTab === 'all' ? 'active' : ''}`;
  allTab.innerHTML = `📑 全部输出汇总 (${results.length})`;
  allTab.onclick = () => switchCmdTab('all');
  tabsBar.appendChild(allTab);

  // Individual Server Tabs
  results.forEach(r => {
    const tab = document.createElement('button');
    tab.type = 'button';
    tab.className = `cmd-tab ${state.activeCmdTab === r.id ? 'active' : ''}`;
    const statusIcon = r.success ? '🟢' : '🔴';
    tab.innerHTML = `${statusIcon} ${escapeHtml(r.name || r.host)} <small style="opacity:0.75; font-size:11px;">(${r.duration_ms}ms)</small>`;
    tab.onclick = () => switchCmdTab(r.id);
    tabsBar.appendChild(tab);
  });

  renderCmdScreenContent();
}

function switchCmdTab(tabId) {
  state.activeCmdTab = tabId;
  const tabsBar = document.getElementById('cmd-tabs-bar');
  if (tabsBar) {
    const buttons = tabsBar.querySelectorAll('.cmd-tab');
    buttons.forEach((b, idx) => {
      if (idx === 0 && tabId === 'all') b.classList.add('active');
      else if (idx > 0 && String((state.lastCmdResults[idx - 1] || {}).id) === String(tabId)) b.classList.add('active');
      else b.classList.remove('active');
    });
  }
  renderCmdScreenContent();
}
window.switchCmdTab = switchCmdTab;

function renderCmdScreenContent() {
  const screen = document.getElementById('cmd-terminal-content');
  if (!screen) return;

  const results = state.lastCmdResults || [];
  if (results.length === 0) {
    screen.innerHTML = '<div class="cmd-empty-hint">暂无命令输出</div>';
    return;
  }

  if (state.activeCmdTab === 'all') {
    let html = `
      <div class="cmd-run-info-banner">
        <span>执行命令: <code>${escapeHtml(state.lastExecutedCmd)}</code></span>
        <span>共并发执行 <strong>${results.length}</strong> 台服务器</span>
      </div>
    `;

    results.forEach(r => {
      const exitBadge = r.success 
        ? `<span class="cmd-exit-badge success">退出码 0 [OK]</span>` 
        : `<span class="cmd-exit-badge error">退出码 ${r.code} [ERR]</span>`;
      
      const content = r.output ? escapeHtml(r.output) : (r.error ? escapeHtml(r.error) : '<span class="text-dim">(命令执行完毕，无标准控制台输出)</span>');
      
      html += `
        <div class="cmd-server-block ${r.success ? 'server-ok' : 'server-fail'}">
          <div class="cmd-server-header">
            <div class="cmd-server-title">
              <span class="cmd-status-indicator ${r.success ? 'online' : 'error'}"></span>
              <strong>${escapeHtml(r.name || r.host)}</strong>
              <span class="text-dim">(${escapeHtml(r.host)}:${r.port})</span>
            </div>
            <div class="cmd-server-meta">
              <span class="cmd-duration">耗时: ${r.duration_ms}ms</span>
              ${exitBadge}
            </div>
          </div>
          <pre class="cmd-server-output"><code>${content}</code></pre>
        </div>
      `;
    });
    screen.innerHTML = html;
  } else {
    const r = results.find(x => String(x.id) === String(state.activeCmdTab));
    if (!r) {
      screen.innerHTML = '<div class="cmd-empty-hint">未找到该服务器输出</div>';
      return;
    }
    const exitBadge = r.success 
      ? `<span class="cmd-exit-badge success">退出码 0 [OK]</span>` 
      : `<span class="cmd-exit-badge error">退出码 ${r.code} [ERR]</span>`;
    const content = r.output ? escapeHtml(r.output) : (r.error ? escapeHtml(r.error) : '<span class="text-dim">(无标准输出)</span>');

    screen.innerHTML = `
      <div class="cmd-run-info-banner" style="margin-bottom:12px;">
        <span>命令: <code>${escapeHtml(state.lastExecutedCmd)}</code></span>
        <span>服务器: <strong>${escapeHtml(r.name || r.host)}</strong> (${escapeHtml(r.host)}:${r.port})</span>
      </div>
      <div class="cmd-server-block ${r.success ? 'server-ok' : 'server-fail'}" style="margin:0; border:none; background:transparent;">
        <div class="cmd-server-header" style="padding-top:0;">
          <div class="cmd-server-title">
            <span class="cmd-status-indicator ${r.success ? 'online' : 'error'}"></span>
            <strong>${escapeHtml(r.name || r.host)}</strong>
            <span class="text-dim">(${escapeHtml(r.host)}:${r.port})</span>
          </div>
          <div class="cmd-server-meta">
            <span class="cmd-duration">耗时: ${r.duration_ms}ms</span>
            ${exitBadge}
          </div>
        </div>
        <pre class="cmd-server-output"><code>${content}</code></pre>
      </div>
    `;
  }
}

function copyCmdExecOutput() {
  const screen = document.getElementById('cmd-terminal-content');
  if (!screen) return;
  const text = screen.innerText || screen.textContent || '';
  if (!text.trim()) {
    showToast('输出窗口为空，无法复制', 'warning');
    return;
  }
  copyToClipboard(text, '已复制当前命令执行结果至剪贴板');
}
window.copyCmdExecOutput = copyCmdExecOutput;

function escapeHtml(text) {
  if (!text) return '';
  const map = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#039;' };
  return String(text).replace(/[&<>"']/g, m => map[m]);
}

function copyToClipboard(text, customMsg) {
  if (!text) return;
  const displayText = customMsg || (text.length > 50 ? '已复制到剪贴板' : `已复制: ${text}`);

  // Fallback copy using hidden textarea (100% works in HTTP / non-secure contexts)
  function fallbackCopy(str) {
    try {
      const textarea = document.createElement('textarea');
      textarea.value = str;
      textarea.setAttribute('readonly', '');
      textarea.style.position = 'fixed';
      textarea.style.top = '0';
      textarea.style.left = '0';
      textarea.style.width = '2em';
      textarea.style.height = '2em';
      textarea.style.padding = '0';
      textarea.style.border = 'none';
      textarea.style.outline = 'none';
      textarea.style.boxShadow = 'none';
      textarea.style.background = 'transparent';
      textarea.style.opacity = '0';
      document.body.appendChild(textarea);
      textarea.focus();
      textarea.select();
      const successful = document.execCommand('copy');
      document.body.removeChild(textarea);
      if (successful) {
        showToast(displayText, 'info');
        return true;
      }
    } catch (err) {
      console.warn('Fallback copy failed:', err);
    }
    return false;
  }

  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(text).then(() => {
      showToast(displayText, 'info');
    }).catch(() => {
      if (!fallbackCopy(text)) {
        showToast('复制失败，请手动选择复制', 'error');
      }
    });
  } else {
    if (!fallbackCopy(text)) {
      showToast('复制失败，请手动选择复制', 'error');
    }
  }
}

// Clean Cloudflare Argo Tunnel token (removes prefixes like 'cloudflared.exe service install' and trailing flags)
function cleanArgoToken(text) {
  if (!text) return '';
  let str = String(text).trim();
  const eyjIndex = str.indexOf('eyJ');
  if (eyjIndex !== -1) {
    str = str.substring(eyjIndex);
    // Take the token part up to next whitespace/flag
    str = str.split(/\s+/)[0];
    // Strip trailing quotes, semicolons, brackets
    str = str.replace(/['"`;]+$/, '').replace(/^['"]+/, '');
  }
  return str.trim();
}

// ------------------------------------------------------------------------------
// Event Listeners: Search & Filters
// ------------------------------------------------------------------------------

// ==============================================================================
// 亮/暗主题切换
// ==============================================================================
function applyTheme(isLight) {
  document.body.classList.toggle('light-theme', isLight);
  const label = document.getElementById('theme-label');
  const icon = document.getElementById('theme-icon');
  if (label) label.textContent = isLight ? '暗色' : '亮色';
  if (icon) {
    // 亮色主题下显示月亮(切到暗色)，暗色主题下显示太阳(切到亮色)
    icon.innerHTML = isLight
      ? '<path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"></path>'
      : '<circle cx="12" cy="12" r="5"></circle><line x1="12" y1="1" x2="12" y2="3"></line><line x1="12" y1="21" x2="12" y2="23"></line><line x1="4.22" y1="4.22" x2="5.64" y2="5.64"></line><line x1="18.36" y1="18.36" x2="19.78" y2="19.78"></line><line x1="1" y1="12" x2="3" y2="12"></line><line x1="21" y1="12" x2="23" y2="12"></line><line x1="4.22" y1="19.78" x2="5.64" y2="18.36"></line><line x1="18.36" y1="5.64" x2="19.78" y2="4.22"></line>';
  }
}
function toggleTheme() {
  const isLight = !document.body.classList.contains('light-theme');
  applyTheme(isLight);
  try { localStorage.setItem('vps_cm_theme', isLight ? 'light' : 'dark'); } catch(e) {}
}
window.toggleTheme = toggleTheme;
// 初始化主题（Liquid Console: 强制深色为默认，忽略历史 light 偏好）
try {
  // 清掉旧版遗留的亮色偏好，让新深色设计对所有用户生效
  if (localStorage.getItem('vps_cm_theme') === 'light') {
    localStorage.setItem('vps_cm_theme', 'dark');
  }
  const saved = localStorage.getItem('vps_cm_theme');
  applyTheme(saved === 'light');
} catch(e) { applyTheme(false); }

// Header 下拉菜单切换（工具菜单）
function toggleHdrDropdown(btn) {
  const menu = btn.nextElementSibling;
  if (!menu) return;
  const willOpen = !menu.classList.contains('show');
  document.querySelectorAll('.hdr-dropdown.show').forEach(m => m.classList.remove('show'));
  if (willOpen) menu.classList.add('show');
}
window.toggleHdrDropdown = toggleHdrDropdown;
document.addEventListener('click', function(e) {
  if (!e.target.closest('.dropdown-wrapper')) {
    document.querySelectorAll('.hdr-dropdown.show').forEach(m => m.classList.remove('show'));
  }
});

document.addEventListener('DOMContentLoaded', () => {
  loadFxRates();  // 拉取实时汇率, 用于价格人民币换算
  loadConfig();
  // Komari: 自动加载配置+探针状态，仅在页面可见时每15秒静默刷新
  loadKomariConfig();
  setTimeout(() => refreshKomariStatus(true), 800);
  setInterval(() => { if (!document.hidden) refreshKomariStatus(true); }, 15000);

  // Search input & clear button
  const searchInput = document.getElementById('search-input');
  const searchClearBtn = document.getElementById('search-clear-btn');
  if (searchInput) {
    searchInput.addEventListener('input', (e) => {
      state.search = e.target.value.trim();
      if (searchClearBtn) {
        searchClearBtn.style.display = e.target.value ? 'flex' : 'none';
      }
      renderServers();
    });
  }
  if (searchClearBtn && searchInput) {
    searchClearBtn.addEventListener('click', () => {
      searchInput.value = '';
      state.search = '';
      searchClearBtn.style.display = 'none';
      renderServers();
      searchInput.focus();
    });
  }

  // Filter pills
  const pills = document.querySelectorAll('.filter-pill');
  pills.forEach(pill => {
    pill.addEventListener('click', () => {
      pills.forEach(p => p.classList.remove('active'));
      pill.classList.add('active');
      state.filter = pill.dataset.filter;
      renderServers();
    });
  });

  // Top action buttons (avoid duplicating inline onclick handlers in index.html)
  document.getElementById('btn-test-push-target')?.addEventListener('click', testPushTarget);

  document.getElementById('btn-batch-test')?.addEventListener('click', doBatchConnectivityTest);
  document.getElementById('btn-do-batch-import')?.addEventListener('click', () => doBatchImport(false));
  document.getElementById('btn-do-batch-import-valid')?.addEventListener('click', () => doBatchImport(true));

  document.getElementById('btn-deploy-all')?.addEventListener('click', deployAllServers);
  document.getElementById('btn-inspect-all')?.addEventListener('click', inspectAllServers);

  // Multi-select events
  const chkSelectAll = document.getElementById('chk-select-all');
  if (chkSelectAll) {
    chkSelectAll.addEventListener('change', (e) => toggleSelectAll(e.target.checked));
  }
  document.getElementById('btn-invert-select')?.addEventListener('click', invertSelection);

  // Batch ops dropdown menu toggle
  const batchOpsToggle = document.getElementById('btn-batch-ops-toggle');
  const batchOpsMenu = document.getElementById('batch-ops-menu');
  if (batchOpsToggle && batchOpsMenu) {
    batchOpsToggle.addEventListener('click', (e) => {
      e.stopPropagation();
      batchOpsMenu.classList.toggle('show');
    });
    document.addEventListener('click', () => {
      batchOpsMenu.classList.remove('show');
    });
  }

  document.getElementById('btn-export-config')?.addEventListener('click', () => {
    window.location.href = '/api/export';
  });

  const importFileInput = document.getElementById('import-file-input');
  if (importFileInput) {
    importFileInput.addEventListener('change', uploadConfigFile);
  }

  // NAT port input preview dynamic calculation
  const srvPortMode = document.getElementById('srv-port-mode');
  const srvPortRange = document.getElementById('srv-port-range');
  if (srvPortMode && srvPortRange) {
    srvPortMode.addEventListener('change', updateNatPreview);
    srvPortRange.addEventListener('input', updateNatPreview);
  }

  // Argo toggle
  const srvArgoEnabled = document.getElementById('srv-argo-enabled');
  if (srvArgoEnabled) {
    srvArgoEnabled.addEventListener('change', (e) => {
      document.getElementById('grp-argo-details').style.display = e.target.checked ? 'block' : 'none';
    });
  }

  // Argo Token auto-clean input & paste listener
  const srvArgoToken = document.getElementById('srv-argo-token');
  if (srvArgoToken) {
    const handleArgoTokenCleanup = () => {
      const raw = srvArgoToken.value;
      if (raw && raw.includes('eyJ')) {
        const cleaned = cleanArgoToken(raw);
        if (cleaned !== raw) {
          srvArgoToken.value = cleaned;
          showToast('已自动过滤命令前缀，提取纯净 Argo Token', 'success');
        }
      }
    };
    srvArgoToken.addEventListener('paste', () => setTimeout(handleArgoTokenCleanup, 20));
    srvArgoToken.addEventListener('input', handleArgoTokenCleanup);
    srvArgoToken.addEventListener('blur', handleArgoTokenCleanup);
  }

  // Auto-sync tags from VPS Name/Host (VPS名+本机, VPS名+优选)
  const srvNameEl = document.getElementById('srv-name');
  const srvHostEl = document.getElementById('srv-host');
  const srvTagMainEl = document.getElementById('srv-tag-main');
  const srvTagArgoEl = document.getElementById('srv-tag-argo');

  function syncTagInputs() {
    const base = srvNameEl.value.trim() || (srvHostEl ? srvHostEl.value.trim() : '');
    if (base) {
      srvTagMainEl.value = base + '本机';
      srvTagArgoEl.value = base + '优选';
    }
  }
  srvNameEl?.addEventListener('input', syncTagInputs);
  srvHostEl?.addEventListener('input', () => {
    if (!srvNameEl.value.trim()) syncTagInputs();
  });

  // Auth type toggle
  const srvAuthType = document.getElementById('srv-auth-type');
  if (srvAuthType) {
    srvAuthType.addEventListener('change', (e) => {
      const isKey = e.target.value === 'private_key';
      document.getElementById('grp-password').style.display = isKey ? 'none' : 'block';
      document.getElementById('grp-private-key').style.display = isKey ? 'block' : 'none';
    });
  }

  // Copy logs button
  document.getElementById('btn-copy-logs')?.addEventListener('click', () => {
    const lines = document.getElementById('terminal-lines').innerText;
    copyToClipboard(lines);
  });

  // Server cards dragover container listener
  const gridEl = document.getElementById('server-grid');
  if (gridEl) {
    gridEl.addEventListener('dragover', (e) => {
      e.preventDefault();
      if (!draggedCard) return;
      e.dataTransfer.dropEffect = 'move';
      const targetCard = e.target.closest('.server-card');
      if (targetCard && targetCard !== draggedCard) {
        const rect = targetCard.getBoundingClientRect();
        const midpoint = rect.left + rect.width / 2;
        if (e.clientX > midpoint) {
          targetCard.after(draggedCard);
        } else {
          targetCard.before(draggedCard);
        }
      }
    });
  }
});

// ------------------------------------------------------------------------------
// Global Config Modal Logic
// ------------------------------------------------------------------------------
function openGlobalConfigModal() {
  const g = state.config.global || {};
  document.getElementById('cfg-push-url').value = g.push_url || '';
  const pushTokEl = document.getElementById('cfg-push-token');
  if (pushTokEl) {
    pushTokEl.value = g.push_token || '';
    pushTokEl.placeholder = g.push_token_set ? '已保存 Token (留空保持不变)' : 'WEB_PASSWORD';
  }
  const clusterUrlEl = document.getElementById('cfg-cluster-public-url');
  if (clusterUrlEl) clusterUrlEl.value = g.cluster_public_url || '';
  document.getElementById('cfg-auto-push').checked = g.auto_push !== false;
  const cfTokEl = document.getElementById('cfg-cf-dns-token');
  if (cfTokEl) {
    cfTokEl.value = g.cf_dns_token || '';
    cfTokEl.placeholder = g.cf_dns_token_set ? '已保存 Cloudflare Token (留空保持不变)' : 'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...';
  }

  const protos = g.default_protocols || {};
  document.getElementById('cfg-proto-reality').checked = protos.reality !== false;
  document.getElementById('cfg-proto-hy2').checked = protos.hy2 !== false;
  document.getElementById('cfg-proto-tuic').checked = protos.tuic !== false;
  const anytlsEl = document.getElementById('cfg-proto-anytls');
  if (anytlsEl) anytlsEl.checked = protos.anytls === true;
  const snellEl = document.getElementById('cfg-proto-snell');
  if (snellEl) snellEl.checked = protos.snell === true;
  const snellModeEl = document.getElementById('cfg-snell-mode');
  if (snellModeEl) snellModeEl.value = g.default_snell_mode || 'default';
  const warpModeEl = document.getElementById('cfg-warp-mode');
  if (warpModeEl) warpModeEl.value = g.default_warp_mode || 'off';
  const argoProtoEl = document.getElementById('cfg-argo-protocol');
  if (argoProtoEl) argoProtoEl.value = g.default_argo_protocol || 'http2';
  const argoTransEl = document.getElementById('cfg-argo-transport');
  if (argoTransEl) argoTransEl.value = g.default_argo_transport || 'xhttp';
  const argoXmodeEl = document.getElementById('cfg-argo-xhttp-mode');
  if (argoXmodeEl) argoXmodeEl.value = g.default_argo_xhttp_mode || 'stream-up';

  document.getElementById('cfg-script-url').value = g.install_script_url || '';
  const scriptTokEl = document.getElementById('cfg-script-token');
  if (scriptTokEl) {
    scriptTokEl.value = g.install_script_token || '';
    scriptTokEl.placeholder = g.install_script_token_set
      ? '已保存 GitHub Token (留空保持不变)'
      : 'github_pat_... (公开仓库留空；私有库仅需 Contents: Read-only 权限)';
  }
  const clearTokWrap = document.getElementById('grp-script-token-clear');
  const clearTokChk = document.getElementById('cfg-script-token-clear');
  if (clearTokWrap) clearTokWrap.style.display = g.install_script_token_set ? 'inline-flex' : 'none';
  if (clearTokChk) clearTokChk.checked = false;
  const hopInput = document.getElementById('cfg-default-hop-range');
  if (hopInput) hopInput.value = g.default_hop_range !== undefined ? g.default_hop_range : '30000-32000';
  document.getElementById('cfg-concurrency').value = g.concurrency || 5;

  document.getElementById('cfg-auto-inspect').checked = g.auto_inspect === true;
  document.getElementById('cfg-auto-inspect-interval').value = g.auto_inspect_interval || 60;

  if (document.getElementById('cfg-cn-probe-enabled')) document.getElementById('cfg-cn-probe-enabled').checked = !!g.cn_probe_enabled;
  if (document.getElementById('cfg-cn-probe-host')) document.getElementById('cfg-cn-probe-host').value = g.cn_probe_host || '';
  if (document.getElementById('cfg-cn-probe-port')) document.getElementById('cfg-cn-probe-port').value = g.cn_probe_port || 22;
  if (document.getElementById('cfg-cn-probe-user')) document.getElementById('cfg-cn-probe-user').value = g.cn_probe_user || 'root';
  const cnPwdEl = document.getElementById('cfg-cn-probe-password');
  if (cnPwdEl) {
    cnPwdEl.value = g.cn_probe_password || '';
    cnPwdEl.placeholder = g.cn_probe_password_set ? '已保存密码 (留空保持不变)' : '留空走私钥或本机密钥';
  }
  const cnKeyEl = document.getElementById('cfg-cn-probe-private-key');
  if (cnKeyEl) {
    cnKeyEl.value = g.cn_probe_private_key || '';
    cnKeyEl.placeholder = g.cn_probe_private_key_set
      ? '已保存 SSH 私钥 (留空保持原私钥不变)'
      : '可选：粘贴国内探针机的 SSH 私钥；密码与私钥均留空时尝试本机 ~/.ssh 密钥';
  }

  const adminPwdInput = document.getElementById('cfg-admin-password');
  if (adminPwdInput) adminPwdInput.value = '';
  const loginPathInput = document.getElementById('cfg-login-path');
  if (loginPathInput) loginPathInput.value = g.login_path || 'login';
  const stealthInput = document.getElementById('cfg-stealth-mode');
  if (stealthInput) stealthInput.checked = !!g.stealth_mode;

  openModal('modal-global-config');
}
window.openGlobalConfigModal = openGlobalConfigModal;

function openBatchImportModal() {
  const inputEl = document.getElementById('batch-import-text');
  if (inputEl) inputEl.value = '';
  const nameEl = document.getElementById('batch-import-name');
  if (nameEl) nameEl.value = '';
  const testContainer = document.getElementById('batch-test-container');
  if (testContainer) testContainer.style.display = 'none';
  const validBtn = document.getElementById('btn-do-batch-import-valid');
  if (validBtn) validBtn.style.display = 'none';
  const testBtn = document.getElementById('btn-batch-test');
  if (testBtn) {
    testBtn.disabled = false;
    const testText = document.getElementById('btn-batch-test-text');
    if (testText) testText.textContent = '连通性测试';
  }
  state.testedBatchItems = null;
  openModal('modal-batch-import');
}
window.openBatchImportModal = openBatchImportModal;

async function saveGlobalConfig() {
  const saveBtn = document.getElementById('btn-save-global-config');
  const origBtnText = '保存全局配置';
  if (saveBtn) {
    saveBtn.disabled = true;
    saveBtn.innerHTML = '<span class="status-dot pulsing" style="margin-right:4px;"></span>保存中...';
  }

  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), 15000);

  const payload = {
    push_url: document.getElementById('cfg-push-url').value.trim(),
    push_token: document.getElementById('cfg-push-token').value.trim(),
    cluster_public_url: document.getElementById('cfg-cluster-public-url') ? document.getElementById('cfg-cluster-public-url').value.trim() : '',
    auto_push: document.getElementById('cfg-auto-push').checked,
    cf_dns_token: document.getElementById('cfg-cf-dns-token').value.trim(),
    default_protocols: {
      reality: document.getElementById('cfg-proto-reality').checked,
      hy2: document.getElementById('cfg-proto-hy2').checked,
      tuic: document.getElementById('cfg-proto-tuic').checked,
      anytls: document.getElementById('cfg-proto-anytls') ? document.getElementById('cfg-proto-anytls').checked : false,
      snell: document.getElementById('cfg-proto-snell') ? document.getElementById('cfg-proto-snell').checked : false
    },
    default_snell_mode: document.getElementById('cfg-snell-mode') ? document.getElementById('cfg-snell-mode').value : 'default',
    default_warp_mode: document.getElementById('cfg-warp-mode') ? document.getElementById('cfg-warp-mode').value : 'off',
    default_argo_protocol: document.getElementById('cfg-argo-protocol') ? document.getElementById('cfg-argo-protocol').value : 'http2',
    default_argo_transport: document.getElementById('cfg-argo-transport') ? document.getElementById('cfg-argo-transport').value : 'xhttp',
    default_argo_xhttp_mode: document.getElementById('cfg-argo-xhttp-mode') ? document.getElementById('cfg-argo-xhttp-mode').value : 'stream-up',
    default_hop_range: document.getElementById('cfg-default-hop-range') ? document.getElementById('cfg-default-hop-range').value.trim() : '30000-32000',
    install_script_url: document.getElementById('cfg-script-url').value.trim(),
    install_script_token: document.getElementById('cfg-script-token') ? document.getElementById('cfg-script-token').value.trim() : '',
    clear_install_script_token: document.getElementById('cfg-script-token-clear') ? document.getElementById('cfg-script-token-clear').checked : false,
    concurrency: parseInt(document.getElementById('cfg-concurrency').value) || 5,
    auto_inspect: document.getElementById('cfg-auto-inspect').checked,
    auto_inspect_interval: parseInt(document.getElementById('cfg-auto-inspect-interval').value) || 60,
    cn_probe_enabled: document.getElementById('cfg-cn-probe-enabled') ? document.getElementById('cfg-cn-probe-enabled').checked : false,
    cn_probe_host: document.getElementById('cfg-cn-probe-host') ? document.getElementById('cfg-cn-probe-host').value.trim() : '',
    cn_probe_port: parseInt(document.getElementById('cfg-cn-probe-port')?.value) || 22,
    cn_probe_user: document.getElementById('cfg-cn-probe-user') ? (document.getElementById('cfg-cn-probe-user').value.trim() || 'root') : 'root',
    cn_probe_password: document.getElementById('cfg-cn-probe-password') ? document.getElementById('cfg-cn-probe-password').value : '',
    cn_probe_private_key: document.getElementById('cfg-cn-probe-private-key') ? document.getElementById('cfg-cn-probe-private-key').value : '',
    admin_password: document.getElementById('cfg-admin-password') ? document.getElementById('cfg-admin-password').value.trim() : '',
    login_path: document.getElementById('cfg-login-path') ? document.getElementById('cfg-login-path').value.trim() : 'login',
    stealth_mode: document.getElementById('cfg-stealth-mode') ? document.getElementById('cfg-stealth-mode').checked : false
  };

  try {
    const res = await fetch('/api/config/global', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
      signal: controller.signal
    });
    const data = await res.json();
    if (data.success) {
      showToast('全局统一策略与安全防护配置已成功保存！', 'success');
      state.config.global = data.data;
      closeModal('modal-global-config');
    } else {
      showToast(`保存失败: ${data.message}`, 'error');
    }
  } catch (err) {
    if (err.name === 'AbortError') {
      showToast('保存全局配置超时，请检查后端运行状态', 'error');
    } else {
      showToast(`保存出错: ${err.message}`, 'error');
    }
  } finally {
    clearTimeout(timeoutId);
    if (saveBtn) {
      saveBtn.disabled = false;
      saveBtn.innerHTML = origBtnText;
    }
  }
}
window.saveGlobalConfig = saveGlobalConfig;

async function testPushTarget() {
  const url = document.getElementById('cfg-push-url').value.trim();
  const token = document.getElementById('cfg-push-token').value.trim();
  if (!url) {
    showToast('请先输入管理平台地址', 'error');
    return;
  }

  showToast('正在测试与管理平台的网络连通性与凭证...', 'info');
  try {
    const res = await fetch('/api/test_push_target', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ url, token })
    });
    const data = await res.json();
    if (data.success) {
      showToast(data.message, 'success');
    } else {
      showToast(data.message, 'error');
    }
  } catch (err) {
    showToast(`测试连通性出错: ${err.message}`, 'error');
  }
}

async function testScriptSource() {
  const url = document.getElementById('cfg-script-url')?.value.trim() || '';
  const token = document.getElementById('cfg-script-token')?.value.trim() || '';
  const clear_token = document.getElementById('cfg-script-token-clear')?.checked || false;
  if (!url) {
    showToast('请先输入 Sing-box 安装脚本源 URL 或 local', 'warning');
    return;
  }
  showToast('正在从面板本机测试拉取与校验脚本...', 'info');
  try {
    const res = await fetch('/api/test_script_source', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ url, token, clear_token })
    });
    const data = await res.json();
    if (data.success) {
      showToast(data.message, 'success');
    } else {
      showToast(data.message || '脚本拉取测试失败', 'error');
    }
  } catch (err) {
    showToast(`测试脚本拉取出错: ${err.message}`, 'error');
  }
}
window.testScriptSource = testScriptSource;

async function testCnProbeTarget() {
  const host = document.getElementById('cfg-cn-probe-host')?.value.trim() || '';
  const port = parseInt(document.getElementById('cfg-cn-probe-port')?.value) || 22;
  const user = document.getElementById('cfg-cn-probe-user')?.value.trim() || 'root';
  const password = document.getElementById('cfg-cn-probe-password')?.value || '';
  const private_key = document.getElementById('cfg-cn-probe-private-key')?.value || '';
  if (!host) {
    showToast('请先输入国内探针机 IP 或域名（本面板在国内可填 127.0.0.1）', 'warning');
    return;
  }
  showToast('正在测试国内探针机 SSH 连通性与 Python3 环境...', 'info');
  try {
    const res = await fetch('/api/test_cn_probe', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ host, port, user, password, private_key })
    });
    const data = await res.json();
    if (data.success) {
      showToast(data.message, 'success');
    } else {
      showToast(data.message || '国内探针测试失败', 'error');
    }
  } catch (err) {
    showToast(`测试国内探针出错: ${err.message}`, 'error');
  }
}
window.testCnProbeTarget = testCnProbeTarget;

// ------------------------------------------------------------------------------
// Add / Edit Server Logic
// ------------------------------------------------------------------------------
function openServerModal(serverId = null) {
  state.activeServerId = serverId;
  const isEdit = !!serverId;
  document.getElementById('server-modal-title').textContent = isEdit ? '编辑 VPS 主机配置' : '添加 VPS 主机';
  document.getElementById('edit-server-id').value = serverId || '';

  if (isEdit) {
    const server = (state.config.servers || []).find(s => String(s.id) === String(serverId));
    if (!server) return;
    const baseName = server.name || server.host || '';
    document.getElementById('srv-name').value = server.name || '';
    document.getElementById('srv-host').value = server.host || '';
    document.getElementById('srv-port').value = server.port || 22;
    document.getElementById('srv-user').value = server.user || 'root';
    document.getElementById('srv-auth-type').value = server.auth_type || 'password';
    const srvPwdEl = document.getElementById('srv-password');
    srvPwdEl.value = server.password || '';
    srvPwdEl.placeholder = server.password_set ? '已保存密码 (留空保持原密码不变)' : '服务器 root 密码';
    const srvKeyEl = document.getElementById('srv-key');
    srvKeyEl.value = server.private_key || '';
    srvKeyEl.placeholder = server.private_key_set ? '已保存私钥 (留空保持原私钥不变)' : '-----BEGIN OPENSSH PRIVATE KEY-----...';
    let displayTagMain = (server.tag_main || '').trim();
    if (!displayTagMain || displayTagMain === baseName || displayTagMain === server.host) {
      displayTagMain = baseName ? baseName + '本机' : '';
    }
    let displayTagArgo = (server.tag_argo || '').trim();
    if (!displayTagArgo || displayTagArgo.endsWith('-Argo') || displayTagArgo === baseName || displayTagArgo === server.host) {
      displayTagArgo = baseName ? baseName + '优选' : '';
    }

    document.getElementById('srv-tag-main').value = displayTagMain;
    document.getElementById('srv-tag-argo').value = displayTagArgo;

    document.getElementById('srv-port-mode').value = server.port_mode || 'auto';
    document.getElementById('srv-port-range').value = server.port_range || '';
    document.getElementById('srv-domain').value = server.domain || '';
    document.getElementById('srv-reality-sni').value = server.reality_sni || '';
    if (document.getElementById('srv-warp-mode')) document.getElementById('srv-warp-mode').value = server.warp_mode || '';
    if (document.getElementById('srv-snell-mode')) document.getElementById('srv-snell-mode').value = server.snell_mode || '';

    document.getElementById('srv-argo-enabled').checked = !!server.argo_enabled;
    if (document.getElementById('srv-argo-mode')) document.getElementById('srv-argo-mode').value = server.argo_mode || 'fixed';
    if (document.getElementById('srv-argo-protocol')) document.getElementById('srv-argo-protocol').value = server.argo_protocol || 'http2';
    if (document.getElementById('srv-argo-transport')) document.getElementById('srv-argo-transport').value = server.argo_transport || (state.config?.global?.default_argo_transport) || 'xhttp';
    if (document.getElementById('srv-argo-xhttp-mode')) document.getElementById('srv-argo-xhttp-mode').value = server.argo_xhttp_mode || (state.config?.global?.default_argo_xhttp_mode) || 'stream-up';
    document.getElementById('srv-argo-domain').value = server.argo_domain || '';
    const srvArgoTokEl = document.getElementById('srv-argo-token');
    srvArgoTokEl.value = server.argo_token || '';
    srvArgoTokEl.placeholder = server.argo_token_set ? '已保存 Argo Token (留空保持不变)' : '粘贴 cloudflared service install 命令或 eyJ... Token';

    const isKey = server.auth_type === 'private_key';
    document.getElementById('grp-password').style.display = isKey ? 'none' : 'block';
    document.getElementById('grp-private-key').style.display = isKey ? 'block' : 'none';
    document.getElementById('grp-argo-details').style.display = server.argo_enabled ? 'block' : 'none';
    toggleArgoModeFields();
    toggleArgoTransportFields();
  } else {
    // New server defaults
    document.getElementById('srv-name').value = '';
    document.getElementById('srv-host').value = '';
    document.getElementById('srv-port').value = 22;
    document.getElementById('srv-user').value = 'root';
    document.getElementById('srv-auth-type').value = 'password';
    document.getElementById('srv-password').value = '';
    document.getElementById('srv-password').placeholder = '服务器 root 密码';
    document.getElementById('srv-key').value = '';
    document.getElementById('srv-key').placeholder = '-----BEGIN OPENSSH PRIVATE KEY-----...';

    document.getElementById('srv-tag-main').value = '';
    document.getElementById('srv-tag-argo').value = '';

    document.getElementById('srv-port-mode').value = 'auto';
    document.getElementById('srv-port-range').value = '';
    document.getElementById('srv-domain').value = '';
    document.getElementById('srv-reality-sni').value = '';
    if (document.getElementById('srv-warp-mode')) document.getElementById('srv-warp-mode').value = '';
    if (document.getElementById('srv-snell-mode')) document.getElementById('srv-snell-mode').value = '';

    document.getElementById('srv-argo-enabled').checked = false;
    if (document.getElementById('srv-argo-mode')) document.getElementById('srv-argo-mode').value = 'fixed';
    if (document.getElementById('srv-argo-protocol')) document.getElementById('srv-argo-protocol').value = (state.config && state.config.global && state.config.global.default_argo_protocol) || 'http2';
    if (document.getElementById('srv-argo-transport')) document.getElementById('srv-argo-transport').value = (state.config && state.config.global && state.config.global.default_argo_transport) || 'xhttp';
    if (document.getElementById('srv-argo-xhttp-mode')) document.getElementById('srv-argo-xhttp-mode').value = (state.config && state.config.global && state.config.global.default_argo_xhttp_mode) || 'stream-up';
    document.getElementById('srv-argo-domain').value = '';
    document.getElementById('srv-argo-token').value = '';
    document.getElementById('srv-argo-token').placeholder = '粘贴 cloudflared service install 命令或 eyJ... Token';

    document.getElementById('grp-password').style.display = 'block';
    document.getElementById('grp-private-key').style.display = 'none';
    document.getElementById('grp-argo-details').style.display = 'none';
    toggleArgoModeFields();
    toggleArgoTransportFields();
  }

  updateNatPreview();
  const saveBtn = document.getElementById('btn-save-server');
  if (saveBtn) {
    saveBtn.disabled = false;
    saveBtn.innerHTML = '保存服务器';
  }
  openModal('modal-server-edit');
}

function toggleArgoModeFields() {
  const modeEl = document.getElementById('srv-argo-mode');
  const fixedEl = document.getElementById('grp-argo-fixed-fields');
  const quickTipEl = document.getElementById('grp-argo-quick-tip');
  if (!modeEl || !fixedEl || !quickTipEl) return;
  const isQuick = modeEl.value === 'quick';
  fixedEl.style.display = isQuick ? 'none' : 'block';
  quickTipEl.style.display = isQuick ? 'block' : 'none';
}
window.toggleArgoModeFields = toggleArgoModeFields;

function toggleArgoTransportFields() {
  const transEl = document.getElementById('srv-argo-transport');
  const xmodeWrap = document.getElementById('grp-argo-xhttp-mode');
  if (!transEl || !xmodeWrap) return;
  xmodeWrap.style.display = (transEl.value === 'ws') ? 'none' : 'block';
}
window.toggleArgoTransportFields = toggleArgoTransportFields;

function updateNatPreview() {
  const mode = document.getElementById('srv-port-mode').value;
  const rangeInput = document.getElementById('srv-port-range').value.trim();
  const preview = document.getElementById('nat-calc-preview');

  if (mode !== 'nat') {
    preview.style.display = 'none';
    return;
  }
  preview.style.display = 'block';

  if (!rangeInput || (!rangeInput.includes('-') && !rangeInput.includes(','))) {
    preview.textContent = '💡 请输入连续范围或逗号分隔端口 (例如: 10020-10039)';
    return;
  }

  let portList = [];
  if (rangeInput.includes('-')) {
    const parts = rangeInput.split('-');
    const startP = parseInt(parts[0].trim());
    const endP = parseInt(parts[1].trim());
    if (isNaN(startP) || isNaN(endP) || endP <= startP) {
      preview.textContent = '⚠️ 端口范围格式不正确，请输入例如 10020-10039';
      return;
    }
    for (let p = startP; p <= endP; p++) portList.push(p);
  } else {
    portList = rangeInput.split(',').map(x => parseInt(x.trim())).filter(x => !isNaN(x) && x > 0);
  }

  const protos = (state.config && state.config.global && state.config.global.default_protocols) || {};
  const enR = protos.reality !== false;
  const enH = protos.hy2 !== false;
  const enT = protos.tuic !== false;
  const enA = protos.anytls === true;
  const enS = protos.snell === true;
  const needed = (enR ? 1 : 0) + (enH ? 1 : 0) + (enT ? 1 : 0) + (enA ? 1 : 0) + (enS ? 1 : 0);

  if (portList.length < needed) {
    preview.textContent = `❌ 端口总数只有 ${portList.length} 个，不足以分配已启用的 ${needed} 个协议`;
    return;
  }

  let idx = 0;
  const pReality = enR ? portList[idx++] : 0;
  const pHy2 = enH ? portList[idx++] : 0;
  const pTuic = enT ? portList[idx++] : 0;
  const pAnytls = enA ? portList[idx++] : 0;
  const pSnell = enS ? portList[idx++] : 0;
  const rem = portList.slice(idx);

  let hopStr = '无 (剩余端口不足2个)';
  if (enH && rem.length >= 2) {
    const isContig = rem.every((v, i) => i === 0 || v === rem[i - 1] + 1);
    hopStr = isContig ? `${rem[0]}-${rem[rem.length - 1]}` : rem.join(',');
  }

  const parts = [];
  if (enR) parts.push(`Reality=${pReality}`);
  if (enH) parts.push(`Hy2=${pHy2}`);
  if (enT) parts.push(`TUIC=${pTuic}`);
  if (enA) parts.push(`AnyTLS=${pAnytls}`);
  if (enS) parts.push(`Snell=${pSnell}`);
  parts.push(`Hy2跳跃池=${hopStr}`);
  preview.textContent = `💡 规划结果: ${parts.join(', ')} (共${portList.length}端口)`;
}

async function saveServer() {
  const saveBtn = document.getElementById('btn-save-server');
  const origBtnText = '保存服务器';
  if (saveBtn) {
    saveBtn.disabled = true;
    saveBtn.innerHTML = '<span class="status-dot pulsing" style="margin-right:4px;"></span>保存中...';
  }

  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), 15000);

  try {
    const serverId = (document.getElementById('edit-server-id').value || '').trim();
    const isEdit = !!serverId;
    const host = document.getElementById('srv-host').value.trim();

    if (!host) {
      showToast('请输入 VPS IP 或域名', 'error');
      return;
    }

    const srvName = document.getElementById('srv-name').value.trim() || host;
    let tagMain = document.getElementById('srv-tag-main').value.trim();
    let tagArgo = document.getElementById('srv-tag-argo').value.trim();
    if (!tagMain || tagMain === srvName || tagMain === host) tagMain = srvName + '本机';
    if (!tagArgo || tagArgo.endsWith('-Argo') || tagArgo === srvName || tagArgo === host) tagArgo = srvName + '优选';

    const payload = {
      name: srvName,
      host: host,
      port: parseInt(document.getElementById('srv-port').value) || 22,
      user: document.getElementById('srv-user').value.trim() || 'root',
      auth_type: document.getElementById('srv-auth-type').value,
      password: document.getElementById('srv-password').value,
      private_key: document.getElementById('srv-key').value,
      tag_main: tagMain,
      tag_argo: tagArgo,
      port_mode: document.getElementById('srv-port-mode').value,
      port_range: document.getElementById('srv-port-range').value.trim(),
      domain: document.getElementById('srv-domain').value.trim(),
      reality_sni: document.getElementById('srv-reality-sni').value.trim(),
      warp_mode: document.getElementById('srv-warp-mode') ? document.getElementById('srv-warp-mode').value : '',
      snell_mode: document.getElementById('srv-snell-mode') ? document.getElementById('srv-snell-mode').value : '',
      argo_enabled: document.getElementById('srv-argo-enabled').checked,
      argo_mode: document.getElementById('srv-argo-mode') ? document.getElementById('srv-argo-mode').value : 'fixed',
      argo_protocol: document.getElementById('srv-argo-protocol') ? document.getElementById('srv-argo-protocol').value : 'http2',
      argo_domain: document.getElementById('srv-argo-domain').value.trim(),
      argo_transport: document.getElementById('srv-argo-transport') ? document.getElementById('srv-argo-transport').value : 'xhttp',
      argo_xhttp_mode: document.getElementById('srv-argo-xhttp-mode') ? document.getElementById('srv-argo-xhttp-mode').value : 'stream-up',
      argo_xhttp_alpn: 'h3',
      argo_token: cleanArgoToken(document.getElementById('srv-argo-token').value)
    };

    const endpoint = isEdit ? `/api/server/update/${serverId}` : '/api/server/add';

    const res = await fetch(endpoint, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
      signal: controller.signal
    });
    const data = await res.json();
    if (data.success) {
      showToast(isEdit ? 'VPS 配置更新成功！' : 'VPS 添加成功！', 'success');
      closeModal('modal-server-edit');
      await loadConfig();
    } else {
      showToast(`保存失败: ${data.message}`, 'error');
    }
  } catch (err) {
    if (err.name === 'AbortError') {
      showToast('保存请求超时，请检查后端服务是否正常运行', 'error');
    } else {
      showToast(`保存出错: ${err.message}`, 'error');
    }
  } finally {
    clearTimeout(timeoutId);
    if (saveBtn) {
      saveBtn.disabled = false;
      saveBtn.innerHTML = origBtnText;
    }
  }
}
window.saveServer = saveServer;
window.openServerModal = openServerModal;

function editServer(serverId) {
  openServerModal(serverId);
}
window.editServer = editServer;

async function restartSingleServer(serverId) {
  const s = (state.config.servers || []).find(i => String(i.id) === String(serverId));
  const name = s ? (s.name || s.host) : '此服务器';

  showToast(`正在向 [${name}] 下发重启服务指令...`, 'info');
  try {
    const res = await fetch('/api/batch_ops', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'restart', server_ids: [serverId] })
    });
    const data = await res.json();
    if (data.success && data.task_id) {
      openTerminal(data.task_id, `重启 Sing-box: [${name}]`);
    } else {
      showToast(`重启下发失败: ${data.message}`, 'error');
    }
  } catch (err) {
    showToast(`重启请求异常: ${err.message}`, 'error');
  }
}
window.restartSingleServer = restartSingleServer;

async function uninstallSingleServer(serverId) {
  const s = (state.config.servers || []).find(i => String(i.id) === String(serverId));
  const name = s ? (s.name || s.host) : '此服务器';

  if (!confirm(`⚠️ 危险操作确认：\n\n确定要在 [${name}] 上彻底卸载 Sing-box、删除所有节点配置、清除证书与 Argo 守护进程吗？\n\n此操作将直接连接服务器并执行彻底卸载清理，全过程实时在控制台展示。`)) {
    return;
  }

  showToast(`正在向 [${name}] 下发彻底卸载指令...`, 'info');
  try {
    const res = await fetch('/api/batch_ops', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'uninstall', server_ids: [serverId] })
    });
    const data = await res.json();
    if (data.success && data.task_id) {
      openTerminal(data.task_id, `彻底卸载清理: [${name}]`);
    } else {
      showToast(`卸载下发失败: ${data.message}`, 'error');
    }
  } catch (err) {
    showToast(`卸载请求异常: ${err.message}`, 'error');
  }
}
window.uninstallSingleServer = uninstallSingleServer;
window.editServer = editServer;

async function deleteServer(serverId) {
  const s = (state.config.servers || []).find(i => String(i.id) === String(serverId));
  const name = s ? (s.name || s.host) : '此服务器';

  if (!confirm(`确定要从集群中移除 [${name}] 吗？`)) {
    return;
  }

  try {
    const res = await fetch(`/api/server/delete/${serverId}`, { method: 'POST' });
    const data = await res.json();
    if (data.success) {
      showToast(`已删除 [${name}]`, 'success');
      loadConfig();
    } else {
      showToast(`删除失败: ${data.message}`, 'error');
    }
  } catch (err) {
    showToast(`删除出错: ${err.message}`, 'error');
  }
}
window.deleteServer = deleteServer;

// ------------------------------------------------------------------------------
// Single Actions: Deploy, Check Env, Inspect, Unlock
// ------------------------------------------------------------------------------
async function deploySingleServer(serverId) {
  const s = (state.config.servers || []).find(i => String(i.id) === String(serverId));
  const name = s ? (s.name || s.host) : 'VPS';

  showToast(`正在启动 [${name}] 的自动化一键部署任务...`, 'info');

  try {
    const res = await fetch(`/api/deploy/${serverId}`, { method: 'POST' });
    const data = await res.json();
    if (data.success && data.task_id) {
      openTerminal(data.task_id, `部署 Sing-box 核心协议: [${name}]`);
    } else {
      showToast(`启动部署失败: ${data.message}`, 'error');
    }
  } catch (err) {
    showToast(`部署请求出错: ${err.message}`, 'error');
  }
}
window.deploySingleServer = deploySingleServer;

async function checkEnvServer(serverId) {
  const s = (state.config.servers || []).find(i => String(i.id) === String(serverId));
  const name = s ? (s.name || s.host) : 'VPS';

  showToast(`正在发起 [${name}] 的系统环境与网络延迟探测...`, 'info');
  try {
    const res = await fetch(`/api/check_env/${serverId}`, { method: 'POST' });
    const data = await res.json();
    if (data.success && data.task_id) {
      openTerminal(data.task_id, `测环境与网络延迟: [${name}]`);
    } else if (data.success) {
      showToast(`[${name}] ${data.message}`, 'success');
      loadConfig();
    } else {
      showToast(`[${name}] 检测失败: ${data.message}`, 'error');
    }
  } catch (err) {
    showToast(`检测出错: ${err.message}`, 'error');
  }
}
window.checkEnvServer = checkEnvServer;

async function inspectSingleServer(serverId) {
  const s = (state.config.servers || []).find(i => String(i.id) === String(serverId));
  const name = s ? (s.name || s.host) : 'VPS';

  showToast(`正在对 [${name}] 发起服务状态与网络巡检...`, 'info');
  try {
    const res = await fetch('/api/inspect_all', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ server_ids: [serverId] })
    });
    const data = await res.json();
    if (data.success && data.task_id) {
      openTerminal(data.task_id, `健康巡检: [${name}]`);
    } else if (data.success) {
      showToast(`[${name}] 巡检完成`, 'success');
      loadConfig();
    } else {
      showToast(`巡检失败: ${data.message}`, 'error');
    }
  } catch (err) {
    showToast(`巡检请求异常: ${err.message}`, 'error');
  }
}
window.inspectSingleServer = inspectSingleServer;

async function testUnlockServer(serverId) {
  const s = (state.config.servers || []).find(i => String(i.id) === String(serverId));
  const name = s ? (s.name || s.host) : 'VPS';
  const host = s ? s.host : '';

  const titleEl = document.getElementById('unlock-modal-title');
  if (titleEl) titleEl.textContent = `流媒体与 AI 解锁报告: [${name}]`;
  const subEl = document.getElementById('unlock-modal-subtitle');
  if (subEl) subEl.textContent = host ? `正在从 ${host} 远程执行测速与风控穿透校验...` : '正在远程执行测速与风控穿透校验...';
  
  ['unlock-val-openai', 'unlock-val-claude', 'unlock-val-gemini', 'unlock-val-youtube', 'unlock-val-netflix', 'unlock-val-tiktok'].forEach(id => {
    const el = document.getElementById(id);
    if (el) { el.textContent = '测试中...'; el.className = 'unlock-card-status badge-info'; }
  });

  openModal('modal-unlock');

  try {
    const res = await fetch(`/api/test_unlock/${serverId}`, { method: 'POST' });
    const data = await res.json();
    if (data.success) {
      const u = data.data;
      if (subEl) subEl.textContent = `测试完成于 ${new Date().toLocaleTimeString()}`;
      
      const setVal = (elId, text) => {
        const el = document.getElementById(elId);
        if (el) {
          const t = text || '未知';
          el.textContent = t;
          el.className = 'unlock-card-status ' + (t.includes('解锁') || t.includes('原生') ? 'badge-success' : 'badge-danger');
        }
      };

      setVal('unlock-val-openai', u.openai);
      setVal('unlock-val-claude', u.claude);
      setVal('unlock-val-gemini', u.gemini);
      setVal('unlock-val-youtube', u.youtube);
      setVal('unlock-val-netflix', u.netflix);
      setVal('unlock-val-tiktok', u.tiktok);
      loadConfig();
    } else {
      if (subEl) subEl.textContent = `测试失败: ${data.message}`;
    }
  } catch (err) {
    if (subEl) subEl.textContent = `请求失败: ${err.message}`;
  }
}
window.testUnlockServer = testUnlockServer;

// ------------------------------------------------------------------------------
// Batch Actions: Deploy All, Inspect All, Batch Import
// ------------------------------------------------------------------------------
async function deployAllServers() {
  const count = (state.config.servers || []).length;
  if (count === 0) {
    showToast('当前集群暂无 VPS，请先添加或导入！', 'error');
    return;
  }

  const selected = getSelectedIds();
  if (selected.length > 0) {
    if (confirm(`检测到当前已勾选 ${selected.length} 台 VPS：\n\n点击【确定】仅部署已勾选的 ${selected.length} 台主机\n点击【取消】则部署全集群全部 ${count} 台主机`)) {
      deploySelectedServers();
      return;
    }
  }

  if (!confirm(`确定要并发一键部署集群内的全部 ${count} 台 VPS 吗？`)) {
    return;
  }

  showToast(`已向后台提交全集群 ${count} 台 VPS 批量部署流水线！`, 'info');
  try {
    const res = await fetch('/api/deploy_all', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ server_ids: [] })
    });
    const data = await res.json();
    if (data.success && data.task_ids && data.task_ids.length > 0) {
      showToast(`已成功下发 ${data.count} 个并行部署任务！`, 'success');
      openTerminal(data.task_ids[0], `全量批量部署任务 (首台主机实时日志)`);
    } else {
      showToast(`批量部署失败: ${data.message}`, 'error');
    }
  } catch (err) {
    showToast(`批量部署出错: ${err.message}`, 'error');
  }
}

async function deploySelectedServers() {
  const selected = getSelectedIds();
  const count = selected.length;
  if (count === 0) {
    showToast('请先勾选需要部署的 VPS', 'info');
    return;
  }

  if (!confirm(`确定要并发部署已选中的 ${count} 台 VPS 吗？`)) return;

  showToast(`已向后台提交选中的 ${count} 台 VPS 部署任务！`, 'info');
  try {
    const res = await fetch('/api/deploy_all', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ server_ids: selected })
    });
    const data = await res.json();
    if (data.success && data.task_ids && data.task_ids.length > 0) {
      showToast(`已成功下发 ${data.count} 台 VPS 部署任务！`, 'success');
      openTerminal(data.task_ids[0], `批量部署任务 (${count}台主机并发)`);
    } else {
      showToast(`部署失败: ${data.message}`, 'error');
    }
  } catch (err) {
    showToast(`部署出错: ${err.message}`, 'error');
  }
}
window.deploySelectedServers = deploySelectedServers;

async function inspectAllServers() {
  const selected = getSelectedIds();
  if (selected.length > 0) {
    if (confirm(`检测到当前已勾选 ${selected.length} 台 VPS：\n\n点击【确定】仅巡检已勾选的 ${selected.length} 台主机\n点击【取消】则巡检全集群主机`)) {
      inspectSelectedServers();
      return;
    }
  }

  showToast('正在向全集群下发健康巡检与延迟探测任务...', 'info');
  try {
    const res = await fetch('/api/inspect_all', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ server_ids: [] })
    });
    const data = await res.json();
    if (data.success && data.task_id) {
      openTerminal(data.task_id, '全集群健康巡检与延迟探测');
    } else if (data.success) {
      showToast(data.message, 'success');
      setTimeout(loadConfig, 3000);
    } else {
      showToast(`巡检失败: ${data.message}`, 'error');
    }
  } catch (err) {
    showToast(`巡检出错: ${err.message}`, 'error');
  }
}
window.inspectAllServers = inspectAllServers;

async function inspectSelectedServers() {
  const selected = getSelectedIds();
  const count = selected.length;
  if (count === 0) {
    showToast('请先勾选需要巡检的 VPS', 'info');
    return;
  }

  showToast(`正在对已选中的 ${count} 台 VPS 下发并发巡检任务...`, 'info');
  try {
    const res = await fetch('/api/inspect_all', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ server_ids: selected })
    });
    const data = await res.json();
    if (data.success && data.task_id) {
      openTerminal(data.task_id, `集群健康巡检 (${count}台)`);
    } else if (data.success) {
      showToast(data.message, 'success');
      setTimeout(loadConfig, 2500);
    } else {
      showToast(`巡检失败: ${data.message}`, 'error');
    }
  } catch (err) {
    showToast(`巡检出错: ${err.message}`, 'error');
  }
}
window.inspectSelectedServers = inspectSelectedServers;

async function batchDeleteSelected() {
  const selected = getSelectedIds();
  const count = selected.length;
  if (count === 0) {
    showToast('请先勾选要移出的 VPS', 'info');
    return;
  }

  if (!confirm(`⚠️ 警告：确定要从集群管理面板中移除已选中的 ${count} 台 VPS 吗？\n（说明：仅从面板列表移除记录，不会修改服务器内部程序与配置）`)) return;

  try {
    const res = await fetch('/api/server/batch_delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ server_ids: selected })
    });
    const data = await res.json();
    if (data.success) {
      showToast(data.message, 'success');
      state.selectedIds.clear();
      loadConfig();
    } else {
      showToast(`移除失败: ${data.message}`, 'error');
    }
  } catch (err) {
    showToast(`移除出错: ${err.message}`, 'error');
  }
}
window.batchDeleteSelected = batchDeleteSelected;

async function triggerBatchOp(action, targetIds = null) {
  const batchOpsMenu = document.getElementById('batch-ops-menu');
  if (batchOpsMenu) batchOpsMenu.classList.remove('show');

  let selected = Array.isArray(targetIds) && targetIds.length > 0 ? targetIds : getSelectedIds();
  const isSubset = selected.length > 0;
  const allServers = state.config.servers || [];

  if (allServers.length === 0) {
    showToast('当前集群内暂无 VPS，请先添加主机', 'error');
    return;
  }

  const targetsCount = isSubset ? selected.length : allServers.length;
  const scopeText = isSubset ? `已勾选的 ${targetsCount} 台 VPS` : `全集群【全部 ${targetsCount} 台 VPS】`;

  const actionMap = {
    restart: { 
      title: '批量重启 Sing-box 服务', 
      confirm: `确定要向 ${scopeText} 发送指令，批量重启 Sing-box 核心进程吗？` 
    },
    update_core: { 
      title: '批量升级 Sing-box 核心', 
      confirm: `确定要在 ${scopeText} 上并发升级 Sing-box 官方最新稳定版核心吗？` 
    },
    update_xray: {
      title: '批量升级 Xray-Argo 核心 (XHTTP+H3)',
      confirm: `确定要在 ${scopeText} 上并发升级 Xray-Argo (VLESS+XHTTP+H3+stream-up) 伴侣核心至最新版本吗？`
    },
    update_cloudflared: { 
      title: '批量升级 Cloudflare 隧道 (cloudflared)', 
      confirm: `确定要在 ${scopeText} 上并发升级 Cloudflare 隧道核心 (cloudflared) 至最新官方稳定版吗？` 
    },
    push_nodes: { 
      title: '批量推送节点至订阅管理平台', 
      confirm: `确定要让 ${scopeText} 将本机所有节点（含 Argo XHTTP+H3 / WS 与探针配额元数据）同步推送到订阅管理平台吗？（直推失败时自动由本面板中转补推）` 
    },
    update_script: { 
      title: '批量更新 sb 本地运维脚本', 
      confirm: `确定要在 ${scopeText} 上刷新 /usr/local/bin/sb 快捷运维脚本至最新版本吗？` 
    },
    reapply_bbr: { 
      title: '批量刷新激活 BBR+fq', 
      confirm: `确定要在 ${scopeText} 上刷新并永久激活 BBRv3 / BBR + fq 拥塞控制吗？` 
    },
    uninstall: { 
      title: '彻底卸载节点脚本与全部服务', 
      confirm: `⚠️ 高危操作警告：确定要在 ${scopeText} 上【彻底停止并卸载 Sing-box、Argo 隧道、域名证书、端口规则与所有节点配置】吗？该操作不可逆！` 
    }
  };

  const meta = actionMap[action] || { title: `批量操作: ${action}`, confirm: `确定对 ${scopeText} 执行 [${action}] 吗？` };
  if (!confirm(meta.confirm)) return;

  showToast(`正在向目标机器提交【${meta.title}】任务...`, 'info');
  try {
    const res = await fetch('/api/batch_ops', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: action, server_ids: selected })
    });
    const data = await res.json();
    if (data.success && data.task_id) {
      openTerminal(data.task_id, `${meta.title} (${targetsCount}台主机)`);
    } else {
      showToast(`下发批量任务失败: ${data.message}`, 'error');
    }
  } catch (err) {
    showToast(`批量任务请求异常: ${err.message}`, 'error');
  }
}
window.triggerBatchOp = triggerBatchOp;

async function doBatchConnectivityTest() {
  const text = document.getElementById('batch-import-text').value.trim();
  const namePrefix = document.getElementById('batch-import-name').value.trim();
  if (!text) {
    showToast('请先粘贴 VPS 列表文本', 'warning');
    return;
  }

  const btn = document.getElementById('btn-batch-test');
  const btnText = document.getElementById('btn-batch-test-text');
  const container = document.getElementById('batch-test-container');
  const tbody = document.getElementById('batch-test-tbody');
  const badge = document.getElementById('batch-test-badge');
  const summaryEl = document.getElementById('batch-test-summary');
  const validBtn = document.getElementById('btn-do-batch-import-valid');

  container.style.display = 'block';
  badge.className = 'badge badge-info';
  badge.textContent = '测试握手中...';
  summaryEl.textContent = '正在并发建立 SSH 连接并测试连通性...';
  tbody.innerHTML = `<tr><td colspan="6" style="text-align:center; padding:18px; color:var(--text-dim);"><span class="status-dot pulsing" style="margin-right:6px;"></span>正在并发测试主机连通性并识别系统架构...</td></tr>`;

  btn.disabled = true;
  btnText.textContent = '正在测试...';
  if (validBtn) validBtn.style.display = 'none';

  try {
    const res = await fetch('/api/batch_test_connection', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text, name_prefix: namePrefix })
    });
    const data = await res.json();
    if (!data.success) {
      showToast(data.message || '连通性测试失败', 'error');
      tbody.innerHTML = `<tr><td colspan="6" style="text-align:center; padding:12px; color:var(--color-danger);">${escapeHtml(data.message)}</td></tr>`;
      badge.className = 'badge badge-danger';
      badge.textContent = '解析异常';
      return;
    }

    state.testedBatchItems = data.results;
    badge.className = data.fail_count === 0 ? 'badge badge-success' : (data.success_count === 0 ? 'badge badge-danger' : 'badge badge-warning');
    badge.textContent = `测试完成 (${data.success_count}/${data.total} 成功)`;
    summaryEl.innerHTML = `共 <strong>${data.total}</strong> 台：<span style="color:var(--color-success); font-weight:600;">${data.success_count} 台成功</span>，<span style="color:var(--color-danger);">${data.fail_count} 台失败</span>`;

    if (data.results && data.results.length > 0) {
      let rowsHtml = '';
      data.results.forEach((r, idx) => {
        const isOk = !!r.success;
        const statusHtml = isOk
          ? `<span class="badge badge-success" style="display:inline-flex; align-items:center; gap:4px;"><span class="status-dot"></span>连通正常</span>`
          : `<span class="badge badge-danger" style="display:inline-flex; align-items:center; gap:4px;"><span class="status-dot"></span>${escapeHtml(r.message || '连接失败')}</span>`;
        const metricHtml = isOk
          ? `<span style="color:var(--color-cyan); font-weight:600;">${r.latency}ms</span> <span style="color:var(--text-dim); font-size:0.75rem;">(${escapeHtml(r.os_info || 'Linux')})</span>`
          : `<span style="color:var(--text-dim);">-</span>`;

        rowsHtml += `
          <tr style="border-bottom:1px solid rgba(255,255,255,0.05);">
            <td style="text-align:center; color:var(--text-dim);">${idx + 1}</td>
            <td style="font-weight:600; color:var(--color-cyan);">${escapeHtml(r.name)}</td>
            <td style="font-family:var(--font-mono);">${escapeHtml(r.host)}:${r.port}</td>
            <td>${escapeHtml(r.user)}</td>
            <td>${statusHtml}</td>
            <td>${metricHtml}</td>
          </tr>
        `;
      });
      tbody.innerHTML = rowsHtml;
    }

    if (data.success_count > 0 && data.fail_count > 0) {
      if (validBtn) {
        document.getElementById('batch-valid-count').textContent = data.success_count;
        validBtn.style.display = 'inline-block';
      }
    } else {
      if (validBtn) validBtn.style.display = 'none';
    }

    if (data.fail_count === 0) {
      showToast(`所有 ${data.total} 台 VPS 连通性测试全部通过！`, 'success');
    } else if (data.success_count > 0) {
      showToast(`连通性测试完成：${data.success_count} 台成功，${data.fail_count} 台失败`, 'warning');
    } else {
      showToast(`所有 ${data.total} 台 VPS 均连接失败，请核对端口与密码`, 'error');
    }
  } catch (err) {
    showToast(`连通性测试请求异常: ${err.message}`, 'error');
    tbody.innerHTML = `<tr><td colspan="6" style="text-align:center; padding:12px; color:var(--color-danger);">请求出错: ${escapeHtml(err.message)}</td></tr>`;
  } finally {
    btn.disabled = false;
    btnText.textContent = '重新测试';
  }
}

async function doBatchImport(onlyValid = false) {
  const text = document.getElementById('batch-import-text').value.trim();
  const namePrefix = document.getElementById('batch-import-name').value.trim();
  if (!text) {
    showToast('请粘贴 VPS 列表文本', 'error');
    return;
  }

  let payload = {};
  if (state.testedBatchItems && state.testedBatchItems.length > 0) {
    if (onlyValid) {
      const validItems = state.testedBatchItems.filter(i => i.success);
      if (validItems.length === 0) {
        showToast('没有测试成功的 VPS 可导入', 'warning');
        return;
      }
      payload.items = validItems;
    } else {
      payload.items = state.testedBatchItems;
    }
  } else {
    payload.text = text;
    payload.name_prefix = namePrefix;
  }

  try {
    const res = await fetch('/api/batch_import', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    const data = await res.json();
    if (data.success) {
      showToast(data.message || `成功导入 ${data.count} 台 VPS！`, 'success');
      closeModal('modal-batch-import');
      loadConfig();
    } else {
      showToast(`导入失败: ${data.message}`, 'error');
    }
  } catch (err) {
    showToast(`导入出错: ${err.message}`, 'error');
  }
}

async function uploadConfigFile(e) {
  const file = e.target.files[0];
  if (!file) return;

  const formData = new FormData();
  formData.append('file', file);

  try {
    const res = await fetch('/api/import', { method: 'POST', body: formData });
    const data = await res.json();
    if (data.success) {
      showToast(data.message, 'success');
      loadConfig();
    } else {
      showToast(`导入失败: ${data.message}`, 'error');
    }
  } catch (err) {
    showToast(`导入出错: ${err.message}`, 'error');
  } finally {
    e.target.value = '';
  }
}

// ------------------------------------------------------------------------------
// Real-time Terminal Log Viewer Engine
// ------------------------------------------------------------------------------
function clearTerminalLogs() {
  const linesContainer = document.getElementById('terminal-lines');
  if (linesContainer) linesContainer.innerHTML = '';
  const statusEl = document.getElementById('terminal-status-text');
  if (statusEl) statusEl.textContent = '控制台屏幕已清空';
}
window.clearTerminalLogs = clearTerminalLogs;

function updateTerminalTaskSelect(tasksList, activeId) {
  const sel = document.getElementById('terminal-task-select');
  if (!sel) return;
  if (!tasksList || tasksList.length === 0) {
    sel.style.display = 'none';
    return;
  }
  sel.innerHTML = '';
  tasksList.forEach(t => {
    const opt = document.createElement('option');
    opt.value = t.id;
    const statusIcon = t.status === 'success' ? '✅' : (t.status === 'error' ? '❌' : '⏳');
    const timeStr = t.created_at ? t.created_at.slice(11) : '';
    opt.textContent = `${statusIcon} ${t.server_name || t.type} (${timeStr})`;
    if (t.id === activeId) opt.selected = true;
    sel.appendChild(opt);
  });
  sel.style.display = 'inline-block';
}

async function switchTerminalTask(taskId) {
  if (!taskId) return;
  stopTerminalPolling();
  state.activeTaskId = taskId;
  document.getElementById('terminal-lines').innerHTML = '';
  document.getElementById('terminal-progress-bar').style.width = '15%';
  document.getElementById('terminal-status-text').textContent = '正在加载任务历史输出...';
  
  await pollTaskLogs();
  try {
    const res = await fetch(`/api/tasks/${taskId}`);
    const data = await res.json();
    if (data.success && data.data && data.data.status === 'running') {
      state.pollTimer = setInterval(pollTaskLogs, 1200);
    }
  } catch (e) {}
}
window.switchTerminalTask = switchTerminalTask;

function openTerminal(taskId, title = '任务控制台') {
  stopTerminalPolling();
  state.activeTaskId = taskId;
  document.getElementById('terminal-title').textContent = title;
  document.getElementById('terminal-step').textContent = '连接并执行中...';
  document.getElementById('terminal-step').className = 'badge badge-info';
  document.getElementById('terminal-lines').innerHTML = '';
  document.getElementById('terminal-progress-bar').style.width = '10%';
  document.getElementById('terminal-status-text').textContent = '正在实时接收远端输出流...';

  openModal('modal-terminal');

  // Sync recent tasks list in selector
  fetch('/api/tasks/recent?limit=200').then(r => r.json()).then(d => {
    if (d.success && d.tasks) {
      updateTerminalTaskSelect(d.tasks, taskId);
    }
  }).catch(() => {});

  pollTaskLogs();
  state.pollTimer = setInterval(pollTaskLogs, 1200);
}
window.openTerminal = openTerminal;

async function openTerminalModalDirect() {
  openModal('modal-terminal');

  if (state.activeTaskId) {
    return;
  }

  try {
    const res = await fetch('/api/tasks/recent?limit=200');
    const data = await res.json();
    if (data.success && data.tasks && data.tasks.length > 0) {
      updateTerminalTaskSelect(data.tasks, data.latest_id);
      if (data.latest_id) {
        switchTerminalTask(data.latest_id);
      }
    } else {
      document.getElementById('terminal-title').textContent = '实时任务控制台';
      document.getElementById('terminal-step').textContent = '控制台就绪';
      document.getElementById('terminal-step').className = 'badge badge-info';
      document.getElementById('terminal-server-name').textContent = '当前暂无运行中任务';
      document.getElementById('terminal-progress-bar').style.width = '100%';
      document.getElementById('terminal-status-text').textContent = '系统控制台已就绪，随时接收并显示后台任务运行日志';
      const lines = document.getElementById('terminal-lines');
      lines.innerHTML = `
        <div class="terminal-line log-info">[系统就绪] 实时任务控制台已处于待命状态。</div>
        <div class="terminal-line">[说明] 当您在界面中点击任意主机的【部署】、【测环境】、【巡检】、【重启】或【彻底卸载】时，详细的执行过程与返回结果将自动在此滚屏展示。</div>
      `;
    }
  } catch (err) {
    console.error('Failed to fetch recent tasks:', err);
  }
}
window.openTerminalModalDirect = openTerminalModalDirect;

function stopTerminalPolling() {
  if (state.pollTimer) {
    clearInterval(state.pollTimer);
    state.pollTimer = null;
  }
}

async function pollTaskLogs() {
  if (!state.activeTaskId) return;

  try {
    const res = await fetch(`/api/tasks/${state.activeTaskId}`);
    const data = await res.json();
    if (!data.success || !data.data) return;

    const task = data.data;
    document.getElementById('terminal-step').textContent = task.step || '执行中';
    document.getElementById('terminal-server-name').textContent = task.server_name || '';

    // Update Progress Bar
    const progress = Math.min(Math.max(task.progress || 10, 5), 100);
    document.getElementById('terminal-progress-bar').style.width = `${progress}%`;

    // Render Logs
    const linesContainer = document.getElementById('terminal-lines');
    const existingCount = linesContainer.children.length;
    const newLogs = task.logs || [];

    if (newLogs.length > existingCount) {
      for (let i = existingCount; i < newLogs.length; i++) {
        let rawLine = newLogs[i] || '';
        // 彻底过滤终端颜色转义符 (\x1b, [0m, [32m 等)
        const lineText = rawLine
          .replace(/\x1b\[[0-9;?]*[a-zA-Z]/g, '')
          .replace(/\uFFFD\[[0-9]+(;[0-9]+)*[a-zA-Z]/g, '')
          .replace(/\[[0-9]{1,2}(;[0-9]{1,2})*m/g, '')
          .replace(/\uFFFD/g, '');

        const lineDiv = document.createElement('div');
        lineDiv.className = 'terminal-line';

        if (lineText.includes('[OK]') || lineText.includes('[ OK ]') || lineText.includes('成功') || lineText.includes('完成') || lineText.includes('🎉') || lineText.includes('🟢')) {
          lineDiv.classList.add('log-ok');
        } else if (lineText.includes('[ERR]') || lineText.includes('错误') || lineText.includes('失败') || lineText.includes('❌') || lineText.includes('🔴')) {
          lineDiv.classList.add('log-err');
        } else if (lineText.includes('[WARN]') || lineText.includes('警告') || lineText.includes('⚠️') || lineText.includes('🟡')) {
          lineDiv.classList.add('log-warn');
        } else if (lineText.includes('[INFO]') || lineText.includes('发起') || lineText.includes('正在')) {
          lineDiv.classList.add('log-info');
        }

        lineDiv.textContent = lineText;
        linesContainer.appendChild(lineDiv);
      }

      // Auto-scroll
      const chk = document.getElementById('chk-autoscroll');
      if (chk && chk.checked) {
        const win = document.getElementById('terminal-window');
        win.scrollTop = win.scrollHeight;
      }
    }

    if (task.status === 'success') {
      document.getElementById('terminal-status-text').textContent = '✅ 任务执行成功已完成！';
      document.getElementById('terminal-progress-bar').style.width = '100%';
      document.getElementById('terminal-step').className = 'badge badge-success';
      stopTerminalPolling();
      loadConfig();
    } else if (task.status === 'error') {
      document.getElementById('terminal-status-text').textContent = `❌ 任务执行异常: ${task.error || '未知错误'}`;
      document.getElementById('terminal-step').className = 'badge badge-danger';
      stopTerminalPolling();
      loadConfig();
    }
  } catch (err) {
    console.error('Task poll error:', err);
  }
}

// ------------------------------------------------------------------------------
// Security: Change Admin Password Modal & 401 Interception
// ------------------------------------------------------------------------------
function openChangePasswordModal() {
  const form = document.getElementById('form-change-password');
  if (form) form.reset();
  openModal('modal-change-password');
  setTimeout(() => {
    const el = document.getElementById('pwd-old');
    if (el) el.focus();
  }, 100);
}
window.openChangePasswordModal = openChangePasswordModal;

async function submitChangePassword(e) {
  if (e) e.preventDefault();
  const oldPwd = document.getElementById('pwd-old').value.trim();
  const newPwd = document.getElementById('pwd-new').value.trim();
  const confirmPwd = document.getElementById('pwd-confirm').value.trim();

  if (!oldPwd) {
    showToast('请输入当前原密码', 'warning');
    return;
  }
  if (!newPwd || newPwd.length < 5) {
    showToast('新密码长度不能少于 5 位字符', 'warning');
    return;
  }
  if (newPwd !== confirmPwd) {
    showToast('两次输入的新密码不一致，请核对', 'warning');
    return;
  }

  const btn = document.getElementById('btn-submit-change-pwd');
  if (btn) {
    btn.disabled = true;
    btn.textContent = '正在保存修改...';
  }

  try {
    const res = await fetch('/api/auth/change_password', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ old_password: oldPwd, new_password: newPwd })
    });
    const data = await res.json();
    if (data.success) {
      showToast('管理员密码修改成功！安全 Session 已同步更新', 'success');
      closeModal('modal-change-password');
      if (document.getElementById('form-change-password')) {
        document.getElementById('form-change-password').reset();
      }
    } else {
      showToast(`密码修改失败: ${data.message}`, 'error');
    }
  } catch (err) {
    showToast(`网络请求异常: ${err.message}`, 'error');
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = '确认保存修改';
    }
  }
}
window.submitChangePassword = submitChangePassword;

// Global 401 Interceptor: Redirect to login if unauthenticated
(function() {
  const origFetch = window.fetch;
  window.fetch = async function(...args) {
    const res = await origFetch.apply(this, args);
    if (res && res.status === 401) {
      try {
        const cloned = res.clone();
        const data = await cloned.json();
          showToast('登录凭据已失效或未授权，即将跳转到登录入口...', 'warning');
          setTimeout(() => {
            const lp = ((state.config && state.config.global && state.config.global.login_path) || 'login').replace(/^\/+/, '');
            window.location.href = '/' + (lp || 'login');
          }, 800);
      } catch (e) {}
    }
    return res;
  };
})();



// ===== 国内探活 =====
async function cnCheckServer(serverId) {
  try {
    const res = await fetch(`/api/cn_check/${serverId}`, { method: 'POST' });
    const data = await res.json();
    if (data.success) {
      showToast(data.message || '已发起国内探活', 'info');
      if (data.task_id) openTerminal(data.task_id, '国内可达检测');
    } else {
      showToast(data.message || '发起失败', 'error');
    }
  } catch (e) {
    showToast('请求失败: ' + e.message, 'error');
  }
}

async function cnCheckAll(serverIds) {
  try {
    const body = (serverIds && serverIds.length) ? { server_ids: serverIds } : {};
    const res = await fetch('/api/cn_check_all', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body) });
    const data = await res.json();
    if (data.success) {
      showToast(data.message || '已发起批量国内探活', 'info');
      if (data.task_id) openTerminal(data.task_id, '批量国内可达检测');
    } else {
      showToast(data.message || '发起失败', 'error');
    }
  } catch (e) {
    showToast('请求失败: ' + e.message, 'error');
  }
}




// ===== 三网延迟探测（VPS → 成都电信/联通/移动）=====
async function ispPingOne(serverId) {
  try {
    const res = await fetch('/api/isp_ping/' + serverId, { method: 'POST' });
    const data = await res.json();
    if (data.success) {
      showToast('已发起三网延迟探测', 'info');
      if (data.task_id) {
        openTerminal(data.task_id, '三网延迟（VPS → 成都电信/联通/移动）');
        // 探测完成后刷新卡片（轮询任务状态）
        waitTaskThenRefresh(data.task_id);
      }
    } else {
      showToast(data.message || '发起失败', 'error');
    }
  } catch (e) {
    showToast('请求失败: ' + e.message, 'error');
  }
}

async function ispPingAll(serverIds) {
  try {
    const body = (serverIds && serverIds.length) ? { server_ids: serverIds } : {};
    const res = await fetch('/api/isp_ping_all', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body) });
    const data = await res.json();
    if (data.success) {
      showToast('已发起批量三网探测', 'info');
      if (data.task_id) {
        openTerminal(data.task_id, '三网延迟（VPS → 成都电信/联通/移动）');
        waitTaskThenRefresh(data.task_id);
      }
    } else {
      showToast(data.message || '发起失败', 'error');
    }
  } catch (e) {
    showToast('请求失败: ' + e.message, 'error');
  }
}

function waitTaskThenRefresh(taskId) {
  let n = 0;
  const timer = setInterval(async () => {
    n++;
    if (n > 40) { clearInterval(timer); return; }
    try {
      const res = await fetch('/api/tasks/' + taskId);
      const d = await res.json();
      const t = d.data || d;
      if (t.status === 'success' || t.status === 'failed' || t.status === 'error') {
        clearInterval(timer);
        if (typeof loadConfig === 'function') {
          await loadConfig();
          if (typeof renderServers === 'function') renderServers();
        }
      }
    } catch (e) {
      clearInterval(timer);
    }
  }, 3000);
}

// ===== 送中检测 =====
function openSendzhongModal(){
  if(typeof openModal==='function'){ openModal('modal-sendzhong'); }
  else { document.getElementById('modal-sendzhong').style.display='flex'; }
}
function renderSendzhongResults(results){
  const box=document.getElementById('sz-results');
  if(!box) return;
  if(!results || !results.length){ box.innerHTML='<div style="color:#8d97ad;font-size:13px;">无结果</div>'; return; }
  box.innerHTML=results.map(r=>{
    if(!r.success){
      return `<div class="sz-card"><div class="sz-head"><span class="sz-name">${escHtml(r.name||'')}</span><span class="sz-badge" style="color:#f87171;background:rgba(239,68,68,.12)">失败</span></div><div class="sz-meta">${escHtml(r.error||'未知错误')}</div></div>`;
    }
    const icons={safe:'✅',warn:'⚠️',danger:'🚫'};
    return `<div class="sz-card ${r.level}">
      <div class="sz-head">
        <div><span class="sz-name">${escHtml(r.name)}</span> <span class="sz-host">${escHtml(r.host)}</span></div>
        <span class="sz-badge ${r.level}">${icons[r.level]||''} ${escHtml(r.verdict)} (${r.hits}/${r.total||4})</span>
      </div>
      <div class="sz-meta">
        出口IP：<b>${escHtml(r.exit_ip||'?')}</b><br>
        🌐 Google：<b>${escHtml(r.google_url||'?')}</b> ${r.google_sent?'<span style="color:#f87171">← 送中</span>':''}<br>
        ▶️ YouTube：${r.youtube_sent?'<span style="color:#f87171">提示 Premium 地区不可用 ← 送中</span>':'<span style="color:#4ade80">正常</span>'}
      </div>
    </div>`;
  }).join('');
}
function escHtml(s){ return String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
async function runSendzhongCheck(all){
  const btn=document.getElementById('btn-sz-run');
  const st=document.getElementById('sz-status');
  const ids=(typeof getSelectedIds==='function')?getSelectedIds():[];
  if(!all && (!ids || ids.length===0)){ if(st) st.innerHTML='<span style="color:#fbbf24">请先勾选服务器，或点「检测全部」</span>'; return; }
  if(btn){ btn.disabled=true; btn.innerHTML='<span class="sz-spin"></span>提交中…'; }
  if(st) st.textContent='正在提交检测任务…';
  try{
    const res=await fetch('/api/sendzhong_check',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({server_ids: all?[]:ids})});
    const d=await res.json();
    if(!d.success){ if(st) st.textContent=d.message||'提交失败'; return; }
    if(st) st.textContent='任务已提交，正在打开控制台…';
    // 打开任务控制台实时看输出（和部署/巡检一致）
    if(typeof openTerminal==='function'){ openTerminal(d.task_id, '🎯 送中检测'); }
    closeModal('modal-sendzhong');
  }catch(e){
    if(st) st.textContent='请求失败：'+e;
  }finally{
    if(btn){ btn.disabled=false; btn.textContent='🚀 检测选中服务器'; }
  }
}


// ===== 一键装 WARP =====
async function warpDeploy(serverIds){
  const ids = (serverIds && serverIds.length) ? serverIds : (typeof getSelectedIds==='function'?getSelectedIds():[]);
  if(!ids || ids.length===0){ if(typeof showToast==='function') showToast('请先勾选服务器','error'); return; }
  if(!confirm('确定给选中的 '+ids.length+' 台 VPS 安装 WARP 分流？\n\n将：注册/复用 WARP 凭据 → 建 WARP 出站 → Google/YouTube/Gemini/AI 走 WARP，其余走原生 → 不影响 SSH/tailnet → 开机自启。\n不会卸载现有 sing-box 节点。')) return;
  try{
    const res=await fetch('/api/warp_deploy',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({server_ids:ids})});
    const d=await res.json();
    if(!d.success){ if(typeof showToast==='function') showToast(d.message||'提交失败','error'); return; }
    if(typeof showToast==='function') showToast('已提交 WARP 安装任务（'+d.count+' 台）','info');
    if(typeof openTerminal==='function') openTerminal(d.task_id, '🌐 安装WARP');
  }catch(e){ if(typeof showToast==='function') showToast('请求失败: '+e.message,'error'); }
}

// ===== 一键卸载 WARP =====
async function warpUninstall(serverIds){
  const ids = (serverIds && serverIds.length) ? serverIds : (typeof getSelectedIds==='function'?getSelectedIds():[]);
  if(!ids || ids.length===0){ if(typeof showToast==='function') showToast('请先勾选服务器','error'); return; }
  if(!confirm('确定卸载选中的 '+ids.length+' 台 VPS 的 WARP 分流？\n\n将：关闭 WARP 接口 → 清理策略路由 → 移除 sing-box 分流规则 → 删除配置 → 关闭开机自启。\n本机原生出口不受影响，不会卸载 sing-box 节点。')) return;
  try{
    const res=await fetch('/api/warp_uninstall',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({server_ids:ids})});
    const d=await res.json();
    if(!d.success){ if(typeof showToast==='function') showToast(d.message||'提交失败','error'); return; }
    if(typeof showToast==='function') showToast('已提交 WARP 卸载任务（'+d.count+' 台）','info');
    if(typeof openTerminal==='function') openTerminal(d.task_id, '🗑️ 卸载WARP');
  }catch(e){ if(typeof showToast==='function') showToast('请求失败: '+e.message,'error'); }
}
window.warpUninstall = warpUninstall;

window.warpDeploy = warpDeploy;
window.runSendzhongCheck = runSendzhongCheck;
window.cnCheckAll = cnCheckAll;

// ===== 实时节点链接预览与面板中转推送 =====
let _activeNodesData = null;

async function openServerNodesModal(serverId) {
  const s = (state.config.servers || []).find(x => String(x.id) === String(serverId));
  if (!s) return;
  document.getElementById('nodes-modal-server-id').value = serverId;
  document.getElementById('nodes-modal-server-name').textContent = s.name || s.host;
  document.getElementById('nodes-modal-meta').textContent = `${s.host} · 正在加载节点配置...`;
  _activeNodesData = null;
  openModal('modal-server-nodes');
  await refreshServerNodesModal(false);
}
window.openServerNodesModal = openServerNodesModal;

async function refreshServerNodesModal(forceRefresh = true) {
  const serverId = document.getElementById('nodes-modal-server-id')?.value;
  if (!serverId) return;
  const loadingEl = document.getElementById('nodes-modal-loading');
  const contentEl = document.getElementById('nodes-modal-content');
  if (loadingEl) loadingEl.style.display = 'block';
  if (contentEl) contentEl.style.opacity = '0.45';
  try {
    const url = `/api/server/nodes/${encodeURIComponent(serverId)}${forceRefresh ? '?refresh=1' : ''}`;
    const res = await fetch(url);
    const d = await res.json();
    if (!d.success) {
      showToast(d.message || '提取节点失败', 'error');
      document.getElementById('nodes-modal-meta').textContent = d.message || '提取失败';
      return;
    }
    _activeNodesData = d.data || {};
    renderServerNodesModal(_activeNodesData, d.cached);
    if (forceRefresh) showToast('✅ 已从 VPS 实时刷新节点链接', 'success');
  } catch (e) {
    showToast('拉取节点出错: ' + e.message, 'error');
  } finally {
    if (loadingEl) loadingEl.style.display = 'none';
    if (contentEl) contentEl.style.opacity = '1';
  }
}
window.refreshServerNodesModal = refreshServerNodesModal;

function renderServerNodesModal(data, isCached) {
  const mainNodes = data.main_nodes || [];
  const argoNodes = data.argo_nodes || [];
  const argo = data.argo || {};
  document.getElementById('nodes-argo-count').textContent = argoNodes.length;
  document.getElementById('nodes-main-count').textContent = mainNodes.length;
  const metaParts = [];
  if (argo.domain) metaParts.push(`Argo: ${argo.domain} (${argo.transport || 'xhttp'}${argo.xhttp_mode ? ' / ' + argo.xhttp_mode : ''})`);
  if (data.fetched_at) metaParts.push(`${isCached ? '缓存于' : '实时拉取于'} ${data.fetched_at}`);
  document.getElementById('nodes-modal-meta').textContent = metaParts.join(' · ') || '已加载节点';

  const mkRow = (uri) => {
    const hashIdx = uri.lastIndexOf('#');
    const tag = hashIdx > -1 ? decodeURIComponent(uri.slice(hashIdx + 1)) : uri.split('://')[0];
    const encoded = encodeURIComponent(uri).replace(/'/g, '%27');
    const encodedTagMsg = encodeURIComponent(`已复制 ${tag} 节点链接`).replace(/'/g, '%27');
    return `<div style="display:flex;align-items:center;gap:8px;padding:7px 10px;border-radius:8px;border:1px solid var(--border-subtle,rgba(255,255,255,.1));background:rgba(255,255,255,.02);">
      <span class="badge badge-info badge-sm" style="flex-shrink:0;">${escapeHtml(tag)}</span>
      <code style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:11.5px;color:var(--text-dim);">${escapeHtml(uri)}</code>
      <button class="btn btn-sm btn-secondary" style="flex-shrink:0;" onclick="copyToClipboard(decodeURIComponent('${encoded}'),decodeURIComponent('${encodedTagMsg}'))">复制</button>
    </div>`;
  };
  document.getElementById('nodes-argo-list').innerHTML = argoNodes.length
    ? argoNodes.map(mkRow).join('')
    : '<div style="font-size:12px;color:var(--text-dim);padding:4px 0;">未启用或暂无 Argo 隧道节点</div>';
  document.getElementById('nodes-main-list').innerHTML = mainNodes.length
    ? mainNodes.map(mkRow).join('')
    : '<div style="font-size:12px;color:var(--text-dim);padding:4px 0;">暂无直连主节点</div>';
  document.getElementById('nodes-mihomo-yaml').value = data.mihomo || '';
}

function copyAllServerNodeLinks() {
  if (!_activeNodesData) { showToast('请先等待节点加载完成', 'warning'); return; }
  const all = [...(_activeNodesData.argo_nodes || []), ...(_activeNodesData.main_nodes || [])];
  if (!all.length) { showToast('当前没有可复制的节点链接', 'warning'); return; }
  copyToClipboard(all.join('\n'), `已复制全部 ${all.length} 条节点链接`);
}
window.copyAllServerNodeLinks = copyAllServerNodeLinks;

function copyServerMihomoYaml() {
  const yaml = document.getElementById('nodes-mihomo-yaml')?.value || '';
  if (!yaml.trim()) { showToast('当前没有 Mihomo YAML 配置', 'warning'); return; }
  copyToClipboard(yaml, '已复制 Mihomo / Clash Meta YAML 配置');
}
window.copyServerMihomoYaml = copyServerMihomoYaml;

async function relayPushFromNodesModal() {
  const serverId = document.getElementById('nodes-modal-server-id')?.value;
  if (!serverId) return;
  const btn = document.getElementById('btn-relay-push-node');
  if (btn) { btn.disabled = true; btn.textContent = '⏳ 正在中转推送...'; }
  try {
    const res = await fetch(`/api/server/nodes/${encodeURIComponent(serverId)}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'relay_push' })
    });
    const d = await res.json();
    if (d.success) {
      showToast('✅ ' + (d.message || '面板中转推送成功'), 'success');
      if (d.data) { _activeNodesData = d.data; renderServerNodesModal(d.data, false); }
      loadConfig();
    } else {
      showToast('❌ ' + (d.message || '中转推送失败'), 'error');
    }
  } catch (e) {
    showToast('中转推送异常: ' + e.message, 'error');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '🚀 面板中转推送至订阅平台'; }
  }
}
window.relayPushFromNodesModal = relayPushFromNodesModal;

// ===== 三项目生态一键联动同步 (Komari 探针 + 集群健康状态 -> 订阅面板) =====
async function syncEcosystemToSubPanel() {
  showToast('🔗 正在同步 Komari 探针配置与集群健康状态至订阅管理面板...', 'info');
  try {
    const res = await fetch('/api/ecosystem/sync', { method: 'POST' });
    const d = await res.json();
    if (d.success) {
      showToast('✅ ' + (d.message || '生态联动同步完成'), 'success');
    } else {
      showToast('⚠️ ' + (d.message || '同步未完成'), 'warning');
    }
  } catch (e) {
    showToast('联动同步异常: ' + e.message, 'error');
  }
}
window.syncEcosystemToSubPanel = syncEcosystemToSubPanel;
