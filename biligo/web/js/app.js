// BiliGo Studio 4.0 应用主逻辑
import {
  $, $$, api, esc, icon, fmtClock, fmtDateTime, fmtRelative, fmtDuration, fmtBytes, fmtNumber,
  debounce, throttle, toast, openModal, closeTopModal, confirmDialog, copyText, connectEvents, cookieClass, colorHex,
} from './core.js';
import * as Charts from './charts.js';
import { LivePlayer } from './player.js';
import {
  PAGES, PAGE_MAP, overview, overviewStatsHtml, chatFeedHtml, recentSendsHtml, sendPage, libraryPage,
  libraryRowsHtml, workshopPage, workshopContentHtml, recordsPage, activeRecordsHtml, recordListHtml,
  downloadsPage, parseResultHtml, downloadsQueueHtml, subscriptionsHtml, emoticonsPage, emoContentHtml,
  settingsPage, accountsHtml, logsPage, logsHtml, singleResultsHtml, recordQnLabel, sendRuntimeCardHtml,
} from './pages.js';
import {
  openCookieModal, openQrModal, openFilePicker, openAccountModal, openEmojiPicker, openCommandPalette,
  openReplayModal, openNewTaskModal,
} from './modals.js';

const searchParams = new URLSearchParams(window.location.search);
const pageParam = searchParams.get('page');
const isMiniWindow = searchParams.has('mini');
const miniWindowToken = searchParams.get('w') || '';
const savedPage = pageParam || localStorage.getItem('biligo.page') || 'overview';

const app = {
  page: PAGE_MAP[savedPage] ? savedPage : 'overview',
  pagesMeta: PAGES,
  settings: {},
  tasks: [],
  active: null,
  accounts: [],
  downloads: [],
  subscriptions: [],
  records: [],
  recent_sends: [],
  logs: [],
  history: { taskId: '', items: [], status: '', live: false },
  lib: { taskId: '', items: [], path: '', error: '', dirty: false, loaded: false, search: '', selected: -1 },
  libDraft: { text: '', weight: 1 },
  novel: { taskId: '', info: null },
  workshop: { taskId: '', stats: null, rows: [] },
  emoticons: { taskId: '', data: null, pkgId: null },
  dl: { parse: null, url: '', quality: 'best', selectedPages: new Set(), accountId: '', subscribeLatest: false },
  logsUi: { filter: 'all', search: '', autoscroll: true },
  singleText: '',
  singleEmote: null,
  player: null,
  _refreshing: false,
  _refreshQueued: false,
  _pendingRender: false,
  _renderSeq: 0,
  _detecting: '',
  _lastBootstrapAt: 0,
  _refreshTimer: null,
  _recordsTimer: null,
  _downloadsTimer: null,
  _workshopTimer: null,
  _emoticonsTimer: null,
  _singlePendingTimer: null,
};

function task(id = null) {
  if (id) return app.tasks.find((t) => t.id === id) || null;
  return app.active || app.tasks[0] || null;
}

