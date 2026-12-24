// BiliGo 4 前端基础工具：API、SSE、Toast、Modal、格式化、图标。
export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

export function esc(value) {
  return String(value ?? '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

export function icon(name, cls = '') {
  return `<svg class="icon ${cls}" aria-hidden="true"><use href="#i-${name}"></use></svg>`;
}

export function debounce(fn, ms = 300) {
  let timer = null;
  const wrapped = (...args) => {
    if (timer) clearTimeout(timer);
    timer = setTimeout(() => {
      timer = null;
      fn(...args);
    }, ms);
  };
  wrapped.cancel = () => {
    if (timer) clearTimeout(timer);
    timer = null;
  };
  wrapped.flush = (...args) => {
    if (timer) clearTimeout(timer);
    timer = null;
    fn(...args);
  };
  return wrapped;
}

export function throttle(fn, ms = 200) {
  let last = 0;
  let timer = null;
  let pendingArgs = null;
  return (...args) => {
    const now = Date.now();
    const remaining = ms - (now - last);
    if (remaining <= 0) {
      if (timer) {
        clearTimeout(timer);
        timer = null;
      }
      last = now;
      fn(...args);
    } else {
      pendingArgs = args;
      if (!timer) {
        timer = setTimeout(() => {
          timer = null;
          last = Date.now();
          fn(...pendingArgs);
        }, remaining);
      }
    }
  };
}

export class ApiError extends Error {
  constructor(message, data, status) {
    super(message);
    this.name = 'ApiError';
    this.data = data || {};
    this.errors = (data && data.errors) || {};
    this.status = status || 0;
  }
}

export async function api(path, options = {}) {
  const { method = 'GET', body, timeout = 60000 } = options;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeout);
  let response;
  try {
    response = await fetch(path, {
      method,
      headers: body !== undefined ? { 'Content-Type': 'application/json' } : undefined,
      body: body !== undefined ? JSON.stringify(body) : undefined,
      signal: controller.signal,
    });
  } catch (err) {
    clearTimeout(timer);
    if (err.name === 'AbortError') throw new ApiError('请求超时，请稍后重试');
    throw new ApiError('无法连接本地服务，程序可能已退出');
  }
  clearTimeout(timer);
  let data = null;
  const text = await response.text();
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = null;
  }
  if (!response.ok || (data && data.ok === false)) {
    throw new ApiError((data && (data.error || '请求失败')) || `请求失败（HTTP ${response.status}）`, data, response.status);
  }
  return data;
}

// ------------------------------------------------------------------ 格式化
export function pad2(n) {
  return String(n).padStart(2, '0');
}

export function fmtClock(ts, withSeconds = false) {
  if (!ts) return '—';
  const d = new Date(ts * 1000);
  return withSeconds
    ? `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`
    : `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}

export function fmtDateTime(ts) {
  if (!ts) return '—';
  const d = new Date(ts * 1000);
  return `${d.getMonth() + 1}/${d.getDate()} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}

export function fmtRelative(ts) {
  if (!ts) return '—';
  const diff = Date.now() / 1000 - ts;
  if (diff < 10) return '刚刚';
  if (diff < 60) return `${Math.floor(diff)} 秒前`;
  if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`;
  if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`;
  return fmtDateTime(ts);
}

export function fmtDuration(seconds) {
  const total = Math.max(0, Math.floor(Number(seconds) || 0));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) return `${h}:${pad2(m)}:${pad2(s)}`;
  return `${pad2(m)}:${pad2(s)}`;
}

export function fmtDurationText(seconds) {
  const total = Math.max(0, Math.floor(Number(seconds) || 0));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) return `${h} 小时 ${m} 分`;
  if (m > 0) return `${m} 分 ${s} 秒`;
  return `${s} 秒`;
}

export function fmtBytes(value) {
  let size = Number(value) || 0;
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let idx = 0;
  while (size >= 1024 && idx < units.length - 1) {
    size /= 1024;
    idx += 1;
  }
  if (idx === 0) return `${Math.round(size)} B`;
  return `${size >= 100 ? size.toFixed(0) : size.toFixed(1)} ${units[idx]}`;
}

export function fmtNumber(value) {
  return Number(value || 0).toLocaleString('zh-CN');
}

export function fmtCount(value) {
  const n = Number(value || 0);
  if (n >= 100000000) return `${(n / 100000000).toFixed(1)} 亿`;
  if (n >= 10000) return `${(n / 10000).toFixed(1)} 万`;
  return fmtNumber(n);
}

export function hashHue(text) {
  let hash = 0;
  for (const ch of String(text || 'B')) hash = (hash * 31 + ch.codePointAt(0)) % 360;
  return hash;
}

export function colorHex(value) {
  const num = Math.max(0, Math.min(0xffffff, Number(value) || 0));
  return `#${num.toString(16).padStart(6, '0')}`;
}

export function cookieClass(cookieState) {
  const state = cookieState?.state || 'empty';
  if (state === 'valid') return 'valid';
  if (state === 'expired' || state === 'malformed') return 'bad';
  if (state === 'checking') return 'checking';
  if (state === 'unverified' || state === 'network_error') return 'warn';
  return 'empty';
}

// ------------------------------------------------------------------ Toast
export function toast(message, level = 'info', ms = 3400) {
  const root = $('#toasts');
  if (!root) return;
  const el = document.createElement('div');
  const levelClass = { success: 'success', error: 'error', warning: 'warn', warn: 'warn', info: 'info' }[level] || 'info';
  const iconName = { success: 'check', error: 'x', warn: 'alert', info: 'sparkles' }[levelClass] || 'info';
  el.className = `toast toast-${levelClass}`;
  el.innerHTML = `<span class="toast-ic">${icon(iconName)}</span><span class="toast-msg">${esc(message)}</span>`;
  root.appendChild(el);
  requestAnimationFrame(() => el.classList.add('show'));
  const remove = () => {
    el.classList.remove('show');
    setTimeout(() => el.remove(), 240);
  };
  const timer = setTimeout(remove, Math.max(1600, ms));
  el.addEventListener('click', () => {
    clearTimeout(timer);
    remove();
  });
}

