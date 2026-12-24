// OBS 叠加层：透明背景，实时显示当前任务状态与最近发送弹幕。
import { $, api, esc, icon } from './core.js';

const params = new URLSearchParams(location.search);
const pinnedTask = params.get('task') || '';
const overlay = $('#overlay');
const taskEl = $('#ovTask');
const statEl = $('#ovStat');
const feedEl = $('#ovFeed');
const liveEl = $('#ovLive');
const footEl = $('#ovFoot');

let state = null;
let online = false;
let lastKey = '';

function render() {
  if (!state) return;
  const tasks = state.tasks || [];
  const t = tasks.find((x) => x.id === pinnedTask) || tasks.find((x) => x.id === state.active_task_id) || tasks[0];
  if (!t) {
    taskEl.textContent = '没有任务';
    return;
  }
  const running = !!t.runtime?.running;
  const live = Number(t.room_live_status) === 1;
  taskEl.textContent = t.name || `直播间 ${t.room_id}`;
  liveEl.className = `ov-live ${live ? '' : 'off'}`;
  liveEl.innerHTML = `<i></i>${live ? 'LIVE' : 'OFF'}`;
  const sends = (state.recent_sends || []).filter((item) => item.task_id === t.id).slice(0, 4);
  statEl.textContent = [
    t.anchor_name || null,
    `房间 ${t.room_id}`,
    running ? `发送中 · 成功 ${t.runtime?.ok || 0} / 失败 ${t.runtime?.failed || 0}` : '发送已停止',
    t.recording ? '录制中' : null,
  ].filter(Boolean).join(' · ');
  const key = `${t.id}|${sends.map((s) => `${s.at}:${s.ok}:${s.text}`).join('|')}`;
  if (key !== lastKey) {
    lastKey = key;
    if (!sends.length) {
      feedEl.innerHTML = '<div class="ov-empty">等待弹幕发送…</div>';
    } else {
      feedEl.innerHTML = sends.map((item) => `<div class="ov-row ${item.ok ? '' : 'fail'}">
        <span class="dot"></span>
        <span class="txt">${esc(item.text || '（表情 / 空内容）')}</span>
        <span class="meta">${new Date(item.at * 1000).toLocaleTimeString('zh-CN', { hour12: false })}</span>
      </div>`).join('');
    }
  }
  footEl.textContent = `BiliGo Studio · ${t.room_title || '直播叠加层'}`;
}

async function loadBootstrap() {
  try {
    state = await api('/api/bootstrap');
    online = true;
    overlay.classList.remove('offline');
    render();
  } catch {
    online = false;
    overlay.classList.add('offline');
  }
}

function connect() {
  let source = null;
  const open = () => {
    try {
      source?.close();
    } catch {}
    source = new EventSource('/api/events');
    source.addEventListener('hello', () => {
      online = true;
      overlay.classList.remove('offline');
      loadBootstrap();
    });
    const refreshEvents = ['tasks_changed', 'task_selected', 'task_changed', 'runtime_changed', 'send_log_changed', 'single_result', 'records_changed', 'recording_changed', 'cookie_changed'];
    let timer = null;
    const schedule = () => {
      if (online === false) overlay.classList.add('offline');
      if (timer) return;
      timer = setTimeout(() => {
        timer = null;
        loadBootstrap();
      }, 120);
    };
    for (const name of refreshEvents) source.addEventListener(name, schedule);
    source.onerror = () => {
      online = false;
      overlay.classList.add('offline');
    };
  };
  open();
  setInterval(loadBootstrap, 5000);
}

loadBootstrap();
connect();