function isEditing() {
  const el = document.activeElement;
  if (!el) return false;
  const tag = el.tagName;
  if (!['INPUT', 'TEXTAREA', 'SELECT'].includes(tag)) return false;
  if (el.type === 'checkbox' || el.type === 'radio') return false;
  return !!el.closest('.content, .topbar, .modal');
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

// ============================================================================
// 初始化
// ============================================================================
async function boot() {
  if (isMiniWindow) {
    await initMini();
    return;
  }
  app.player = new LivePlayer(app);
  const ok = await refresh(false, true);
  if (!ok) {
    // 初始数据读取失败：保留启动页上的错误提示，避免进入空白界面
    renderBootError(lastRefreshError || '无法连接本地服务');
    return;
  }
  connectEvents(onEvent);
  startTick();
  bindGlobalEvents();
  $('#boot')?.classList.add('done');
  $('#app')?.classList.remove('hidden');
  await renderPage();
}

function renderBootError(message) {
  const bootEl = $('#boot');
  if (!bootEl) return;
  bootEl.classList.remove('done');
  bootEl.innerHTML = `<div class="boot-card"><div class="boot-title">BiliGo <span>Studio</span></div><div class="boot-sub" style="color:#ffb3c1;max-width:420px;text-align:center">${esc(message)}</div><div class="boot-sub">请检查本地服务或安全软件拦截后重试；也可以直接刷新页面。</div></div>`;
}

async function ping() {
  try {
    const qs = isMiniWindow ? `?mini=1${miniWindowToken ? `&w=${encodeURIComponent(miniWindowToken)}` : ''}` : '';
    await fetch(`/api/ping${qs}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
  } catch {}
}

// 模块一开始就发送心跳：即使初始化后续步骤较慢或出错，本地服务也能立刻知道页面已加载，
// 不会误判为“窗口没打开”而重新拉起/退出。
ping();
setInterval(ping, 2500);

let lastRefreshError = '';

async function refresh(render = false, initial = false) {
  if (app._refreshing) {
    app._refreshQueued = app._refreshQueued || render;
    return true;
  }
  app._refreshing = true;
  let success = true;
  const prevActiveId = app.active?.id;
  try {
    const data = await api('/api/bootstrap');
    app._lastBootstrapAt = Date.now();
    app.settings = data.settings || {};
    app.tasks = data.tasks || [];
    app.active = app.tasks.find((t) => t.id === data.active_task_id) || app.tasks[0] || null;
    app.accounts = data.accounts || [];
    app.downloads = data.downloads || [];
    app.subscriptions = data.subscriptions || [];
    app.records = data.records || [];
    app.recent_sends = data.recent_sends || [];
    if (initial || !app.logs.length) app.logs = data.logs || [];
    if (app.active) syncTaskRecording();
    const activeChanged = prevActiveId !== app.active?.id;
    if (activeChanged) onActiveChanged();
    renderShell();
    if (initial) {
      return true;
    }
    if (render || activeChanged) {
      await renderPage();
    } else {
      softUpdatePage();
    }
  } catch (err) {
    success = false;
    lastRefreshError = err.message || String(err);
    if (initial) {
      $('#boot').innerHTML = `<div class="boot-card"><div class="boot-title">无法连接本地服务</div><div class="boot-sub">${esc(err.message || String(err))}</div></div>`;
    }
    console.warn('refresh failed', err);
  } finally {
    app._refreshing = false;
    if (app._refreshQueued) {
      const queued = app._refreshQueued;
      app._refreshQueued = false;
      refresh(queued === true);
    }
  }
  return success;
}

function scheduleRefresh(render = false) {
  if (app._refreshTimer) return;
  app._refreshTimer = setTimeout(() => {
    app._refreshTimer = null;
    refresh(render);
  }, 140);
}

function syncTaskRecording() {
  const activeRecs = (app.records || []).filter((r) => ['recording', 'stopping'].includes(r.status));
  for (const t of app.tasks) {
    const rec = activeRecs.find((r) => r.task_id === t.id);
    if (rec) t.recording = rec;
    else if (t.recording && t.recording.status !== 'stopping') t.recording = null;
  }
  if (app.active) {
    const rec = activeRecs.find((r) => r.task_id === app.active.id);
    app.active.recording = rec || null;
  }
}

function onActiveChanged() {
  const id = app.active?.id || '';
  app.singleText = '';
  app.singleEmote = null;
  app.history = { taskId: id, items: [], status: '', live: false };
  if (app.lib.taskId !== id) {
    app.lib = { taskId: id, items: [], path: '', error: '', dirty: false, loaded: false, search: '', selected: -1 };
    app.libDraft = { text: '', weight: 1 };
  }
  if (app.novel.taskId !== id) app.novel = { taskId: id, info: null };
  if (app.workshop.taskId !== id) app.workshop = { taskId: id, stats: null, rows: [] };
  if (app.emoticons.taskId !== id) app.emoticons = { taskId: id, data: null, pkgId: null };
  if (app.player) app.player.teardown();
  if (app.player && app.active) app.player.ensureTask(app.active);
}

function softUpdatePage() {
  const t = task();
  if (!t) return;
  if (app.page === 'overview') {
    updateOverviewDynamic();
  } else if (app.page === 'send') {
    updateSingleCounter();
    const results = $('#singleResults');
    if (results) results.innerHTML = singleResultsHtml(app);
    const runtime = $('#sendRuntimeCard');
    if (runtime) runtime.outerHTML = sendRuntimeCardHtml(app);
  } else if (app.page === 'library') {
    updateLibSaveState();
  } else if (app.page === 'settings') {
    updateAccountsBox();
  } else if (app.page === 'records') {
    const activeBox = $('#activeRecords');
    if (activeBox) activeBox.innerHTML = activeRecordsHtml(app);
    const listBox = $('#recordList');
    if (listBox) listBox.innerHTML = recordListHtml(app);
  }
}

function isTaskLive(t) {
  return Number(t?.room_live_status) === 1;
}

// ============================================================================
// Shell：侧栏 / 任务列表 / 顶栏
// ============================================================================
function renderShell() {
  renderRail();
  renderTaskList();
  renderTopbar();
}

function renderRail() {
  const activeJobs = (app.downloads || []).filter((j) => ['queued', 'running'].includes(j.status)).length;
  const recording = (app.records || []).some((r) => ['recording', 'stopping'].includes(r.status));
  const nav = $('#railNav');
  if (!nav) return;
  nav.innerHTML = PAGES.map((p) => {
    let badge = '';
    if (p.id === 'downloads' && activeJobs) badge = `<span class="rail-badge">${activeJobs}</span>`;
    if (p.id === 'records' && recording) badge = '<span class="rail-badge" style="background:#ff5a7a">●</span>';
    return `<button class="rail-item ${app.page === p.id ? 'active' : ''}" data-action="nav" data-page="${p.id}" title="${esc(p.label)}">${icon(p.icon)}<span>${esc(p.label)}</span>${badge}</button>`;
  }).join('');
}

function renderTaskList() {
  const list = $('#taskList');
  if (!list) return;
  if (!app.tasks.length) {
    list.innerHTML = `<div class="empty-mini">还没有任务</div>`;
    return;
  }
  list.innerHTML = app.tasks.map((t) => {
    const ck = t.cookie_state || {};
    const ckCls = cookieClass(ck);
    const running = !!t.runtime?.running;
    const live = isTaskLive(t);
    const rec = t.recording;
    const hue = (function () {
      let h = 0;
      for (const ch of String(t.name || 'B')) h = (h * 31 + ch.codePointAt(0)) % 360;
      return h;
    })();
    const badges = [];
    if (ck.state !== 'empty') {
      const short = { valid: '已登录', unverified: '未验证', checking: '验证中', expired: '已失效', malformed: '格式错误', network_error: '验证失败' }[ck.state] || ck.label;
      badges.push(`<span class="tmini ${ckCls === 'valid' ? 'good' : ckCls === 'bad' ? 'bad' : ckCls === 'warn' ? 'warn' : ''}" title="${esc(ck.detail || ck.message || '')}">${esc(short)}</span>`);
    } else {
      badges.push('<span class="tmini">未填 Cookie</span>');
    }
    if (running) badges.push('<span class="tmini good run">发送中</span>');
    if (rec) badges.push('<span class="tmini rec">录制中</span>');
    if (t.auto_record) badges.push('<span class="tmini warn" title="监听开播并自动录播">自动录播</span>');
    else if (t.monitor) badges.push('<span class="tmini" title="监听开播">监听开播</span>');
    if (t.account_id) badges.push('<span class="tmini" title="使用账号库账号">账号库</span>');
    return `<div class="task-card ${app.active?.id === t.id ? 'active' : ''}" data-action="select-task" data-id="${t.id}">
      <div class="task-avatar" style="--hue:${hue}">${esc((t.name || 'B').slice(0, 1).toUpperCase())}</div>
      <div class="task-info">
        <div class="task-name"><span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(t.name || `直播间 ${t.room_id}`)}</span>${live ? '<span class="task-live-tag">直播中</span>' : ''}</div>
        <div class="task-sub">房间 ${t.room_id}${t.anchor_name ? ` · ${esc(t.anchor_name)}` : ''}</div>
        <div class="task-badges">${badges.join('')}</div>
      </div>
      <div class="task-card-actions">
        <button data-action="task-dup" data-id="${t.id}" title="复制任务">${icon('copy')}</button>
        <button data-action="task-del" data-id="${t.id}" title="删除任务">${icon('trash')}</button>
      </div>
    </div>`;
  }).join('');
  const runningCount = app.tasks.filter((t) => t.runtime?.running).length;
  const summary = $('#taskSummary');
  if (summary) summary.textContent = `${app.tasks.length} 个任务 · ${runningCount} 运行中`;
}

function renderTopbar() {
  const meta = PAGE_MAP[app.page] || PAGE_MAP.overview;
  const t = task();
  const titleEl = $('#pageTitle');
  const eyebrowEl = $('#pageEyebrow');
  if (titleEl) titleEl.textContent = meta.title;
  if (eyebrowEl) eyebrowEl.textContent = meta.eyebrow;
  document.title = `${meta.label} · ${t?.name || 'BiliGo'} — BiliGo Studio`;
  if (!t) return;
  const nameInput = $('#taskNameInput');
  if (nameInput && document.activeElement !== nameInput) nameInput.value = t.name || '';
  if (nameInput) nameInput.classList.remove('invalid');
  const live = isTaskLive(t);
  const running = !!t.runtime?.running;
  const dot = $('#liveDot');
  if (dot) {
    dot.className = `live-dot ${live ? 'on' : running ? 'run' : ''}`;
    dot.title = live ? '直播中' : running ? '发送中' : '未开播';
  }
  const metaEl = $('#taskMeta');
  if (metaEl) {
    const parts = [`房间 ${t.room_id}`];
    if (t.anchor_name) parts.push(t.anchor_name);
    parts.push(live ? (t.room_title ? `直播中 · ${t.room_title}` : '直播中') : '未开播');
    if (t.room_online) parts.push(`${fmtNumber(t.room_online)} 人气`);
    metaEl.textContent = parts.join(' · ');
  }
  const chip = $('#cookieChip');
  if (chip) {
    const st = t.cookie_state || {};
    const cls = cookieClass(st);
    chip.className = `cookie-chip ${cls}`;
    chip.title = st.detail || st.message || 'Cookie 状态';
    const textEl = chip.querySelector('.cookie-text');
    if (textEl) textEl.textContent = st.label || '未填写';
  }
  const detectBtn = $('#detectBtn');
  if (detectBtn) {
    const detecting = app._detecting === t.id;
    detectBtn.disabled = detecting || !t.cookie;
    detectBtn.classList.toggle('spin', detecting);
    detectBtn.title = t.cookie ? (detecting ? '正在检测…' : '检测直播间与权限') : '请先填写 Cookie';
  }
  const runBtn = $('#runBtn');
  if (runBtn) {
    if (running) {
      runBtn.className = 'btn danger';
      runBtn.innerHTML = `${icon('stop')}<span>停止发送</span>`;
    } else {
      runBtn.className = 'btn primary';
      runBtn.innerHTML = `${icon('play')}<span>启动发送</span>`;
    }
  }
}

// ============================================================================
// 页面渲染
// ============================================================================
async function renderPage() {
  const seq = ++app._renderSeq;
  const page = app.page;
  const t = task();
  if (!t) {
    $('#content').innerHTML = `<div class="card">${emptyStateHtml('alert', '没有可用任务', '点击左侧「+」新建任务')}</div>`;
    return;
  }
  // 先把播放器挪回 body，避免 content.innerHTML 重建时销毁 video
  if (app.player) {
    app.player.host.classList.add('hidden');
    if (app.player.host.parentElement !== document.body) document.body.appendChild(app.player.host);
  }
  try {
    if (['send', 'library'].includes(page)) {
      await ensureLibrary(t.id);
    }
    if (page === 'send' && t.source === 'novel') await loadNovelInfo(t.id);
    if (page === 'workshop') await loadWorkshop(t.id, true, false);
    if (page === 'emoticons') await loadEmoticons(t.id, false);
    if (page === 'overview') {
      await ensureLibrary(t.id);
      if (app.history.taskId !== t.id || !app.history.live) await startHistory(t);
      else await loadHistory(false);
    }
  } catch (err) {
    console.warn('page preload failed', err);
  }
  if (seq !== app._renderSeq) return;
  const content = $('#content');
  const keepScroll = app._lastPage === page && app._lastTaskId === t.id && content.childElementCount > 0;
  const prevScroll = content.scrollTop;
  let html = '';
  if (page === 'overview') html = overview(app);
  else if (page === 'send') html = sendPage(app);
  else if (page === 'library') html = libraryPage(app);
  else if (page === 'workshop') html = workshopPage(app);
  else if (page === 'records') html = recordsPage(app);
  else if (page === 'downloads') html = downloadsPage(app);
  else if (page === 'emoticons') html = emoticonsPage(app);
  else if (page === 'settings') html = settingsPage(app);
  else if (page === 'logs') html = logsPage(app);
  content.innerHTML = html;
  content.scrollTop = keepScroll ? prevScroll : 0;
  app._lastPage = page;
  app._lastTaskId = t.id;
  await afterRenderPage(page);
}

async function afterRenderPage(page) {
  const t = task();
  if (!t) return;
  if (page === 'overview') {
    const slot = $('#playerSlot');
    if (slot && app.player) {
      app.player.mount(slot);
      app.player.ensureTask(t);
    }
    app._chatRenderedCount = (app.history.items || []).length;
    updateChatDom(false);
    const input = $('#chatInput');
    if (input) input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        sendChat();
      }
    });
    // 若已连接直播但页面切换回来，隐藏占位保持状态
    if (app.player && (app.player.hls || app.player.video.currentSrc)) {
      app.player.host.classList.remove('hidden');
    }
  } else if (page === 'send') {
    bindSendPage();
  } else if (page === 'library') {
    bindLibraryPage();
  } else if (page === 'workshop') {
    drawWorkshopCharts();
  } else if (page === 'downloads') {
    bindDownloadsPage();
  } else if (page === 'logs') {
    bindLogsPage();
  } else if (page === 'settings') {
    // 输入事件走全局委托，无需额外绑定
  }
}

function emptyStateHtml(ic, title, sub) {
  return `<div class="empty-state"><div class="empty-ic">${icon(ic)}</div><div class="empty-title">${esc(title)}</div><div class="empty-sub">${esc(sub)}</div></div>`;
}

function updateEditingPage() {
  // 编辑中收到刷新时，只更新顶栏/侧栏及非输入区域
  if (app.page === 'overview') {
    updateOverviewDynamic();
  } else if (app.page === 'library') {
    updateLibSaveState();
  }
}

// ============================================================================
// 实时弹幕（工作台）
// ============================================================================
async function startHistory(t) {
  try {
    await api(`/api/tasks/${t.id}/history/start`, { method: 'POST' });
  } catch (err) {
    app.history = { taskId: t.id, items: [], status: err.message || '无法开始实时弹幕', live: false };
  }
  await loadHistory(false);
}

async function tryAutoHistory() {
  const t = task();
  if (!t || app.page !== 'overview') return;
  if (app.history.taskId !== t.id || !app.history.live) await startHistory(t);
}

async function loadHistory(animate = true) {
  const t = task();
  if (!t) return;
  try {
    const res = await api(`/api/tasks/${t.id}/history`);
    if (task()?.id !== t.id) return;
    const prevCount = app._chatRenderedCount || 0;
    const sameTask = app.history.taskId === t.id;
    app.history = { taskId: t.id, items: res.items || [], status: res.status || '', live: !!res.live };
    updateChatDom(animate, sameTask ? prevCount : 0);
    app._chatRenderedCount = (res.items || []).length;
  } catch (err) {
    // 忽略瞬时错误
  }
}

function updateChatDom(animate = false, prevCount = 0) {
  if (app.page !== 'overview') return;
  const feed = $('#chatFeed');
  if (!feed) return;
  const wasNearBottom = feed.scrollHeight - feed.scrollTop - feed.clientHeight < 90;
  const earlierCount = app._chatRenderedCount ?? prevCount;
  feed.innerHTML = chatFeedHtml(app);
  const items = app.history.items || [];
  const countEl = $('#chatCount');
  if (countEl) countEl.textContent = String(items.length);
  const statusEl = $('#chatStatus');
  if (statusEl) {
    const st = app.history.status || (app.history.live ? '实时滚动中' : '未连接');
    statusEl.textContent = st.includes('实时滚动中') ? st.replace(/^实时滚动中.*$/, '实时滚动中') : st;
    statusEl.title = st;
  }
  if (wasNearBottom || animate) feed.scrollTop = feed.scrollHeight;
  if (animate && app.player && items.length > earlierCount && items.length - earlierCount <= 15) {
    const fresh = items.slice(earlierCount);
    app.player.pushHistoryItems(fresh, true);
  }
}

// ============================================================================
// 工作台动态区域更新
// ============================================================================
function updateOverviewDynamic() {
  if (app.page !== 'overview') return;
  const statsEl = $('#overviewStats');
  if (statsEl) statsEl.innerHTML = overviewStatsHtml(app);
  const sendsEl = $('#recentSends');
  if (sendsEl) sendsEl.innerHTML = recentSendsHtml(app);
}

// ============================================================================
// 发送中心
// ============================================================================
async function ensureLibrary(taskId, force = false) {
  if (!force && app.lib.taskId === taskId && app.lib.loaded) return app.lib;
  if (app.lib.taskId !== taskId) {
    app.lib = { taskId, items: [], path: '', error: '', dirty: false, loaded: false, search: '', selected: -1 };
    app.libDraft = { text: '', weight: 1 };
  }
  try {
    const res = await api(`/api/tasks/${encodeURIComponent(taskId)}/library`);
    if (task()?.id !== taskId) return app.lib;
    app.lib = {
      taskId,
      items: res.items || [],
      path: res.path || '',
      error: res.error || '',
      dirty: !!res.dirty,
      loaded: true,
      search: app.lib.search || '',
      selected: app.lib.selected >= (res.items || []).length ? -1 : app.lib.selected,
    };
  } catch (err) {
    app.lib = { taskId, items: [], path: '', error: err.message, dirty: false, loaded: true, search: '', selected: -1 };
  }
  return app.lib;
}

async function loadNovelInfo(taskId) {
  try {
    const res = await api(`/api/tasks/${encodeURIComponent(taskId)}/novel`);
    app.novel = { taskId, info: res.novel || null };
  } catch (err) {
    app.novel = { taskId, info: { error: err.message } };
  }
}

function bindSendPage() {
  const ta = $('#singleText');
  if (ta) {
    ta.addEventListener('input', () => {
      app.singleText = ta.value;
      updateSingleCounter();
    });
    ta.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
        e.preventDefault();
        sendSingle();
      }
    });
  }
  const range = $('#intervalRange');
  const numberInput = document.querySelector('[data-task-number="interval_seconds"]');
  const big = $('#intervalBig');
  if (range) {
    const syncFromRange = () => {
      const value = Number(range.value);
      if (big) big.textContent = value;
      if (numberInput) numberInput.value = value;
      if (app.active) app.active.interval_seconds = value;
      scheduleIntervalPatch(value);
    };
    range.addEventListener('input', syncFromRange);
  }
  if (numberInput) {
    numberInput.addEventListener('input', () => {
      const value = Number(numberInput.value);
      if (Number.isFinite(value) && value >= 1 && value <= 600) {
        if (range) range.value = Math.min(300, value);
        if (big) big.textContent = value;
        if (app.active) app.active.interval_seconds = value;
        scheduleIntervalPatch(value);
      }
    });
  }
  const picker = $('#colorPicker');
  if (picker) {
    picker.addEventListener('input', () => {
      const hex = picker.value || '#ffffff';
      const value = parseInt(hex.slice(1), 16);
      const label = $('#colorHexLabel');
      if (label) label.textContent = hex;
      $$('.color-swatch').forEach((s) => s.classList.remove('active'));
      if (app.active) app.active.color = value;
      scheduleColorPatch(value);
    });
  }
  updateSingleCounter();
}

const scheduleIntervalPatch = debounce((value) => {
  patchTask({ interval_seconds: Number(value) }, { rerender: false });
}, 420);

const scheduleColorPatch = debounce((value) => {
  patchTask({ color: Number(value) }, { rerender: false });
}, 300);

function updateSingleCounter() {
  const emote = app.singleEmote;
  const len = (app.singleText || '').length + (emote ? emote.name.length + 2 : 0);
  const label = document.querySelector('#singleCount');
  const badge = $('#singleLenBadge');
  if (label) {
    label.textContent = `${len}/30`;
    label.className = `composer-count ${len > 30 ? 'over' : len > 20 ? 'warn' : ''}`;
  }
  if (badge) {
    badge.textContent = `${len}/30`;
    badge.className = `badge ${len > 30 ? 'red' : len > 20 ? 'amber' : 'outline'}`;
  }
  const btn = document.querySelector('[data-action="send-single"]');
  if (btn && app.active) btn.disabled = !!app.active.single_pending;
}

async function sendSingle() {
  const t = task();
  if (!t) return;
  const ta = $('#singleText');
  if (ta) app.singleText = ta.value;
  const text = (app.singleText || '').trim();
  const emote = app.singleEmote;
  if (!text && !emote) {
    toast('请输入弹幕内容或选择表情', 'warning');
    return;
  }
  if (emote && !emote.combinable && text) {
    toast('该表情只能单独发送，不能拼接文字', 'warning');
    return;
  }
  if (!emote && text.length > 30) {
    toast('弹幕最多 30 个字', 'warning');
    return;
  }
  try {
    const body = { text };
    if (emote) {
      body.emote = {
        unique: emote.unique,
        name: emote.name,
        emoji: emote.emoji || '',
        url: emote.url || '',
        perm: true,
        combinable: !!emote.combinable,
      };
    }
    await api(`/api/tasks/${t.id}/send`, { method: 'POST', body });
    app.singleText = '';
    app.singleEmote = null;
    toast('弹幕发送中…', 'info', 1500);
    renderPage();
  } catch (err) {
    toast(err.message || '发送失败', 'error');
  }
}

// ============================================================================
// 消息库
// ============================================================================
function bindLibraryPage() {
  const search = $('#libSearch');
  if (search) {
    search.addEventListener('input', () => {
      app.lib.search = search.value;
      const list = $('#libList');
      if (list) list.innerHTML = libraryRowsHtml(app);
      else if (app.page !== 'library') return;
      if (app.page !== 'library') {
        // 已离开页面则重绘
        renderPage();
      }
    });
  }
  const text = $('#libText');
  if (text) {
    text.addEventListener('input', () => {
      app.libDraft.text = text.value;
      const len = text.value.length;
      const counter = $('#libCount');
      if (counter) {
        counter.textContent = `${len}/30`;
        counter.className = `composer-count ${len > 30 ? 'over' : len > 20 ? 'warn' : ''}`;
      }
      const errEl = document.querySelector('[data-error-for="libText"]');
      if (errEl) {
        if (len > 30 && !(app.lib.items[app.lib.selected]?.is_emoticon)) {
          errEl.textContent = '超过 30 字上限，请缩短内容';
          errEl.classList.add('show');
          text.classList.add('invalid');
        } else {
          errEl.classList.remove('show');
          text.classList.remove('invalid');
        }
      }
    });
  }
  const weight = $('#libWeight');
  if (weight) {
    weight.addEventListener('input', () => {
      app.libDraft.weight = Math.max(0, parseInt(weight.value || '0', 10) || 0);
    });
  }
}

function updateLibSaveState() {
  const el = $('#libSaveState');
  if (!el) return;
  el.textContent = app.lib.error ? '加载失败' : app.lib.dirty ? '保存中…' : '已自动保存';
  el.className = `badge ${app.lib.error ? 'red' : app.lib.dirty ? 'amber' : 'green'}`;
}

async function postLibrary(taskId, items) {
  await api(`/api/tasks/${encodeURIComponent(taskId)}/library`, { method: 'POST', body: { items } });
}

function readLibEditor() {
  const textEl = $('#libText');
  const weightEl = $('#libWeight');
  if (textEl) app.libDraft.text = textEl.value;
  if (weightEl) app.libDraft.weight = Math.max(0, parseInt(weightEl.value || '0', 10) || 0);
}

async function saveLibEditor() {
  const t = task();
  if (!t) return;
  readLibEditor();
  const lib = app.lib;
  const existing = lib.selected >= 0 ? lib.items[lib.selected] : null;
  const rawText = (app.libDraft.text || '').trim();
  const weight = Math.max(0, Number(app.libDraft.weight) || 0);
  if (!existing?.is_emoticon && !rawText) {
    toast('请输入弹幕内容', 'warning');
    return;
  }
  if (!existing?.is_emoticon && rawText.length > 30) {
    toast('弹幕超过 30 字上限', 'warning');
    return;
  }
  const items = lib.items.map((item) => ({ ...item }));
  if (existing) {
    const target = items[lib.selected];
    target.msg = rawText;
    target.weight = weight;
  } else {
    items.push({ msg: rawText, weight });
  }
  try {
    await postLibrary(t.id, items);
    app.lib.selected = -1;
    app.libDraft = { text: '', weight: 1 };
    await ensureLibrary(t.id, true);
    toast(existing ? '弹幕已更新' : '已加入消息库', 'success', 1800);
    renderPage();
  } catch (err) {
    toast(err.message || '保存失败', 'error');
  }
}

async function deleteLibItem() {
  const t = task();
  if (!t) return;
  const idx = app.lib.selected;
  if (idx < 0 || idx >= app.lib.items.length) return;
  const item = app.lib.items[idx];
  const items = app.lib.items.filter((_, i) => i !== idx).map((it) => ({ ...it }));
  try {
    await postLibrary(t.id, items);
    app.lib.selected = -1;
    app.libDraft = { text: '', weight: 1 };
    await ensureLibrary(t.id, true);
    toast('已删除弹幕', 'success', 1600);
    renderPage();
  } catch (err) {
    toast(err.message || '删除失败', 'error');
  }
}

async function importLibrary() {
  const t = task();
  if (!t) return;
  const input = document.createElement('input');
  input.type = 'file';
  input.accept = '.json,application/json';
  input.addEventListener('change', async () => {
    const file = input.files?.[0];
    if (!file) return;
    try {
      const text = await file.text();
      const parsed = JSON.parse(text);
      const entries = Array.isArray(parsed) ? parsed : [parsed];
      if (!entries.length) throw new Error('JSON 里没有弹幕数据');
      const ok = await confirmDialog({
        title: '导入消息库',
        message: `读取到 ${entries.length} 条数据，合并到当前消息库（跳过内容完全相同的弹幕）？`,
        confirmText: '合并导入',
      });
      if (!ok) return;
      const existing = new Set(app.lib.items.map((i) => `${i.msg}|${i.emoticon_unique || ''}`));
      const merged = app.lib.items.map((i) => ({ ...i }));
      let added = 0;
      for (const entry of entries) {
        const msg = typeof entry === 'string' ? entry : String(entry?.msg || entry?.text || '');
        const weight = typeof entry === 'object' && entry ? Number(entry.weight ?? 1) : 1;
        const key = `${msg.trim()}|${entry?.emoticon_unique || ''}`;
        if (existing.has(key) || (!msg.trim() && !entry?.emoticon_unique)) continue;
        merged.push(typeof entry === 'object' ? { ...entry, msg: msg.trim(), weight } : { msg: msg.trim(), weight });
        existing.add(key);
        added += 1;
      }
      await postLibrary(t.id, merged);
      await ensureLibrary(t.id, true);
      toast(`已导入合并 ${added} 条弹幕`, 'success');
      renderPage();
    } catch (err) {
      toast(`导入失败：${err.message}`, 'error');
    }
  });
  input.click();
}

async function switchLibraryFile() {
  const t = task();
  if (!t) return;
  const path = await openFilePicker(app, { kind: 'json', title: '选择该任务使用的消息库（JSON）' });
  if (!path) return;
  if (path === t.messages_file) return;
  const ok = await patchTask({ messages_file: path }, { rerender: false });
  if (!ok) return;
  await ensureLibrary(t.id, true);
  toast('已切换当前任务的消息库文件', 'success', 1800);
  await renderPage();
}

async function cloneLibraryFile() {
  const t = task();
  if (!t) return;
  try {
    const res = await api(`/api/tasks/${encodeURIComponent(t.id)}/library/clone`, { method: 'POST', body: {} });
    if (res.task) Object.assign(t, res.task);
    await ensureLibrary(t.id, true);
    await refresh(false);
    await renderPage();
    const name = (res.path || '').split(/[\\/]/).pop();
    toast(`已创建独立消息库${name ? `：${name}` : ''}`, 'success', 2200);
  } catch (err) {
    toast(err.message || '创建独立消息库失败', 'error');
  }
}

// ============================================================================
// 弹幕工坊
// ============================================================================
async function loadWorkshop(taskId, force = false, updateUi = true) {
  if (!force && app.workshop.taskId === taskId && app.workshop.stats) return app.workshop;
  const sameTask = app.workshop.taskId === taskId;
  if (!sameTask) app.workshop = { taskId, stats: null, rows: [] };
  try {
    const [statsRes, rowsRes] = await Promise.all([
      api(`/api/tasks/${encodeURIComponent(taskId)}/workshop`),
      api(`/api/tasks/${encodeURIComponent(taskId)}/workshop/danmaku?limit=80`),
    ]);
    if (app.workshop.taskId !== taskId) app.workshop.taskId = taskId;
    app.workshop.stats = statsRes.stats;
    app.workshop.rows = rowsRes.items || [];
    if (updateUi && app.page === 'workshop' && task()?.id === taskId) {
      applyWorkshopContent();
    }
  } catch (err) {
    console.warn('workshop load failed', err);
  }
  return app.workshop;
}

function applyWorkshopContent() {
  const box = $('#workshopContent');
  if (!box) return;
  box.innerHTML = workshopContentHtml(app);
  drawWorkshopCharts();
  const collector = app.workshop.stats?.collector;
  if (collector && app.page === 'workshop') {
    const orb = document.querySelector('.workshop-hero .collector-orb');
    if (orb) orb.classList.toggle('on', !!collector.running);
    const status = $('#collectorStatus');
    if (status) {
      const totalArchived = collector.total_archived ?? app.workshop.stats?.total ?? 0;
      status.textContent = collector.running
        ? `每 3 秒抓取一次 · 本次已捕获 ${collector.captured || 0} 条 · 本地归档共 ${fmtNumber(totalArchived)} 条${collector.error ? ` · ${collector.error}` : ''}`
        : `本地归档共 ${fmtNumber(totalArchived)} 条 · 录制直播时会自动归档弹幕`;
    }
    const btn = document.querySelector('[data-action="toggle-collect"]');
    if (btn) {
      const manual = !!collector.manual;
      btn.className = `btn ${manual ? 'danger' : 'primary'}`;
      btn.innerHTML = `${icon(manual ? 'stop' : 'play')} ${manual ? '停止采集' : '开始采集弹幕'}`;
    }
  }
}

function drawWorkshopCharts() {
  const stats = app.workshop.stats;
  if (!stats) return;
  const canvas = $('#densityChart');
  if (canvas && stats.total) {
    Charts.renderAreaChart(canvas, stats.density?.buckets || []);
  }
  const cloud = $('#wordCloud');
  if (cloud && stats.total) {
    Charts.renderWordCloud(cloud, stats.words || []);
  }
}

const scheduleWorkshopReload = throttle(async () => {
  const t = task();
  if (!t || app.page !== 'workshop') return;
  await loadWorkshop(t.id, true, true);
}, 1200);

// ============================================================================
// 录播中心
// ============================================================================
async function loadRecords(updateDom = true) {
  try {
    const res = await api('/api/records');
    app.records = res.records || [];
    syncTaskRecording();
    renderTaskList();
    renderTopbar();
    if (updateDom) {
      if (app.page === 'records') {
        const activeBox = $('#activeRecords');
        if (activeBox) activeBox.innerHTML = activeRecordsHtml(app);
        const listBox = $('#recordList');
        if (listBox) listBox.innerHTML = recordListHtml(app);
        // 更新顶部录制按钮/说明
        const topCard = document.querySelector('.records-top');
        if (topCard) {
          // 页面轻量刷新：直接重新渲染整页（无输入框焦点时）
          if (!isEditing()) renderPage();
        }
      } else if (app.page === 'overview') {
        updateOverviewDynamic();
      }
    }
  } catch (err) {
    // 忽略
  }
}

const scheduleRecordsReload = (delay = 450) => {
  if (app._recordsTimer) return;
  app._recordsTimer = setTimeout(async () => {
    app._recordsTimer = null;
    await loadRecords(true);
  }, delay);
};

// ============================================================================
// 下载追更
// ============================================================================
async function loadDownloads(updateDom = true) {
  try {
    const res = await api('/api/downloads');
    app.downloads = res.downloads || [];
    if (updateDom) {
      if (app.page === 'downloads') {
        const list = $('#dlQueueList');
        if (list) list.innerHTML = downloadsQueueHtml(app);
        const count = $('#dlCount');
        if (count) count.textContent = `${app.downloads.length} 个任务`;
      } else if (app.page === 'overview') {
        updateOverviewDynamic();
      }
      renderRail();
    }
  } catch {}
}

const scheduleDownloadsReload = throttle(async () => {
  await loadDownloads(true);
}, 420);

function bindDownloadsPage() {
  const input = $('#dlUrl');
  if (input) {
    input.addEventListener('input', () => { app.dl.url = input.value; });
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        parseDownloadUrl();
      }
    });
  }
  const account = $('#dlAccount');
  if (account) account.addEventListener('change', () => { app.dl.accountId = account.value; });
  const latest = $('#dlSubLatest');
  if (latest) latest.addEventListener('change', () => { app.dl.subscribeLatest = latest.checked; });
}

function updateParsePanel() {
  const box = $('#dlParseResult');
  if (!box) return;
  box.innerHTML = parseResultHtml(app);
  const account = $('#dlAccount');
  if (account) account.addEventListener('change', () => { app.dl.accountId = account.value; });
  const latest = $('#dlSubLatest');
  if (latest) latest.addEventListener('change', () => { app.dl.subscribeLatest = latest.checked; });
}

async function parseDownloadUrl() {
  const input = $('#dlUrl');
  if (input) app.dl.url = input.value;
  const url = (app.dl.url || '').trim();
  if (!url) {
    toast('请输入视频链接、BV 号或合集链接', 'warning');
    return;
  }
  try {
    const res = await api('/api/video/parse', { method: 'POST', body: { url } });
    app.dl.parse = res;
    app.dl.url = url;
    const pages = res.pages || [];
    app.dl.selectedPages = new Set(pages.length > 1 ? [pages[0].index] : pages.map((p) => p.index));
    if (res.kind === 'season') app.dl.selectedPages = new Set();
    updateParsePanel();
    const result = $('#dlParseResult');
    if (result) result.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  } catch (err) {
    toast(err.message || '解析失败', 'error');
  }
}

async function startDownloadFromParse() {
  const parsed = app.dl.parse;
  if (!parsed) return;
  if (parsed.kind === 'season') {
    toast('这是合集链接，请点击「订阅合集追更」', 'warning');
    return;
  }
  const pages = [...app.dl.selectedPages];
  if (!pages.length) {
    toast('请至少选择一个分 P', 'warning');
    return;
  }
  try {
    const res = await api('/api/downloads', {
      method: 'POST',
      body: {
        payload: parsed,
        quality: app.dl.quality || 'best',
        pages,
        account_id: app.dl.accountId || '',
      },
    });
    toast(`已加入下载队列（${(res.jobs || []).length} 个任务）`, 'success');
    await loadDownloads(true);
  } catch (err) {
    toast(err.message || '加入下载队列失败', 'error');
  }
}

async function subscribeSeason(mid, seasonId) {
  try {
    const res = await api('/api/subscriptions', {
      method: 'POST',
      body: {
        kind: 'season',
        mid: Number(mid),
        season_id: Number(seasonId),
        quality: app.dl.quality || 'best',
        account_id: app.dl.accountId || '',
        download_latest: !!app.dl.subscribeLatest,
      },
    });
    toast(`已订阅合集：${res.subscription?.title || seasonId}`, 'success');
    await refresh(false);
    updateSubscriptionsBox();
  } catch (err) {
    toast(err.message || '订阅失败', 'error');
  }
}

function updateSubscriptionsBox() {
  const box = $('#subList');
  if (box) box.innerHTML = subscriptionsHtml(app);
}

// ============================================================================
// 表情库
// ============================================================================
async function loadEmoticons(taskId, force = false) {
  if (!force && app.emoticons.taskId === taskId && app.emoticons.data) return app.emoticons.data;
  if (app.emoticons.taskId !== taskId) app.emoticons = { taskId, data: null, pkgId: null };
  try {
    const res = await api(`/api/tasks/${encodeURIComponent(taskId)}/emoticons`);
    app.emoticons.data = res;
    const statusEl = $('#emoStatus');
    if (statusEl && app.page === 'emoticons') statusEl.textContent = res.status || '';
    if (app.page === 'emoticons' && task()?.id === taskId) updateEmoContent();
  } catch (err) {
    app.emoticons.data = { loading: false, loaded: false, packages: [], status: err.message };
  }
  return app.emoticons.data;
}

function updateEmoContent() {
  const box = $('#emoContent');
  if (box && app.page === 'emoticons') box.innerHTML = emoContentHtml(app);
  const statusEl = $('#emoStatus');
  if (statusEl && app.emoticons.data?.status) statusEl.textContent = app.emoticons.data.status;
}

const scheduleEmoticonsReload = throttle(async () => {
  const t = task();
  if (!t || app.page !== 'emoticons') return;
  await loadEmoticons(t.id, true);
}, 600);

async function fetchEmoticons(force = false) {
  const t = task();
  if (!t) return;
  try {
    await api(`/api/tasks/${t.id}/emoticons/fetch`, { method: 'POST', body: { force } });
    toast('正在拉取表情列表并缓存图片…', 'info', 2200);
    const deadline = Date.now() + 45000;
    while (Date.now() < deadline) {
      await sleep(1100);
      const data = await loadEmoticons(t.id, true);
      if (!data?.loading) break;
    }
    if (app.page === 'emoticons') {
      updateEmoContent();
      const statusEl = $('#emoStatus');
      if (statusEl && app.emoticons.data?.status) statusEl.textContent = app.emoticons.data.status;
    }
  } catch (err) {
    toast(err.message || '拉取表情失败', 'error');
  }
}

// ============================================================================
// 账号 / 设置
// ============================================================================
function updateAccountsBox() {
  const box = $('#accountList');
  if (box && app.page === 'settings') box.innerHTML = accountsHtml(app);
}

function markSettingError(field, message) {
  const el = document.querySelector(`.setting-error[data-error-for="${field}"]`);
  if (el) {
    el.textContent = message || '';
    el.classList.toggle('show', !!message);
  }
  const input = document.querySelector(`[data-setting-number="${field}"], [data-setting-text="${field}"]`);
  if (input) input.classList.toggle('invalid', !!message);
}

// ============================================================================
// 日志
// ============================================================================
function renderLogsList() {
  if (app.page !== 'logs') return;
  const term = $('#logsTerminal');
  if (!term) return;
  const nearBottom = term.scrollHeight - term.scrollTop - term.clientHeight < 80;
  term.innerHTML = logsHtml(app);
  const count = $('#logCount');
  if (count) count.textContent = `${app.logs.length} 条`;
  if (app.logsUi.autoscroll !== false && nearBottom) term.scrollTop = term.scrollHeight;
}

const scheduleLogsRender = throttle(renderLogsList, 180);

function bindLogsPage() {
  const search = $('#logSearch');
  if (search) {
    search.addEventListener('input', () => {
      app.logsUi.search = search.value;
      renderLogsList();
    });
  }
  const auto = $('#logAutoscroll');
  if (auto) {
    auto.addEventListener('change', () => {
      app.logsUi.autoscroll = auto.checked;
      if (auto.checked) {
        const term = $('#logsTerminal');
        if (term) term.scrollTop = term.scrollHeight;
      }
    });
  }
  const term = $('#logsTerminal');
  if (term && app.logsUi.autoscroll !== false) term.scrollTop = term.scrollHeight;
}

// ============================================================================
// SSE 事件
// ============================================================================
function onEvent(event, payload) {
  if (event === 'hello') return;
  if (event === 'log') {
    app.logs.push(payload);
    if (app.logs.length > 1200) app.logs.splice(0, app.logs.length - 1200);
    if (app.page === 'logs') scheduleLogsRender();
    return;
  }
  if (event === 'toast') {
    toast(payload.message || '', payload.level || 'info');
    return;
  }
  if (event === 'recording_changed') {
    scheduleRecordsReload(700);
    return;
  }
  if (event === 'records_changed') {
    scheduleRecordsReload(80);
    return;
  }
  if (event === 'download_changed' || event === 'downloads_changed') {
    scheduleDownloadsReload();
    return;
  }
  if (event === 'subscriptions_changed') {
    api('/api/subscriptions').then((res) => {
      app.subscriptions = res.subscriptions || [];
      updateSubscriptionsBox();
    }).catch(() => {});
    return;
  }
  if (event === 'workshop_changed' || event === 'collector_changed') {
    if (app.page === 'workshop') scheduleWorkshopReload();
    return;
  }
  if (event === 'emoticon_progress' || event === 'emoticons_changed') {
    if (app.page === 'emoticons') scheduleEmoticonsReload();
    return;
  }
  if (event === 'history_changed') {
    if (app.page === 'overview' && app.history.taskId === task()?.id) loadHistory(true);
    return;
  }
  if (event === 'detect_state') {
    if (payload.state === 'checking') {
      app._detecting = payload.task_id;
      renderTopbar();
    } else {
      app._detecting = '';
      if (payload.state === 'error') toast(payload.message || '检测失败', 'error');
      refresh(false);
    }
    return;
  }
  if (event === 'detected') {
    refresh(false);
    return;
  }
  if (event === 'single_pending') {
    const t = task(payload.task_id);
    if (t) t.single_pending = !!payload.pending;
    if (app.page === 'send') updateSingleCounter();
    return;
  }
  if (event === 'single_result') {
    const level = payload.ok ? 'success' : 'error';
    toast(payload.ok ? `发送成功：${payload.text || ''}` : `发送失败：${payload.message || payload.text || ''}`, level);
    refresh(false);
    return;
  }
  if (event === 'send_log_changed') {
    // 使用轻量刷新更新最近发送
    api('/api/bootstrap').then((data) => {
      app.recent_sends = data.recent_sends || [];
      const t = task();
      if (t) {
        const updated = (data.tasks || []).find((x) => x.id === t.id);
        if (updated) Object.assign(t, updated);
      }
      updateOverviewDynamic();
      if (app.page === 'send') {
        const box = $('#singleResults');
        if (box) box.innerHTML = singleResultsHtml(app);
      }
    }).catch(() => {});
    return;
  }
  if (event === 'library_saved') {
    if (app.lib.taskId === payload.task_id) {
      app.lib.dirty = false;
      updateLibSaveState();
    }
    return;
  }
  if (event === 'library_changed') {
    if (app.lib.taskId === payload.task_id) {
      app.lib.dirty = true;
      updateLibSaveState();
    }
    return;
  }
  if (event === 'runner_error') {
    toast(payload.message || '发送任务异常停止', 'error');
    refresh(false);
    return;
  }
  if (['tasks_changed', 'task_selected', 'task_changed', 'cookie_changed', 'runtime_changed', 'accounts_changed', 'settings_changed', 'monitor_changed', 'permissions'].includes(event)) {
    scheduleRefresh(false);
    return;
  }
}

// ============================================================================
// 任务操作
// ============================================================================
async function selectTask(id) {
  if (!id || app.active?.id === id) return;
  try {
    await api('/api/tasks', { method: 'POST', body: { action: 'select', task_id: id } });
    await refresh(true);
  } catch (err) {
    toast(err.message || '切换任务失败', 'error');
  }
}

async function addTask() {
  openNewTaskModal(app);
}

async function duplicateTask(id) {
  try {
    await api('/api/tasks', { method: 'POST', body: { action: 'duplicate', task_id: id } });
    toast('已复制任务', 'success', 1800);
    await refresh(true);
  } catch (err) {
    toast(err.message, 'error');
  }
}

async function deleteTask(id) {
  const t = task(id);
  if (!t) return;
  const ok = await confirmDialog({
    title: '删除任务',
    message: `确定删除任务「${t.name}」吗？该任务正在运行的发送与录制会先停止，消息文件本身不会被删除。`,
    confirmText: '删除任务',
    danger: true,
  });
  if (!ok) return;
  try {
    await api('/api/tasks', { method: 'POST', body: { action: 'delete', task_id: id } });
    toast('任务已删除', 'success', 1800);
    await refresh(true);
  } catch (err) {
    toast(err.message, 'error');
  }
}

async function toggleRun() {
  const t = task();
  if (!t) return;
  try {
    if (t.runtime?.running) {
      await api(`/api/tasks/${t.id}/stop`, { method: 'POST' });
      toast('正在停止发送…', 'info', 1600);
    } else {
      await api(`/api/tasks/${t.id}/start`, { method: 'POST' });
      toast('任务已启动', 'success', 1800);
    }
    await refresh(false);
  } catch (err) {
    toast(err.message || '操作失败', 'error');
  }
}

async function detectTask() {
  const t = task();
  if (!t) return;
  if (!t.cookie) {
    toast('检测直播间需要先填写 Cookie', 'warning');
    openCookieModal(app);
    return;
  }
  try {
    app._detecting = t.id;
    renderTopbar();
    await api(`/api/tasks/${t.id}/detect`, { method: 'POST' });
  } catch (err) {
    app._detecting = '';
    renderTopbar();
    toast(err.message || '检测失败', 'error');
  }
}

async function patchTask(patch, options = {}) {
  const { rerender = true } = options;
  const t = task();
  if (!t) return false;
  try {
    const res = await api(`/api/tasks/${t.id}`, { method: 'PATCH', body: { patch } });
    if (res.task) Object.assign(t, res.task);
    clearTaskFieldErrors(patch);
    if (rerender) await refresh(true);
    else await refresh(false);
    return true;
  } catch (err) {
    const errors = err.errors || {};
    for (const [field, message] of Object.entries(errors)) markTaskFieldError(field, message);
    toast(Object.values(errors)[0] || err.message || '保存失败', 'error');
    return false;
  }
}

function clearTaskFieldErrors(patch) {
  for (const field of Object.keys(patch)) markTaskFieldError(field, '');
}

function markTaskFieldError(field, message) {
  const els = $$(`[data-error-for="${field}"]`);
  for (const el of els) {
    el.textContent = message || '';
    el.classList.toggle('show', !!message);
  }
  const inputs = $$(`[data-task-number="${field}"], [data-task-select="${field}"]`);
  for (const input of inputs) input.classList.toggle('invalid', !!message);
  if (field === 'name') $('#taskNameInput')?.classList.toggle('invalid', !!message);
}

const patchTaskNameDebounced = debounce(async () => {
  const input = $('#taskNameInput');
  if (!input) return;
  const value = input.value.trim();
  const t = task();
  if (!t || value === t.name) return;
  try {
    const res = await api(`/api/tasks/${t.id}`, { method: 'PATCH', body: { patch: { name: value } } });
    if (res.task) Object.assign(t, res.task);
    input.classList.remove('invalid');
    renderTaskList();
    document.title = `${PAGE_MAP[app.page]?.label || 'BiliGo'} · ${t.name} — BiliGo Studio`;
  } catch (err) {
    input.classList.add('invalid');
    toast((err.errors && err.errors.name) || err.message || '任务名无效', 'error');
  }
}, 420);

// ============================================================================
// 录制 / 下载 / 表情 操作
// ============================================================================
async function toggleRecord() {
  const t = task();
  if (!t) return;
  try {
    if (t.recording) {
      const rec = t.recording;
      await api(`/api/records/${rec.id}/stop`, { method: 'POST' });
      toast('正在停止录制并封装分段…', 'info', 2000);
    } else {
      await api(`/api/tasks/${t.id}/record/start`, { method: 'POST' });
      toast('已开始录制当前直播', 'success');
    }
    await loadRecords(true);
    await refresh(false);
  } catch (err) {
    toast(err.message || '录播操作失败', 'error');
  }
}

async function stopRecord(recId) {
  try {
    await api(`/api/records/${recId}/stop`, { method: 'POST' });
    toast('正在停止录制并封装分段…', 'info', 2000);
    scheduleRecordsReload(300);
  } catch (err) {
    toast(err.message || '停止录制失败', 'error');
  }
}

async function openSystemTarget(payload) {
  try {
    await api('/api/system/open', { method: 'POST', body: payload });
  } catch (err) {
    if (err.status === 403 && err.data?.path) {
      copyText(err.data.path, '受限目录无法自动打开，路径已复制');
      toast('当前程序运行在受限目录，Windows 不允许启动资源管理器；路径已复制，可手动粘贴到地址栏打开，或把软件解压到桌面后再使用', 'warn', 5600);
      return;
    }
    toast(err.message || '无法打开路径', 'error');
  }
}

function overlayUrlForActive() {
  const t = task();
  return `${window.location.origin}/overlay?task=${encodeURIComponent(t?.id || '')}`;
}

function copyOverlay() {
  copyText(overlayUrlForActive(), 'OBS 叠加层地址已复制');
}

async function openMini() {
  try {
    await api('/api/system/mini', { method: 'POST' });
  } catch (err) {
    toast(err.message || '打开迷你窗口失败', 'error');
  }
}

// ============================================================================
// 全局事件
// ============================================================================
function bindGlobalEvents() {
  document.addEventListener('click', onGlobalClick);
  document.addEventListener('input', onGlobalInput);
  document.addEventListener('change', onGlobalChange);
  document.addEventListener('focusout', () => {
    setTimeout(() => {
      if (app._pendingRender && !isEditing()) {
        app._pendingRender = false;
        renderPage();
      }
    }, 120);
  });
  document.addEventListener('keydown', (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
      event.preventDefault();
      openCommandPalette(app);
      return;
    }
    if (event.key === 'Escape') {
      if ($('#paletteRoot').childElementCount) return;
      if (closeTopModal()) return;
    }
  });
}

async function onGlobalClick(event) {
  if (event.target.closest('#modalRoot, #paletteRoot')) return;
  if (event.target.closest('#playerHost')) return;
  const el = event.target.closest('[data-action]');
  if (!el) return;
  const action = el.dataset.action;
  const t = task();

  const stop = () => { event.preventDefault(); event.stopPropagation(); };

  // 导航
  if (action === 'nav') {
    stop();
    await go(el.dataset.page);
    return;
  }
  switch (action) {
    case 'go-overview':
      stop(); await go('overview'); return;
    case 'goto-send':
      stop(); await go('send'); return;
    case 'goto-library':
      stop(); await go('library'); return;
    case 'goto-workshop':
      stop(); await go('workshop'); return;
    case 'goto-records':
      stop(); await go('records'); return;
    case 'goto-downloads':
      stop(); await go('downloads'); return;
    case 'open-command':
      stop(); openCommandPalette(app); return;
    case 'open-mini':
      stop(); await openMini(); return;
    case 'open-mini-obs':
      stop(); copyOverlay(); return;
    case 'copy-overlay':
      stop(); copyOverlay(); return;
    case 'preview-overlay':
      stop(); window.open(overlayUrlForActive(), '_blank'); return;
    case 'task-add':
      stop(); await addTask(); return;
    case 'task-dup':
      stop(); await duplicateTask(el.dataset.id); return;
    case 'task-del':
      stop(); await deleteTask(el.dataset.id); return;
    case 'select-task':
      if (event.target.closest('.task-card-actions')) return;
      stop(); await selectTask(el.dataset.id); return;
    case 'start-all': {
      stop();
      try {
        const res = await api('/api/tasks', { method: 'POST', body: { action: 'start_all' } });
        toast(`已启动 ${res.started} 个任务`, 'success');
        await refresh(false);
      } catch (err) { toast(err.message, 'error'); }
      return;
    }
    case 'stop-all':
      stop();
      try {
        await api('/api/tasks', { method: 'POST', body: { action: 'stop_all' } });
        toast('正在停止全部任务…', 'info');
        await refresh(false);
      } catch (err) { toast(err.message, 'error'); }
      return;
    case 'toggle-run':
      stop(); await toggleRun(); return;
    case 'detect':
      stop(); await detectTask(); return;
    case 'open-room':
      stop();
      window.open(`https://live.bilibili.com/${t?.room_id || ''}`, '_blank');
      return;
    case 'open-cookie':
      stop(); openCookieModal(app); return;

    // 发送中心
    case 'set-source':
      stop(); await patchTask({ source: el.dataset.value }); return;
    case 'set-mode':
      stop(); await patchTask({ mode: el.dataset.value }, { rerender: false }); renderPage(); return;
    case 'set-danmaku-mode':
      stop(); await patchTask({ danmaku_mode: Number(el.dataset.value) }); return;
    case 'set-color':
      stop(); await patchTask({ color: Number(el.dataset.value) }); return;
    case 'set-fontsize':
      stop(); await patchTask({ fontsize: Number(el.dataset.value) }); return;
    case 'reload-library':
      stop(); await ensureLibrary(t.id, true); toast('消息库已重新载入', 'success', 1600); await renderPage(); return;
    case 'pick-novel': {
      stop();
      const path = await openFilePicker(app, { kind: 'novel', title: '选择小说文件（说书人）' });
      if (path) {
        await patchTask({ novel_path: path });
        await loadNovelInfo(t.id);
        await renderPage();
      }
      return;
    }
    case 'reset-novel':
      stop(); await patchTask({ novel_index: 0 }); await loadNovelInfo(t.id); await renderPage(); return;
    case 'clear-single-emote':
      stop(); app.singleEmote = null; await renderPage(); return;
    case 'open-emoji-picker':
      stop(); openEmojiPicker(app); return;
    case 'send-single':
      stop(); await sendSingle(); return;

    // 消息库
    case 'lib-new':
      stop(); readLibEditor(); app.lib.selected = -1; app.libDraft = { text: '', weight: 1 }; await renderPage(); return;
    case 'lib-select':
      stop();
      app.lib.selected = Number(el.dataset.index);
      {
        const item = app.lib.items[app.lib.selected];
        app.libDraft = { text: item?.msg || '', weight: item?.weight ?? 1 };
      }
      await renderPage(); return;
    case 'lib-weight-dec':
    case 'lib-weight-inc': {
      stop();
      const input = $('#libWeight');
      if (!input) return;
      const delta = action === 'lib-weight-inc' ? 1 : -1;
      const value = Math.max(0, (parseInt(input.value || '0', 10) || 0) + delta);
      input.value = String(value);
      app.libDraft.weight = value;
      return;
    }
    case 'lib-save':
      stop(); await saveLibEditor(); return;
    case 'lib-delete':
      stop(); await deleteLibItem(); return;
    case 'lib-reload':
      stop(); await ensureLibrary(t.id, true); toast('消息库已刷新', 'success', 1500); await renderPage(); return;
    case 'lib-import':
      stop(); await importLibrary(); return;
    case 'lib-switch':
      stop(); await switchLibraryFile(); return;
    case 'lib-clone':
      stop(); await cloneLibraryFile(); return;

    // 工作台 / 工坊
    case 'chat-send':
      stop(); await sendChat(); return;
    case 'toggle-collect': {
      stop();
      try {
        if (app.workshop.stats?.collector?.manual) {
          await api(`/api/tasks/${t.id}/collect/stop`, { method: 'POST' });
          toast('已停止采集弹幕', 'info');
        } else {
          await api(`/api/tasks/${t.id}/collect/start`, { method: 'POST' });
          toast('已开始采集弹幕，每 3 秒抓取一次', 'success');
        }
        await refresh(false);
        await loadWorkshop(t.id, true, true);
        if (app.page === 'workshop') await renderPage();
      } catch (err) { toast(err.message || '采集操作失败', 'error'); }
      return;
    }
    case 'workshop-refresh':
      stop(); await loadWorkshop(t.id, true, true); toast('弹幕统计已刷新', 'success', 1400); return;
    case 'workshop-clear': {
      stop();
      const ok = await confirmDialog({ title: '清空弹幕归档', message: '确定清空当前直播间在本地的全部弹幕归档吗？此操作不会影响正在进行的录制与消息库。', confirmText: '清空归档', danger: true });
      if (!ok) return;
      try {
        await api(`/api/tasks/${t.id}/workshop/clear`, { method: 'POST' });
        await loadWorkshop(t.id, true, true);
        await renderPage();
      } catch (err) { toast(err.message, 'error'); }
      return;
    }
    case 'workshop-words-to-lib': {
      stop();
      const words = (app.workshop.stats?.words || []).slice(0, 20).map((w) => w.text);
      if (!words.length) return;
      try {
        const res = await api(`/api/tasks/${t.id}/workshop/to_library`, { method: 'POST', body: { texts: words } });
        toast(`已加入 ${res.added} 条高频词到消息库`, res.added ? 'success' : 'info');
        if (res.added) await ensureLibrary(t.id, true);
      } catch (err) { toast(err.message, 'error'); }
      return;
    }
    case 'highlight-to-lib': {
      stop();
      const start = Number(el.dataset.start);
      const end = Number(el.dataset.end);
      const hl = (app.workshop.stats?.highlights || []).find((h) => Math.abs(h.start - start) < 0.01);
      const texts = hl?.samples || [];
      if (!texts.length) return;
      try {
        const res = await api(`/api/tasks/${t.id}/workshop/to_library`, { method: 'POST', body: { texts } });
        toast(`已加入 ${res.added} 条高能弹幕到消息库`, res.added ? 'success' : 'info');
        if (res.added) await ensureLibrary(t.id, true);
      } catch (err) { toast(err.message, 'error'); }
      return;
    }

    // 录播
    case 'toggle-record':
      stop(); await toggleRecord(); return;
    case 'start-record':
      stop();
      try {
        await api(`/api/tasks/${t.id}/record/start`, { method: 'POST' });
        toast('已开始录制当前直播', 'success');
        await loadRecords(true);
        await refresh(false);
      } catch (err) { toast(err.message || '录制启动失败', 'error'); }
      return;
    case 'stop-record':
      stop(); await stopRecord(el.dataset.id); return;
    case 'records-refresh':
      stop(); await loadRecords(true); toast('录制列表已刷新', 'success', 1400); return;
    case 'open-replay':
      stop(); openReplayModal(app, el.dataset.id); return;
    case 'open-target':
      stop(); await openSystemTarget({ target: el.dataset.target }); return;
    case 'open-path':
      stop(); await openSystemTarget({ path: el.dataset.path }); return;

    // 下载追更
    case 'dl-parse':
      stop(); await parseDownloadUrl(); return;
    case 'dl-clear-parse':
      stop(); app.dl.parse = null; await renderPage(); return;
    case 'dl-quality':
      stop(); app.dl.quality = el.dataset.value; updateParsePanel(); return;
    case 'dl-pages-all':
      stop();
      app.dl.selectedPages = new Set((app.dl.parse?.pages || []).map((p) => p.index));
      updateParsePanel(); return;
    case 'dl-pages-none':
      stop(); app.dl.selectedPages = new Set(); updateParsePanel(); return;
    case 'dl-start':
      stop(); await startDownloadFromParse(); return;
    case 'dl-subscribe-season':
      stop(); await subscribeSeason(el.dataset.mid, el.dataset.sid); return;
    case 'dl-cancel':
      stop();
      try {
        await api(`/api/downloads/${el.dataset.id}/cancel`, { method: 'POST' });
        toast('正在取消下载…', 'info', 1600);
        await loadDownloads(true);
      } catch (err) { toast(err.message, 'error'); }
      return;
    case 'dl-remove':
      stop();
      try {
        await api(`/api/downloads/${el.dataset.id}`, { method: 'DELETE' });
        await loadDownloads(true);
      } catch (err) { toast(err.message, 'error'); }
      return;
    case 'sub-check': {
      stop();
      try {
        const res = await api(`/api/subscriptions/${el.dataset.id}/check`, { method: 'POST' });
        toast(res.result?.message || '检查完成', res.result?.ok ? 'success' : 'error');
        await refresh(false);
        updateSubscriptionsBox();
      } catch (err) { toast(err.message, 'error'); }
      return;
    }
    case 'sub-check-all': {
      stop();
      try {
        const res = await api('/api/subscriptions/check_all', { method: 'POST' });
        const totalNew = (res.results || []).reduce((sum, r) => sum + (r.new || 0), 0);
        toast(totalNew ? `检查完成，发现 ${totalNew} 个更新` : '检查完成，暂无更新', 'success');
        await refresh(false);
        updateSubscriptionsBox();
      } catch (err) { toast(err.message, 'error'); }
      return;
    }
    case 'sub-delete': {
      stop();
      const ok = await confirmDialog({ title: '删除订阅', message: '删除后不会再自动检查该合集/视频的更新，已下载的文件不受影响。', confirmText: '删除订阅', danger: true });
      if (!ok) return;
      try {
        await api(`/api/subscriptions/${el.dataset.id}`, { method: 'DELETE' });
        await refresh(false);
        updateSubscriptionsBox();
        toast('订阅已删除', 'success', 1600);
      } catch (err) { toast(err.message, 'error'); }
      return;
    }

    // 表情库
    case 'emo-fetch':
      stop(); await fetchEmoticons(el.dataset.force === '1'); return;
    case 'emo-pkg':
      stop(); app.emoticons.pkgId = Number(el.dataset.id); updateEmoContent(); return;
    case 'emo-export':
      stop();
      try {
        const res = await api(`/api/tasks/${t.id}/emoticons/export`, { method: 'POST', body: { pkg_id: Number(el.dataset.id) } });
        toast(res.message || '已导出表情包', 'success');
      } catch (err) { toast(err.message, 'error'); }
      return;
    case 'emo-add': {
      stop();
      try {
        const res = await api(`/api/tasks/${t.id}/emoticons/add`, { method: 'POST', body: { unique: el.dataset.unique } });
        toast(res.message || '已加入消息库', 'success');
        await ensureLibrary(t.id, true);
      } catch (err) { toast(err.message, 'error'); }
      return;
    }
    case 'emo-send': {
      stop();
      const pkgId = app.emoticons.pkgId;
      const packages = app.emoticons.data?.packages || [];
      const pkg = packages.find((p) => p.pkg_id === pkgId) || packages[0];
      const emo = pkg?.emoticons?.find((e) => e.unique === el.dataset.unique);
      if (!emo) return;
      try {
        await api(`/api/tasks/${t.id}/send`, {
          method: 'POST',
          body: { text: '', emote: { unique: emo.unique, name: emo.name, emoji: emo.emoji || '', url: emo.url || '', perm: true, combinable: !!emo.combinable } },
        });
        toast(`正在发送表情：${emo.name}`, 'info', 1800);
      } catch (err) { toast(err.message, 'error'); }
      return;
    }

    // 账号设置
    case 'account-add':
      stop(); openAccountModal(app); return;
    case 'account-add-qr':
      stop(); openQrModal(app, { name: '' }); return;
    case 'account-verify': {
      stop();
      try {
        await api(`/api/accounts/${el.dataset.id}/verify`, { method: 'POST' });
        toast('已发起账号验证', 'info', 1600);
      } catch (err) { toast(err.message, 'error'); }
      return;
    }
    case 'account-qr':
      stop(); openQrModal(app, { accountId: el.dataset.id }); return;
    case 'account-edit':
      stop(); openAccountModal(app, el.dataset.id); return;
    case 'account-delete': {
      stop();
      const ok = await confirmDialog({ title: '删除账号', message: '删除后绑定该账号的任务会保留当前 Cookie，但不再跟随账号库更新。', confirmText: '删除账号', danger: true });
      if (!ok) return;
      try {
        await api(`/api/accounts/${el.dataset.id}`, { method: 'DELETE' });
        await refresh(false);
        updateAccountsBox();
        toast('账号已删除', 'success', 1600);
      } catch (err) { toast(err.message, 'error'); }
      return;
    }

    // 日志
    case 'log-filter':
      stop(); app.logsUi.filter = el.dataset.value; await renderPage(); return;
    case 'logs-clear-view':
      stop(); app.logs = []; renderLogsList(); return;

    default:
      break;
  }
}

async function go(page) {
  if (!PAGE_MAP[page]) return;
  if (app.page === page) {
    await renderPage();
    return;
  }
  if (app.player) app.player.unmountToBody();
  app.page = page;
  localStorage.setItem('biligo.page', page);
  app._pendingRender = false;
  renderShell();
  await renderPage();
  const content = $('#content');
  if (content) content.scrollTop = 0;
}

async function sendChat() {
  const t = task();
  if (!t) return;
  const input = $('#chatInput');
  const text = (input?.value || '').trim();
  if (!text) return;
  try {
    await api(`/api/tasks/${t.id}/send`, { method: 'POST', body: { text } });
    if (input) input.value = '';
  } catch (err) {
    toast(err.message || '发送失败', 'error');
  }
}

function onGlobalInput(event) {
  const el = event.target;
  if (!(el instanceof HTMLElement)) return;
  if (el.id === 'taskNameInput') {
    el.classList.remove('invalid');
    patchTaskNameDebounced();
    return;
  }
  if (el.id === 'libSearch') {
    // 由 bindLibraryPage 处理
    return;
  }
}

async function onGlobalChange(event) {
  const el = event.target;
  if (!(el instanceof HTMLElement)) return;
  if (el.dataset.taskField) {
    const field = el.dataset.taskField;
    const value = el.type === 'checkbox' ? el.checked : el.value;
    if (field === 'auto_record' && value) {
      const monitor = document.querySelector('[data-task-field="monitor"]');
      if (monitor) monitor.checked = true;
    }
    if (field === 'monitor' && !value) {
      const auto = document.querySelector('[data-task-field="auto_record"]');
      if (auto) auto.checked = false;
    }
    await patchTask({ [field]: value }, { rerender: false });
    return;
  }
  if (el.dataset.taskSelect) {
    const field = el.dataset.taskSelect;
    let value = el.value;
    if (field === 'record_qn') value = Number(value);
    await patchTask({ [field]: value }, { rerender: false });
    return;
  }
  if (el.dataset.taskNumber) {
    const field = el.dataset.taskNumber;
    const value = Number(el.value);
    if (field === 'room_id') {
      if (!Number.isFinite(value) || value <= 0) {
        markTaskFieldError('room_id', '请输入有效的正整数直播间号');
        return;
      }
      await patchTask({ room_id: value }, { rerender: true });
      return;
    }
    clearTaskFieldErrors({ [field]: value });
    await patchTask({ [field]: value }, { rerender: false });
    return;
  }
  if (el.dataset.settingToggle) {
    try {
      await api('/api/settings', { method: 'PATCH', body: { patch: { [el.dataset.settingToggle]: el.checked } } });
      toast(el.checked ? '已开启保存 Cookie' : '已关闭保存 Cookie，写盘时会剔除 Cookie', 'success', 2000);
      await refresh(false);
    } catch (err) { toast(err.message, 'error'); }
    return;
  }
  if (el.dataset.settingNumber) {
    const field = el.dataset.settingNumber;
    const value = Number(el.value);
    markSettingError(field, '');
    try {
      await api('/api/settings', { method: 'PATCH', body: { patch: { [field]: value } } });
      await refresh(false);
    } catch (err) {
      const msg = (err.errors && err.errors[field]) || err.message || '保存失败';
      markSettingError(field, msg);
      toast(msg, 'error');
    }
    return;
  }
  if (el.dataset.settingText) {
    const field = el.dataset.settingText;
    markSettingError(field, '');
    try {
      await api('/api/settings', { method: 'PATCH', body: { patch: { [field]: el.value } } });
      toast('已更新设置', 'success', 1500);
      await refresh(false);
    } catch (err) {
      const msg = (err.errors && err.errors[field]) || err.message || '保存失败';
      markSettingError(field, msg);
      toast(msg, 'error');
    }
    return;
  }
  if (el.dataset.dlPage) {
    const index = Number(el.dataset.dlPage);
    if (el.checked) app.dl.selectedPages.add(index);
    else app.dl.selectedPages.delete(index);
    updateParsePanel();
    return;
  }
  if (el.dataset.subToggle) {
    try {
      await api(`/api/subscriptions/${el.dataset.subToggle}/toggle`, { method: 'POST', body: { enabled: el.checked } });
      await refresh(false);
      updateSubscriptionsBox();
    } catch (err) { toast(err.message, 'error'); }
    return;
  }
  if (el.id === 'logAutoscroll') {
    app.logsUi.autoscroll = el.checked;
    if (el.checked) {
      const term = $('#logsTerminal');
      if (term) term.scrollTop = term.scrollHeight;
    }
  }
}

// ============================================================================
// 1 秒计时器（录制时长等）
// ============================================================================
function startTick() {
  setInterval(() => {
    const now = Date.now() / 1000;
    for (const el of $$('[data-elapsed]')) {
      const since = Number(el.dataset.elapsed);
      if (!Number.isFinite(since)) continue;
      el.textContent = fmtDuration(Math.max(0, now - since));
    }
  }, 1000);
}

// ============================================================================
// 迷你窗口
// ============================================================================
async function initMini() {
  document.body.classList.add('mini-mode');
  $('#boot')?.classList.add('done');
  $('#app')?.remove();
  $('#playerHost')?.remove();
  const shell = document.createElement('div');
  shell.className = 'mini-shell';
  shell.innerHTML = `
    <div class="mini-head">
      <div class="mini-logo">${icon('sparkles')}</div>
      <select class="mini-task-select" id="miniTaskSelect" aria-label="切换任务"></select>
      <span class="mini-status" id="miniStatus"></span>
    </div>
    <div class="mini-meta" id="miniMeta">BiliGo 迷你控制窗</div>
    <div class="mini-body" id="miniBody" style="display:none"></div>
    <div class="mini-main" id="miniMain" style="display:none">
      <div class="mini-row">
        <button class="btn primary" id="miniRunBtn" data-mini-action="toggle-run"></button>
        <button class="btn ghost" id="miniRecBtn" data-mini-action="toggle-record"></button>
        <button class="btn ghost" data-mini-action="detect" title="检测直播间">${icon('live')}</button>
      </div>
      <div class="mini-row">
        <input class="input" id="miniText" maxlength="30" placeholder="单条速发…" />
        <button class="btn primary" data-mini-action="send">${icon('send')} 发送</button>
      </div>
    </div>
    <div class="mini-toast" id="miniToast">就绪</div>`;
  document.body.appendChild(shell);

  const sel = shell.querySelector('#miniTaskSelect');
  const statusEl = shell.querySelector('#miniStatus');
  const metaEl = shell.querySelector('#miniMeta');
  const bodyEl = shell.querySelector('#miniBody');
  const mainEl = shell.querySelector('#miniMain');
  const runBtn = shell.querySelector('#miniRunBtn');
  const recBtn = shell.querySelector('#miniRecBtn');
  const toastEl = shell.querySelector('#miniToast');
  const inputEl = shell.querySelector('#miniText');

  let state = null;
  let busy = false;
  let loadError = '';
  let lastMessage = '就绪';
  let optionsSig = '';
  let initialized = false;

  const currentTask = () => {
    if (!state) return null;
    const tasks = state.tasks || [];
    return tasks.find((x) => x.id === state.active_task_id) || tasks[0] || null;
  };

  // 只更新文字/状态，不重建下拉框和输入框：
  // 避免 1.8 秒轮询把正在展开的原生下拉菜单销毁（表现为“下拉框自动消失”），也不会打断输入。
  const render = () => {
    toastEl.textContent = lastMessage;
    if (!state) {
      sel.innerHTML = '<option value="">BiliGo 迷你控制窗</option>';
      sel.disabled = true;
      optionsSig = '';
      statusEl.innerHTML = '';
      metaEl.textContent = loadError ? '' : '正在连接本地服务…';
      mainEl.style.display = 'none';
      bodyEl.style.display = 'flex';
      bodyEl.innerHTML = loadError
        ? `<div class="mini-body-msg">连接失败：${esc(loadError)}</div><button class="btn primary" data-mini-action="retry">${icon('refresh')} 重试连接</button>`
        : '<div class="mini-body-msg">正在连接本地服务…</div>';
      return;
    }
    const tasks = state.tasks || [];
    const t = currentTask();
    if (!t) {
      sel.innerHTML = '<option value="">暂无任务</option>';
      sel.disabled = true;
      optionsSig = '';
      statusEl.innerHTML = '';
      metaEl.textContent = '';
      mainEl.style.display = 'none';
      bodyEl.style.display = 'flex';
      bodyEl.innerHTML = '<div class="mini-body-msg">还没有任务，请回到主窗口新建任务</div>';
      return;
    }
    // 任务列表变化才重建 option；下拉框展开（保持焦点）时一定不动它
    const sig = JSON.stringify(tasks.map((x) => [x.id, x.name, x.room_id, x.id === t.id]));
    if (sig !== optionsSig && document.activeElement !== sel) {
      optionsSig = sig;
      sel.innerHTML = tasks.map((x) => `<option value="${esc(x.id)}">${esc(x.name)} · 房间 ${x.room_id}</option>`).join('');
      sel.value = t.id;
    }
    sel.disabled = tasks.length <= 1;
    const running = !!t.runtime?.running;
    const live = Number(t.room_live_status) === 1;
    const stat = t.cookie_state?.label || '未填写';
    statusEl.innerHTML = `<span class="live-dot ${live ? 'on' : running ? 'run' : ''}"></span>${running ? '发送中' : live ? '直播中' : '待命'}`;
    metaEl.textContent = `${stat} · 房间 ${t.room_id}${t.anchor_name ? ` · ${t.anchor_name}` : ''}${t.recording ? ' · 录制中' : ''}`;
    runBtn.className = `btn ${running ? 'danger' : 'primary'}`;
    runBtn.style.flex = '1';
    runBtn.innerHTML = `${icon(running ? 'stop' : 'play')} ${running ? '停止发送' : '启动发送'}`;
    recBtn.className = 'btn ghost';
    recBtn.innerHTML = `${icon('record')} ${t.recording ? '停止录制' : '录制'}`;
    bodyEl.style.display = 'none';
    mainEl.style.display = 'flex';
  };

  const miniSend = async (taskId, text) => {
    if (!text.trim()) return;
    try {
      await api(`/api/tasks/${taskId}/send`, { method: 'POST', body: { text: text.trim() } });
      inputEl.value = '';
      lastMessage = `已发送：${text.trim()}`;
      render();
    } catch (err) {
      lastMessage = err.message || '发送失败';
      render();
    }
  };

  const load = async () => {
    if (busy) return;
    busy = true;
    try {
      const res = await api('/api/bootstrap');
      state = res;
      loadError = '';
      render();
    } catch (err) {
      loadError = err.message || '无法连接本地服务';
      lastMessage = loadError;
      render();
    } finally {
      busy = false;
    }
  };

  sel.addEventListener('change', async (event) => {
    const taskId = event.target.value;
    if (!taskId) return;
    try {
      await api('/api/tasks', { method: 'POST', body: { action: 'select', task_id: taskId } });
      lastMessage = '已切换任务';
      await load();
      sel.blur();
    } catch (err) {
      lastMessage = err.message || '切换任务失败';
      render();
    }
  });
  inputEl.addEventListener('keydown', async (event) => {
    if (event.key !== 'Enter') return;
    event.preventDefault();
    const t = currentTask();
    if (t) await miniSend(t.id, inputEl.value);
  });

  shell.addEventListener('click', async (event) => {
    const btn = event.target.closest('[data-mini-action]');
    if (!btn) return;
    if (btn.dataset.miniAction === 'retry') {
      loadError = '';
      render();
      await load();
      return;
    }
    const t = currentTask();
    if (!t) return;
    const action = btn.dataset.miniAction;
    try {
      if (action === 'toggle-run') {
        const running = !!t.runtime?.running;
        await api(`/api/tasks/${t.id}/${running ? 'stop' : 'start'}`, { method: 'POST' });
        lastMessage = running ? '正在停止…' : '已启动';
      } else if (action === 'toggle-record') {
        if (t.recording) {
          await api(`/api/records/${t.recording.id}/stop`, { method: 'POST' });
          lastMessage = '正在停止录制…';
        } else {
          await api(`/api/tasks/${t.id}/record/start`, { method: 'POST' });
          lastMessage = '已开始录制';
        }
      } else if (action === 'detect') {
        await api(`/api/tasks/${t.id}/detect`, { method: 'POST' });
        lastMessage = '正在检测直播间…';
      } else if (action === 'send') {
        await miniSend(t.id, inputEl.value);
        return;
      }
      await load();
    } catch (err) {
      lastMessage = err.message || '操作失败';
      render();
    }
  });

  render();
  await load();
  setInterval(load, 1800);
}

// 把内部方法暴露给弹窗 / 命令面板
Object.assign(app, {
  refresh, renderPage, task, toggleRun, detect: detectTask, toggleRecord, openMini, copyOverlay, selectTask, go,
});

// 启动
boot().catch((err) => {
  console.error(err);
  const msg = err.message || String(err);
  if (document.body.classList.contains('mini-mode')) {
    let shell = document.querySelector('.mini-shell');
    if (!shell) {
      shell = document.createElement('div');
      shell.className = 'mini-shell';
      document.body.appendChild(shell);
    }
    shell.innerHTML = `<div class="mini-head"><div class="mini-logo">${icon('sparkles')}</div><div class="mini-meta">BiliGo 迷你控制窗</div></div><div class="mini-body"><div class="mini-body-msg">启动失败：${esc(msg)}</div></div>`;
    return;
  }
  const bootEl = $('#boot');
  if (bootEl) {
    bootEl.innerHTML = `<div class="boot-card"><div class="boot-title">BiliGo 启动失败</div><div class="boot-sub">${esc(msg)}</div></div>`;
  }
});