// ------------------------------------------------------------------ Modal
let modalStack = [];

export function openModal(options = {}) {
  const {
    title = '',
    subtitle = '',
    body = '',
    size = 'md',
    className = '',
    onMount = null,
    onClose = null,
    dismissable = true,
  } = options;
  const root = $('#modalRoot');
  const wrap = document.createElement('div');
  wrap.className = 'modal-backdrop';
  wrap.innerHTML = `
    <div class="modal modal-${size} ${className}" role="dialog" aria-modal="true">
      <div class="modal-head">
        <div class="modal-title-wrap">
          <div class="modal-title">${esc(title)}</div>
          ${subtitle ? `<div class="modal-sub">${esc(subtitle)}</div>` : ''}
        </div>
        <button class="icon-btn ghost" data-modal-close title="关闭">${icon('x')}</button>
      </div>
      <div class="modal-body">${body}</div>
    </div>`;
  root.appendChild(wrap);
  document.body.classList.add('modal-open');
  requestAnimationFrame(() => wrap.classList.add('show'));
  let closed = false;
  const entry = {
    wrap,
    close(result) {
      if (closed) return;
      closed = true;
      wrap.classList.remove('show');
      document.body.classList.remove('modal-open');
      modalStack = modalStack.filter((item) => item !== entry);
      setTimeout(() => wrap.remove(), 200);
      if (onClose) onClose(result);
    },
  };
  wrap.addEventListener('mousedown', (event) => {
    if (dismissable && event.target === wrap) entry.close();
  });
  wrap.querySelector('[data-modal-close]').addEventListener('click', () => entry.close());
  modalStack.push(entry);
  const modalEl = wrap.querySelector('.modal');
  try {
    if (onMount) onMount(modalEl, entry);
  } catch (err) {
    console.error(err);
  }
  return { el: modalEl, close: entry.close, wrap };
}

export function closeTopModal() {
  if (modalStack.length) {
    modalStack[modalStack.length - 1].close();
    return true;
  }
  return false;
}

export function confirmDialog(options = {}) {
  const {
    title = '确认操作',
    message = '',
    confirmText = '确定',
    cancelText = '取消',
    danger = false,
  } = options;
  return new Promise((resolve) => {
    let decided = false;
    const modal = openModal({
      title,
      size: 'sm',
      body: `
        <div class="confirm-body">
          <div class="confirm-icon ${danger ? 'danger' : ''}">${icon(danger ? 'alert' : 'info')}</div>
          <div class="confirm-text">${esc(message)}</div>
        </div>
        <div class="modal-actions">
          <button class="btn ghost" data-confirm-cancel>${esc(cancelText)}</button>
          <button class="btn ${danger ? 'danger' : 'primary'}" data-confirm-ok>${esc(confirmText)}</button>
        </div>`,
      onClose: () => {
        if (!decided) resolve(false);
      },
    });
    modal.el.querySelector('[data-confirm-cancel]').addEventListener('click', () => modal.close());
    modal.el.querySelector('[data-confirm-ok]').addEventListener('click', () => {
      decided = true;
      modal.close();
      resolve(true);
    });
  });
}

export function copyText(text, message = '已复制到剪贴板') {
  const done = () => toast(message, 'success', 1800);
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(done).catch(() => fallbackCopy(text, done));
  } else {
    fallbackCopy(text, done);
  }
}

function fallbackCopy(text, done) {
  const area = document.createElement('textarea');
  area.value = text;
  area.style.position = 'fixed';
  area.style.opacity = '0';
  document.body.appendChild(area);
  area.select();
  try {
    document.execCommand('copy');
    done();
  } catch {
    toast('复制失败，请手动复制', 'error');
  }
  area.remove();
}

// ------------------------------------------------------------------ SSE
export function connectEvents(handler) {
  let source = null;
  let reconnectTimer = null;
  let attempt = 0;
  const names = [
    'hello', 'log', 'toast', 'tasks_changed', 'task_selected', 'task_changed', 'cookie_changed',
    'runtime_changed', 'detect_state', 'detected', 'single_pending', 'single_result', 'send_log_changed',
    'library_changed', 'library_saved', 'history_changed', 'emoticon_progress', 'emoticons_changed',
    'download_changed', 'downloads_changed', 'subscriptions_changed', 'collector_changed',
    'workshop_changed', 'recording_changed', 'records_changed', 'accounts_changed', 'settings_changed',
    'monitor_changed', 'permissions', 'runner_error',
  ];
  const open = () => {
    if (source) source.close();
    source = new EventSource('/api/events');
    source.addEventListener('hello', () => {
      attempt = 0;
      handler('hello', {});
    });
    for (const name of names) {
      if (name === 'hello') continue;
      source.addEventListener(name, (event) => {
        let payload = {};
        try {
          payload = event.data ? JSON.parse(event.data) : {};
        } catch {
          payload = {};
        }
        handler(name, payload);
      });
    }
    source.onerror = () => {
      source.close();
      attempt += 1;
      const delay = Math.min(5000, 600 * attempt);
      if (reconnectTimer) clearTimeout(reconnectTimer);
      reconnectTimer = setTimeout(open, delay);
    };
  };
  open();
  return () => {
    if (source) source.close();
    if (reconnectTimer) clearTimeout(reconnectTimer);
  };
}
