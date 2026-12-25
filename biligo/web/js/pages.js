// 页面模板：纯函数根据 app 状态生成 HTML 字符串，交互由 app.js 统一处理。
import {
  esc, icon, fmtClock, fmtDateTime, fmtRelative, fmtDuration, fmtBytes, fmtNumber, fmtDurationText,
  hashHue, colorHex, cookieClass, fmtCount,
} from './core.js';

export const PAGES = [
  { id: 'overview', label: '工作台', icon: 'home', group: '直播', eyebrow: 'LIVE STAGE', title: '工作台' },
  { id: 'send', label: '发送中心', icon: 'send', group: '控制', eyebrow: 'DANMAKU CONTROL', title: '发送中心' },
  { id: 'library', label: '消息库', icon: 'library', group: '内容', eyebrow: 'MESSAGE POOL', title: '消息库' },
  { id: 'workshop', label: '弹幕工坊', icon: 'chart', group: '内容', eyebrow: 'DANMAKU LAB', title: '弹幕工坊' },
  { id: 'records', label: '录播中心', icon: 'record', group: '直播', eyebrow: 'RECORDING STUDIO', title: '录播中心' },
  { id: 'downloads', label: '下载追更', icon: 'download', group: '内容', eyebrow: 'DOWNLOAD CENTER', title: '下载追更' },
  { id: 'emoticons', label: '表情库', icon: 'smile', group: '内容', eyebrow: 'EMOTICON VAULT', title: '表情库' },
  { id: 'settings', label: '账号设置', icon: 'user', group: '系统', eyebrow: 'PREFERENCES', title: '账号与设置' },
  { id: 'logs', label: '运行日志', icon: 'terminal', group: '系统', eyebrow: 'LIVE LOGS', title: '运行日志' },
];

export const PAGE_MAP = Object.fromEntries(PAGES.map((p) => [p.id, p]));

export function sourceLabel(source) {
  return { pool: '弹幕池', novel: '说书人', repeat: '复读机' }[source] || source || '弹幕池';
}

export function modeLabel(mode) {
  return { weighted: '按权重随机', uniform: '完全随机' }[mode] || mode || '';
}

export function recordQnLabel(qn) {
  return { 10000: '原画', 400: '蓝光', 250: '超清', 150: '高清', 80: '流畅' }[qn] || '原画';
}

const PRESET_COLORS = [0xffffff, 0xfb7299, 0x00aeec, 0xffd166, 0x3ddc97, 0x9a86ff, 0xff6b81, 0xff9f6e, 0x63dcff];
const QUALITY_OPTIONS = [
  ['best', '最高画质'], ['1080p', '1080P'], ['720p', '720P'], ['480p', '480P'], ['audio', '仅音频 MP3'],
];

function activeTask(app) {
  return app.active || app.tasks[0] || {};
}

function emptyBlock(iconName, title, sub, actionHtml = '') {
  return `<div class="empty-state"><div class="empty-ic">${icon(iconName)}</div><div class="empty-title">${esc(title)}</div><div class="empty-sub">${esc(sub)}</div>${actionHtml}</div>`;
}

function cookieText(state) {
  return state?.label || '未填写';
}

function cookieDetail(task) {
  const st = task.cookie_state || {};
  if (st.state === 'valid') return st.uname ? `${st.uname}${st.uid ? ` · UID ${st.uid}` : ''}` : '登录状态有效';
  return st.detail || st.message || '尚未验证';
}

// ============================================================================
// 工作台
// ============================================================================
export function overviewStatsHtml(app) {
  const task = activeTask(app);
  const rt = task.runtime || {};
  const ck = task.cookie_state || {};
  const rec = task.recording;
  const running = !!rt.running;
  const jobs = app.downloads || [];
  const activeJobs = jobs.filter((j) => ['queued', 'running'].includes(j.status)).length;
  const recLabel = rec ? '录制中' : (task.auto_record ? '自动待命' : '未开启');
  const recSub = rec
    ? `<span data-elapsed="${rec.started_at}">${fmtDuration(Date.now() / 1000 - rec.started_at)}</span> · ${fmtBytes(rec.total_bytes)}`
    : (task.auto_record ? '开播后自动开始录制' : '可在录播中心开启');
  return `
    <div class="card stat-card">
      <div class="stat-ic ${running ? 'green' : ''}">${icon(running ? 'send' : 'play')}</div>
      <div class="stat-meta">
        <div class="stat-value ${running ? '' : 'sm'}" style="${running ? 'color:#9df3cc' : ''}">${running ? '发送中' : (rt.status === 'completed' ? '已完成' : '待命中')}</div>
        <div class="stat-label">本轮成功 ${rt.ok || 0} · 失败 ${rt.failed || 0} · 间隔 ${task.interval_seconds} 秒</div>
      </div>
    </div>
    <div class="card stat-card">
      <div class="stat-ic ${ck.state === 'valid' ? '' : ck.state === 'expired' || ck.state === 'malformed' ? 'amber' : 'violet'}">${icon('user')}</div>
      <div class="stat-meta">
        <div class="stat-value sm">${esc(cookieText(ck))}</div>
        <div class="stat-label">${esc(cookieDetail(task))}</div>
      </div>
    </div>
    <div class="card stat-card">
      <div class="stat-ic ${rec ? '' : 'amber'}">${icon('record')}</div>
      <div class="stat-meta">
        <div class="stat-value sm" style="${rec ? 'color:#ffb5c9' : ''}">${recLabel}</div>
        <div class="stat-label">${recSub}</div>
      </div>
    </div>
    <div class="card stat-card">
      <div class="stat-ic cyan">${icon('download')}</div>
      <div class="stat-meta">
        <div class="stat-value sm">${activeJobs ? `${activeJobs} 个进行中` : `${jobs.length} 个记录`}</div>
        <div class="stat-label">${jobs.length ? `最近：${esc((jobs[0].title || jobs[0].bvid || '').slice(0, 22))}` : '还没有下载任务'}</div>
      </div>
    </div>`;
}

export function chatFeedHtml(app) {
  const task = activeTask(app);
  const items = app.history?.items || [];
  if (!items.length) {
    let text = '正在连接直播间实时弹幕，稍候片刻…';
    if (app.history?.status && !app.history.status.includes('正在连接') && !app.history?.live) text = app.history.status;
    return `<div class="chat-empty">${icon('message')}<div>${esc(text)}</div></div>`;
  }
  return items.slice(-160).map((item) => {
    const hue = hashHue(item.nickname || item.uid || '?');
    const admin = item.is_admin || item.dm_type === 1;
    const ch = (item.nickname || item.uid || '?').slice(0, 1).toUpperCase();
    return `<div class="chat-item ${admin ? 'admin' : ''}">
      <span class="chat-avatar" style="--h:${hue}">${esc(ch)}</span>
      <div class="chat-body"><span class="chat-name ${admin ? 'admin' : ''}">${esc(item.nickname || `UID ${item.uid}`)}</span><span class="chat-text">${esc(item.text)}</span></div>
      <span class="chat-time">${esc(item.timeline ? item.timeline.slice(-8) : '')}</span>
    </div>`;
  }).join('');
}

export function recentSendsHtml(app) {
  const taskId = activeTask(app).id;
  const rows = (app.recent_sends || []).filter((item) => item.task_id === taskId).slice(0, 30);
  if (!rows.length) return `<div class="empty-mini">还没有发送记录，启动任务或单条速发后这里会显示结果</div>`;
  return rows.map((item) => {
    const targetLabel = { single: '单条', history: '复读', runner: '任务发送' }[item.target] || item.target || '';
    return `<div class="activity-item">
      <span class="act-dot ${item.ok ? '' : 'fail'}"></span>
      <span class="act-text">${esc(item.text || '（空）')}</span>
      <span class="act-meta">${esc(targetLabel)} · ${fmtRelative(item.at)}</span>
    </div>`;
  }).join('');
}

export function overview(app) {
  const task = activeTask(app);
  const quick = [
    ['goto-library', 'library', '消息库', '管理弹幕池与权重'],
    ['goto-workshop', 'chart', '弹幕工坊', '密度 / 词云 / 高能'],
    ['goto-records', 'record', '录播中心', '监控与自动录播'],
    ['goto-downloads', 'download', '下载追更', 'B 站视频与合集'],
    ['toggle-record', 'live', '录制当前直播', task.auto_record ? '自动录播已开启' : '立即开始分段录播'],
    ['open-mini', 'monitor', '迷你控制窗', '轻量置顶操作窗口'],
  ];
  return `<div class="page-enter">
    <div class="overview-stage">
      <div class="card stage-card glow">
        <div class="stage-slot" id="playerSlot"></div>
      </div>
      <div class="card chat-card">
        <div class="chat-head">
          <div class="chat-title">${icon('message')} 实时弹幕 <span class="badge pink" id="chatCount">${(app.history?.items || []).length}</span></div>
          <div class="chat-meta"><span class="pulse-dot"></span><span id="chatStatus">${esc(app.history?.status || '实时弹幕未连接')}</span></div>
        </div>
        <div class="chat-feed" id="chatFeed">${chatFeedHtml(app)}</div>
        <div class="chat-foot">
          <input class="input" id="chatInput" maxlength="30" autocomplete="off" placeholder="输入弹幕，回车发送…" />
          <button class="btn primary icon-only lg" data-action="chat-send" title="发送弹幕">${icon('send')}</button>
        </div>
      </div>
    </div>
    <div class="stats-grid overview-stats" id="overviewStats">${overviewStatsHtml(app)}</div>
    <div class="overview-bottom">
      <div class="card">
        <div class="card-head">
          <div><div class="card-title">${icon('zap')} 最近发送</div><div class="card-sub">当前任务的发送明细，成功与失败都会保留</div></div>
          <button class="btn ghost sm" data-action="goto-send">发送中心 ${icon('chevron-right')}</button>
        </div>
        <div class="activity-list" id="recentSends">${recentSendsHtml(app)}</div>
      </div>
      <div class="card">
        <div class="card-head">
          <div><div class="card-title">${icon('sparkles')} 快捷操作</div><div class="card-sub">常用入口，一键直达</div></div>
        </div>
        <div class="quick-grid">
          ${quick.map(([action, ic, label, desc]) => `<button class="quick-tile ${ic === 'download' || ic === 'chart' ? 'cyan' : ''}" data-action="${action}">${icon(ic)}<span><div class="quick-label">${esc(label)}</div><div class="quick-desc">${esc(desc)}</div></span></button>`).join('')}
        </div>
      </div>
    </div>
  </div>`;
}

// ============================================================================
// 发送中心
// ============================================================================
export function sendPage(app) {
  const task = activeTask(app);
  const rt = task.runtime || {};
  const running = !!rt.running;
  const source = task.source || 'pool';
  const libCount = app.lib?.taskId === task.id ? app.lib.items.length : null;
  const novel = app.novel && app.novel.taskId === task.id ? app.novel.info : null;
  const ck = task.cookie_state || {};
  const perm = task.permissions;
  const color = Number(task.color) || 0xffffff;

  let sourcePanel = '';
  if (source === 'pool') {
    let poolSummary = '正在读取消息库…';
    if (app.lib && app.lib.taskId === task.id) {
      const items = app.lib.items || [];
      const usable = items.filter((i) => i.usable).length;
      poolSummary = `${usable} 条可用 / 共 ${items.length} 条`;
    } else if (libCount !== null) {
      poolSummary = `${libCount} 条`;
    }
    sourcePanel = `
      <div class="source-panel">
        <div class="row wrap" style="gap:14px;margin-bottom:8px">
          <div>
            <div class="field-label">抽取策略</div>
            <div class="seg">
              <button class="seg-btn ${task.mode === 'weighted' ? 'active' : ''}" data-action="set-mode" data-value="weighted">按权重随机</button>
              <button class="seg-btn ${task.mode === 'uniform' ? 'active' : ''}" data-action="set-mode" data-value="uniform">完全随机</button>
            </div>
          </div>
          <div style="margin-left:auto;padding-top:18px">
            <label class="switch"><input type="checkbox" data-task-field="avoid_repeat" ${task.avoid_repeat ? 'checked' : ''}/><span class="switch-track"></span><span class="switch-label">避免连续重复</span></label>
          </div>
        </div>
        <div class="kv"><span class="kv-key">消息文件</span><span class="kv-val mono" title="${esc(task.messages_file)}">${esc((task.messages_file || '').split('/').pop())}</span></div>
        <div class="kv"><span class="kv-key">消息池</span><span class="kv-val" id="sendPoolSummary">${esc(poolSummary)}</span></div>
        <div class="row wrap" style="margin-top:10px">
          <button class="btn ghost sm" data-action="goto-library">${icon('library')} 编辑消息库</button>
          <button class="btn ghost sm" data-action="lib-switch">${icon('folder')} 切换消息文件</button>
          <button class="btn ghost sm" data-action="lib-clone">${icon('copy')} 新建独立副本</button>
          <button class="btn ghost sm" data-action="reload-library">${icon('refresh')} 重新载入</button>
        </div>
      </div>`;
  } else if (source === 'novel') {
    const index = novel?.index ?? task.novel_index ?? 0;
    const total = novel?.total || 0;
    const pct = total ? Math.min(100, Math.round((index / total) * 100)) : 0;
    const fileLabel = novel?.title || (task.novel_path ? task.novel_path.split(/[\\/]/).pop() : '尚未选择小说文件');
    const err = novel?.error;
    sourcePanel = `
      <div class="source-panel">
        <div class="kv"><span class="kv-key">小说文件</span><span class="kv-val mono" title="${esc(novel?.resolved_path || task.novel_path || '')}">${esc(fileLabel)}</span></div>
        <div class="kv"><span class="kv-key">朗读进度</span><span class="kv-val">${total ? `第 ${Math.min(index + 1, total)} / ${total} 段` : (task.novel_index ? `第 ${task.novel_index + 1} 段` : '尚未开始')}</span></div>
        <div class="progress" style="margin:9px 0"><i style="width:${pct}%"></i></div>
        ${err ? `<div class="field-error show">${esc(err)}</div>` : ''}
        <div class="row wrap" style="margin-top:9px">
          <button class="btn ghost sm" data-action="pick-novel">${icon('folder')} 选择小说文件</button>
          <button class="btn ghost sm" data-action="reset-novel">${icon('refresh')} 重置进度</button>
          <label class="ctrl-inline" style="margin-left:auto">每段
            <input class="input sm" style="width:70px" type="number" min="5" max="30" value="${task.novel_chunk_size}" data-task-number="novel_chunk_size" /> 字
          </label>
        </div>
        ${novel?.preview ? `<div class="hint-box pink" style="margin-top:10px">${icon('message')}<span>下一段：${esc(novel.preview)}</span></div>` : ''}
      </div>`;
  } else {
    sourcePanel = `
      <div class="source-panel">
        <div class="hint-box pink">${icon('refresh')}<span>复读机会在每次发送前统计最近 <b>${task.interval_seconds}</b> 秒的直播间弹幕，自动复读窗口内出现次数最多的一条（排除自己的弹幕和表情），没有合适内容时跳过本轮。</span></div>
        <div class="kv" style="margin-top:8px"><span class="kv-key">统计窗口</span><span class="kv-val">${task.interval_seconds} 秒（跟随发送间隔）</span></div>
        <div class="kv"><span class="kv-key">发送频率</span><span class="kv-val">每 ${task.interval_seconds} 秒最多 1 条</span></div>
      </div>`;
  }

  let permHtml = `<div class="perm-banner">${icon('lock')}<span>点击「检测」可获取当前账号在该直播间可用的弹幕位置与颜色（顶部/底部与彩色弹幕可能有舰长等身份门槛）</span></div>`;
  if (perm) {
    if (perm.fetched) {
      const modes = perm.modes.filter((m) => m.enabled).map((m) => m.name).join(' / ') || '滚动';
      const colors = perm.colors.filter((c) => c.enabled).map((c) => c.name).join(' / ') || '白色';
      permHtml = `<div class="perm-banner">${icon('check')}<span>账号身份：<b>${esc(perm.guard_text || '普通用户')}</b> · 可用位置：${esc(modes)} · 可用颜色：${esc(colors)}</span></div>`;
    } else {
      permHtml = `<div class="perm-banner">${icon('info')}<span>${esc(perm.message || '权限接口暂不可用，将按当前设置尝试发送')}</span></div>`;
    }
  }
  const singleText = app.singleText || '';
  const singleEmote = app.singleEmote;
  const singleLen = singleText.length + (singleEmote ? singleEmote.name.length + 2 : 0);
  const singlePending = !!rt.single_pending;
  const isLive = Number(task.room_live_status) === 1;
  return `<div class="page-enter send-layout">
    <div class="stack">
      <div class="card room-card">
        <div class="card-head">
          <div>
            <div class="card-title">${icon('live')} 直播间</div>
            <div class="card-sub">每个任务独立绑定直播间；修改后立即生效并重置房间信息</div>
          </div>
          <div class="row wrap" style="gap:6px">
            <span class="badge ${isLive ? 'pink' : 'outline'}">${isLive ? '直播中' : '未开播 / 未检测'}</span>
            <button class="btn ghost sm" data-action="open-room">${icon('external')} 打开直播间</button>
          </div>
        </div>
        <div class="row wrap" style="gap:12px;align-items:flex-end">
          <div class="field" style="min-width:190px;flex:0 1 220px">
            <label class="field-label">直播间号</label>
            <div class="row" style="gap:6px">
              <input class="input grow" type="number" min="1" step="1" inputmode="numeric" placeholder="例如 22676119" value="${task.room_id}" data-task-number="room_id" />
              <button class="btn ghost icon-only" data-action="detect" title="检测直播间与权限">${icon('live')}</button>
            </div>
            <div class="field-error" data-error-for="room_id"></div>
          </div>
          <div style="flex:1;min-width:180px">
            <div class="field-label">房间信息</div>
            <div class="row wrap" style="gap:6px;min-height:34px;align-items:center">
              <span class="badge">房间 ${task.room_id}</span>
              ${task.anchor_name ? `<span class="badge cyan">${esc(task.anchor_name)}</span>` : ''}
              ${task.room_title ? `<span class="field-hint" title="${esc(task.room_title)}">${esc(task.room_title)}</span>` : `<span class="field-hint">点击右侧按钮检测主播与标题</span>`}
              ${task.room_online ? `<span class="field-hint">· ${fmtNumber(task.room_online)} 人气</span>` : ''}
            </div>
          </div>
        </div>
      </div>
      <div class="card glow">
        <div class="card-head">
          <div><div class="card-title">${icon('layers')} 内容来源</div><div class="card-sub">每个任务独立配置消息库、说书人进度与复读策略</div></div>
          <span class="badge pink">当前：${esc(sourceLabel(source))}</span>
        </div>
        <div class="source-cards">
          <button class="source-card ${source === 'pool' ? 'active' : ''}" data-action="set-source" data-value="pool">
            <span class="source-icon">${icon('library')}</span><span class="source-name">弹幕池</span>
            <span class="source-desc">从消息库按权重或完全随机抽取，可避免连续重复</span>
          </button>
          <button class="source-card ${source === 'novel' ? 'active' : ''}" data-action="set-source" data-value="novel">
            <span class="source-icon">${icon('library')}</span><span class="source-name">说书人</span>
            <span class="source-desc">按顺序切分小说文本朗读，自动保存朗读进度</span>
          </button>
          <button class="source-card ${source === 'repeat' ? 'active' : ''}" data-action="set-source" data-value="repeat">
            <span class="source-icon">${icon('refresh')}</span><span class="source-name">复读机</span>
            <span class="source-desc">统计窗口内最高频弹幕并自动复读，跟随直播间节奏</span>
          </button>
        </div>
        ${sourcePanel}
      </div>
      <div class="card">
        <div class="card-head">
          <div><div class="card-title">${icon('settings')} 节奏与样式</div><div class="card-sub">修改即时生效，防抖保存；字段无效会在下方提示</div></div>
          <span class="badge cyan">${running ? '发送中' : '待命中'}</span>
        </div>
        <div class="stack">
          <div class="field">
            <label class="field-label">发送间隔</label>
            <div class="row" style="gap:14px">
              <div class="interval-hero"><span class="big" id="intervalBig">${task.interval_seconds}</span><span class="muted">秒 / 条</span></div>
              <div style="flex:1;min-width:120px">
                <input class="range" id="intervalRange" type="range" min="1" max="300" step="1" value="${Math.min(300, Math.max(1, Number(task.interval_seconds) || 30))}" />
                <div class="row" style="margin-top:7px">
                  <input class="input sm" style="width:92px" type="number" min="1" max="3600" step="1" value="${task.interval_seconds}" data-task-number="interval_seconds" />
                  <span class="field-hint">支持 1–3600 秒；发送太快容易被限流</span>
                </div>
              </div>
            </div>
            <div class="field-error" data-error-for="interval_seconds"></div>
          </div>
          <div class="field-grid">
            <div class="field">
              <label class="field-label">弹幕颜色</label>
              <div class="color-swatches">
                ${PRESET_COLORS.map((value) => `<button class="color-swatch ${color === value ? 'active' : ''}" style="background:${colorHex(value)}" data-action="set-color" data-value="${value}" title="${colorHex(value)}"></button>`).join('')}
                <input type="color" class="color-custom" id="colorPicker" value="${colorHex(color)}" title="自定义颜色" />
                <span class="pill-counter" id="colorHexLabel">${colorHex(color)}</span>
              </div>
              <div class="field-error" data-error-for="color"></div>
            </div>
            <div class="field">
              <label class="field-label">字号</label>
              <div class="row wrap">
                <div class="seg">
                  ${[18, 25, 36, 48].map((size) => `<button class="seg-btn ${Number(task.fontsize) === size ? 'active' : ''}" data-action="set-fontsize" data-value="${size}">${size}</button>`).join('')}
                </div>
                <input class="input sm" style="width:78px" type="number" min="12" max="64" value="${task.fontsize}" data-task-number="fontsize" />
              </div>
              <div class="field-error" data-error-for="fontsize"></div>
            </div>
          </div>
          <div class="field">
            <label class="field-label">弹幕位置</label>
            <div class="seg">
              ${[[1, '滚动'], [4, '底部'], [5, '顶部']].map(([value, label]) => `<button class="seg-btn ${Number(task.danmaku_mode) === value ? 'active' : ''}" data-action="set-danmaku-mode" data-value="${value}">${label}</button>`).join('')}
            </div>
            <div class="field-error" data-error-for="danmaku_mode"></div>
          </div>
          ${permHtml}
        </div>
      </div>
    </div>
    <div class="stack">
      <div class="card glow cyan">
        <div class="card-head">
          <div><div class="card-title">${icon('zap')} 单条速发</div><div class="card-sub">立即向当前直播间发送一条弹幕，支持直播间表情</div></div>
          <span class="badge ${singleLen > 30 ? 'red' : singleLen > 20 ? 'amber' : 'outline'}" id="singleLenBadge">${singleLen}/30</span>
        </div>
        <div class="single-composer">
          <textarea class="textarea" id="singleText" maxlength="30" placeholder="输入弹幕内容（普通账号 20 字，UL20+ 可到 30 字）…">${esc(singleText)}</textarea>
          <div class="composer-foot">
            <span class="composer-count ${singleLen > 30 ? 'over' : singleLen > 20 ? 'warn' : ''}" id="singleCount">${singleLen}/30</span>
            <div class="composer-actions">
              ${singleEmote ? `<span class="emote-chip"><img src="${esc(singleEmote.image_url || '')}" alt="" onerror="this.remove()"/><span>${esc(singleEmote.name)}</span><button data-action="clear-single-emote" title="移除表情">${icon('x')}</button></span>` : ''}
              <button class="icon-btn sm" data-action="open-emoji-picker" title="选择直播间表情">${icon('smile')}</button>
            </div>
          </div>
        </div>
        ${singleEmote && singleEmote.has_image ? `<div class="row" style="margin-top:8px"><span class="field-hint">当前表情：${esc(singleEmote.name)}（${singleEmote.combinable ? '可拼接文字' : '仅可单独发送'}）</span></div>` : ''}
        <div class="row" style="margin-top:12px">
          <button class="btn primary lg grow" data-action="send-single" ${singlePending ? 'disabled' : ''}>${icon('send')} ${singlePending ? '发送中…' : '发送弹幕'}</button>
          <button class="btn ghost" data-action="detect" title="刷新账号权限">${icon('live')}</button>
        </div>
        <div class="result-list" id="singleResults">${singleResultsHtml(app)}</div>
      </div>
      ${sendRuntimeCardHtml(app)}
    </div>
  </div>`;
}

export function sendRuntimeCardHtml(app) {
  const task = activeTask(app);
  const rt = task.runtime || {};
  const source = task.source || 'pool';
  const running = !!rt.running;
  return `<div class="card" id="sendRuntimeCard">
    <div class="card-head">
      <div><div class="card-title">${icon('monitor')} 运行状态</div><div class="card-sub">${esc(rt.progress || sourceLabel(source))}</div></div>
    </div>
    <div class="runtime-big">
      <div class="run-orb ${running ? 'on' : ''}">${icon(running ? 'send' : 'stop')}</div>
      <div style="flex:1;min-width:0">
        <div style="font-weight:750;font-size:14px">${running ? '正在运行' : (rt.status === 'completed' ? '任务已完成' : '已停止')}</div>
        <div class="field-hint">${running ? (rt.next_in != null ? `下一条：${Math.ceil(rt.next_in)} 秒后` : '正在准备下一条弹幕') : (rt.error ? esc(rt.error) : '点击下方按钮或右上角启动')}</div>
      </div>
    </div>
    <div class="row wrap" style="gap:8px;margin-bottom:12px">
      <span class="badge">本轮总数 ${rt.total || 0}</span>
      <span class="badge green">成功 ${rt.ok || 0}</span>
      <span class="badge red">失败 ${rt.failed || 0}</span>
      <span class="badge cyan">历史累计 ${task.send_stats?.total || 0}</span>
    </div>
    <div class="progress" style="margin-bottom:14px"><i style="width:${rt.total ? Math.min(100, Math.round(((rt.ok || 0) / Math.max(1, rt.total)) * 100)) : 0}%"></i></div>
    <div class="row">
      ${running
        ? `<button class="btn danger grow" data-action="toggle-run">${icon('stop')} 停止发送</button>`
        : `<button class="btn primary grow" data-action="toggle-run">${icon('play')} 启动发送</button>`}
      <button class="btn ghost" data-action="open-cookie">${icon('user')} Cookie</button>
    </div>
    <div class="divider"></div>
    <div class="hint-box warn">${icon('info')}<span>普通账号弹幕上限 20 字，UL20 及以上可到 30 字；发送太快容易触发 <b>10031</b> 限流，建议间隔 ≥ 10 秒。</span></div>
  </div>`;
}

export function singleResultsHtml(app) {
  const taskId = activeTask(app).id;
  const rows = (app.recent_sends || []).filter((item) => item.task_id === taskId && ['single', 'history'].includes(item.target)).slice(0, 5);
  if (!rows.length) return '';
  return rows.map((item) => `<div class="result-row">
    <span class="${item.ok ? 'ok' : 'fail'}">${icon(item.ok ? 'check' : 'x')}</span>
    <span style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(item.text)}</span>
    <span class="field-hint">${fmtRelative(item.at)}</span>
  </div>`).join('');
}

// ============================================================================
// 消息库
// ============================================================================
export function libraryRowsHtml(app) {
  const lib = app.lib;
  if (!lib || lib.taskId !== activeTask(app).id) return `<div class="empty-mini">正在读取消息库…</div>`;
  if (!lib.loaded) return `<div class="empty-mini">正在读取消息库…</div>`;
  if (lib.error) return `<div class="hint-box warn">${icon('alert')}<span>${esc(lib.error)}</span></div>`;
  const search = (lib.search || '').trim().toLowerCase();
  const indexed = lib.items.map((item, index) => ({ item, index }));
  const filtered = search
    ? indexed.filter(({ item }) => (item.display_text || '').toLowerCase().includes(search) || (item.emote || '').toLowerCase().includes(search))
    : indexed;
  if (!indexed.length) return `<div class="empty-mini">消息库是空的 — 在右侧编辑器添加第一条弹幕，或点击上方「导入 JSON」。</div>`;
  if (!filtered.length) return `<div class="empty-mini">没有匹配「${esc(search)}」的弹幕</div>`;
  return filtered.map(({ item, index }) => {
    const cls = ['lib-row', lib.selected === index ? 'active' : ''].join(' ');
    const text = item.is_emoticon ? `表情：${item.emoticon_name || item.emoticon_unique}${item.msg ? ` + ${item.msg}` : ''}` : item.msg;
    const typeClass = item.is_emoticon ? '' : 'text';
    return `<div class="${cls}" data-action="lib-select" data-index="${index}">
      <span class="lib-index">${String(index + 1).padStart(2, '0')}</span>
      <span class="lib-content ${item.usable ? '' : 'disabled'}">${esc(text || '（空）')}</span>
      ${item.is_emoticon ? `<span class="lib-type">表情</span>` : `<span class="lib-type text">文字</span>`}
      <span class="lib-weight">×${item.weight}</span>
    </div>`;
  }).join('');
}

export function libraryPage(app) {
  const task = activeTask(app);
  const lib = app.lib || {};
  const items = lib.taskId === task.id ? (lib.items || []) : [];
  const usable = items.filter((i) => i.usable).length;
  const selectedItem = lib.selected >= 0 && lib.selected < items.length ? items[lib.selected] : null;
  const draft = app.libDraft || { text: selectedItem?.msg || '', weight: selectedItem?.weight ?? 1 };
  const shareCount = (app.tasks || []).filter((x) => (x.messages_file || '') === (task.messages_file || '')).length;
  return `<div class="page-enter">
    <div class="card glow" style="margin-bottom:14px">
      <div class="card-head" style="margin-bottom:8px">
        <div>
          <div class="card-title">${icon('library')} 当前任务的消息库</div>
          <div class="card-sub mono" title="${esc(task.messages_file)}">${esc(task.messages_file || '')}</div>
        </div>
        <div class="card-actions">
          <span class="badge ${lib.error ? 'red' : lib.dirty ? 'amber' : 'green'}" id="libSaveState">${lib.error ? '加载失败' : lib.dirty ? '保存中…' : '已自动保存'}</span>
          <button class="btn ghost sm" data-action="lib-import">${icon('upload')} 导入 JSON</button>
          <a class="btn ghost sm" href="/api/tasks/${encodeURIComponent(task.id)}/library/export" download>${icon('download')} 导出</a>
          <button class="btn ghost sm" data-action="lib-reload">${icon('refresh')} 刷新</button>
        </div>
      </div>
      <div class="row wrap" style="gap:8px">
        <span class="badge cyan">共 ${items.length} 条</span>
        <span class="badge green">可用 ${usable} 条</span>
        <span class="badge ${items.length > usable ? 'amber' : ''}">停用 ${items.length - usable} 条</span>
        <button class="btn ghost sm" data-action="lib-switch">${icon('folder')} 切换消息文件</button>
        <button class="btn ghost sm" data-action="lib-clone">${icon('copy')} 新建独立副本</button>
        <span class="field-hint" style="margin-left:auto">每个任务可使用独立消息文件；删空后也能正确保存为空列表</span>
      </div>
      ${shareCount > 1 ? `<div class="hint-box warn" style="margin-top:10px">${icon('alert')}<span>当前有 <b>${shareCount}</b> 个任务共用同一个消息文件 <b>${esc((task.messages_file || '').split(/[\\/]/).pop())}</b>。点击「新建独立副本」可为当前任务拆分为独立文件；「切换消息文件」可选择其它 JSON。</span></div>` : ''}
    </div>
    <div class="library-layout">
      <div class="card">
        <div class="card-head">
          <div><div class="card-title">${icon('list')} 弹幕列表</div><div class="card-sub">点击任意条目在右侧编辑，支持文字与直播间表情</div></div>
          <div class="lib-toolbar">
            <input class="input sm" id="libSearch" style="width:180px" placeholder="搜索弹幕…" value="${esc(lib.search || '')}" />
            <button class="btn primary sm" data-action="lib-new">${icon('plus')} 新增</button>
          </div>
        </div>
        <div class="lib-list" id="libList">${libraryRowsHtml(app)}</div>
      </div>
      <div class="card lib-editor">
        <div class="card-head">
          <div><div class="card-title">${icon('edit')} <span id="libEditorTitle">${selectedItem ? `编辑第 ${lib.selected + 1} 条` : '新增弹幕'}</span></div><div class="card-sub">普通账号 20 字，UL20+ 可到 30 字</div></div>
          ${selectedItem?.is_emoticon ? `<span class="badge violet">直播间表情</span>` : `<span class="badge cyan">文字弹幕</span>`}
        </div>
        <div class="stack">
          <div class="field">
            <label class="field-label">弹幕内容</label>
            <textarea class="textarea" id="libText" maxlength="30" placeholder="输入弹幕内容…">${esc(draft.text || '')}</textarea>
            <div class="row between">
              <span class="field-hint">${selectedItem?.is_emoticon ? `表情：${esc(selectedItem.emoticon_name || selectedItem.emoticon_unique)}（${selectedItem.emoticon_combinable ? '可拼接文字' : '仅单独发送'}）` : '必填；空白会被跳过'}</span>
              <span class="composer-count" id="libCount">${(draft.text || '').length}/30</span>
            </div>
            <div class="field-error" data-error-for="libText"></div>
          </div>
          <div class="field">
            <label class="field-label">抽取权重</label>
            <div class="weight-control">
              <button class="icon-btn sm" data-action="lib-weight-dec">${icon('minus')}</button>
              <input class="input sm" id="libWeight" type="number" min="0" max="999" value="${draft.weight ?? 1}" />
              <button class="icon-btn sm" data-action="lib-weight-inc">${icon('plus')}</button>
              <span class="field-hint">权重为 0 表示停用，权重越大越容易被抽到</span>
            </div>
          </div>
          <div class="row" style="margin-top:2px">
            <button class="btn primary grow" data-action="lib-save">${icon('check')} ${selectedItem ? '保存修改' : '加入消息库'}</button>
            ${selectedItem ? `<button class="btn danger" data-action="lib-delete">${icon('trash')} 删除</button>` : ''}
            <button class="btn ghost" data-action="lib-new" title="清空编辑器">${icon('x')}</button>
          </div>
          <div class="hint-box">${icon('info')}<span>修改会即时写入内存并防抖保存到 <b>${esc((task.messages_file || '').split('/').pop())}</b>，看到「已自动保存」即落盘完成。</span></div>
        </div>
      </div>
    </div>
  </div>`;
}

// ============================================================================
// 弹幕工坊
// ============================================================================
export function workshopContentHtml(app) {
  const task = activeTask(app);
  const w = app.workshop && app.workshop.taskId === task.id ? app.workshop : null;
  if (!w) return `<div class="card">${emptyBlock('chart', '正在准备弹幕分析…', '读取本地弹幕归档中')}</div>`;
  const stats = w.stats;
  if (!stats) return `<div class="card">${emptyBlock('chart', '正在准备弹幕分析…', '读取本地弹幕归档中')}</div>`;
  const total = stats.total || 0;
  if (!total) {
    return `<div class="card">${emptyBlock('chart', '还没有采集到弹幕', '在直播间开播时点击「开始采集弹幕」，录制直播时也会自动归档弹幕。采集后会生成密度曲线、词云、高能时刻与活跃榜。')}</div>`;
  }
  const collector = stats.collector || {};
  const highlights = stats.highlights || [];
  return `
    <div class="stats-grid workshop-stats">
      <div class="card stat-card"><div class="stat-ic">${icon('message')}</div><div class="stat-meta"><div class="stat-value">${fmtNumber(stats.total)}</div><div class="stat-label">归档弹幕总数</div></div></div>
      <div class="card stat-card"><div class="stat-ic cyan">${icon('users')}</div><div class="stat-meta"><div class="stat-value">${fmtNumber(stats.unique_users)}</div><div class="stat-label">参与发言人数</div></div></div>
      <div class="card stat-card"><div class="stat-ic violet">${icon('zap')}</div><div class="stat-meta"><div class="stat-value">${fmtNumber(stats.peak_per_minute)}</div><div class="stat-label">峰值弹幕 / 分钟</div></div></div>
      <div class="card stat-card"><div class="stat-ic amber">${icon('sparkles')}</div><div class="stat-meta"><div class="stat-value">${highlights.length}</div><div class="stat-label">高能时间段</div></div></div>
    </div>
    <div class="card density-card glow" style="margin-top:14px">
      <div class="card-head">
        <div><div class="card-title">${icon('chart')} 弹幕密度曲线</div><div class="card-sub">每 ${stats.density?.bucket_seconds || 60} 秒一个统计桶 · 时间范围 ${stats.first_at ? fmtDateTime(stats.first_at) : '—'} ~ ${stats.last_at ? fmtDateTime(stats.last_at) : '—'}</div></div>
        <span class="badge pink">峰值 ${fmtNumber(stats.peak_per_minute)} / 分钟</span>
      </div>
      <div class="chart-wrap"><canvas id="densityChart" height="230"></canvas></div>
    </div>
    <div class="workshop-grid">
      <div class="card">
        <div class="card-head"><div><div class="card-title">${icon('sparkles')} 高频词云</div><div class="card-sub">整句 + 2~4 字短语统计，悬停查看出现次数</div></div><button class="btn ghost sm" data-action="workshop-words-to-lib">${icon('plus')} 高频词加入消息库</button></div>
        <div class="word-cloud" id="wordCloud"></div>
      </div>
      <div class="card">
        <div class="card-head"><div><div class="card-title">${icon('zap')} 高能时刻</div><div class="card-sub">弹幕最密集的时间窗口与代表弹幕</div></div><span class="badge amber">${highlights.length} 段</span></div>
        <div class="highlight-list">
          ${highlights.length ? highlights.map((hl, idx) => `<div class="highlight-item">
            <div class="highlight-num">${idx + 1}</div>
            <div class="highlight-body">
              <div class="highlight-time">${fmtClock(hl.start)} – ${fmtClock(hl.end)} <span class="badge pink">${hl.count} 条</span> <button class="btn ghost sm" data-action="highlight-to-lib" data-start="${hl.start}" data-end="${hl.end}">${icon('plus')} 加入消息库</button></div>
              <div class="highlight-samples">${(hl.samples || []).slice(0, 6).map((t) => `<span class="sample-chip" title="${esc(t)}">${esc(t)}</span>`).join('')}</div>
            </div>
          </div>`).join('') : `<div class="empty-mini">弹幕数量还不足以形成高能窗口</div>`}
        </div>
      </div>
      <div class="card">
        <div class="card-head"><div><div class="card-title">${icon('users')} 活跃发言榜</div><div class="card-sub">按发言条数排序</div></div></div>
        <div class="sender-list">
          ${(stats.top_senders || []).map((sender, idx) => {
            const max = stats.top_senders[0]?.count || 1;
            return `<div class="sender-row"><span class="sender-rank ${idx < 3 ? 'top' : ''}">${idx + 1}</span><div class="sender-body"><div class="sender-line"><span class="sender-name">${esc(sender.nickname)}</span><span class="sender-count">${sender.count} 条</span></div><div class="sender-bar"><i style="width:${Math.max(4, Math.round((sender.count / max) * 100))}%"></i></div></div></div>`;
          }).join('') || '<div class="empty-mini">暂无发言数据</div>'}
        </div>
      </div>
      <div class="card">
        <div class="card-head">
          <div><div class="card-title">${icon('clock')} 最新弹幕</div><div class="card-sub">本地归档最近 ${Math.min(40, (stats.sample || []).length)} 条</div></div>
          <div class="row">
            <a class="btn ghost sm" href="/api/tasks/${encodeURIComponent(task.id)}/workshop/export?format=csv" download>${icon('download')} CSV</a>
            <a class="btn ghost sm" href="/api/tasks/${encodeURIComponent(task.id)}/workshop/export?format=srt" download>${icon('download')} SRT</a>
            <a class="btn ghost sm" href="/api/tasks/${encodeURIComponent(task.id)}/workshop/export?format=json" download>${icon('download')} JSON</a>
          </div>
        </div>
        <div class="live-archive-list">
          ${(stats.sample || []).map((row) => `<div class="archive-row"><span class="archive-time">${fmtClock(row.captured_at)}</span><div class="archive-text"><span class="archive-name">${esc(row.nickname || '匿名')}</span>${esc(row.text)}</div></div>`).join('') || '<div class="empty-mini">暂无弹幕</div>'}
        </div>
      </div>
    </div>`;
}

export function workshopPage(app) {
  const task = activeTask(app);
  const w = app.workshop && app.workshop.taskId === task.id ? app.workshop : null;
  const collector = (w?.stats?.collector) || app.collector || {};
  const running = !!collector.running;
  const manual = !!collector.manual;
  const captured = collector.captured || 0;
  const totalArchived = collector.total_archived ?? w?.stats?.total ?? 0;
  return `<div class="page-enter">
    <div class="card glow workshop-hero">
      <div class="workshop-hero-left">
        <div class="collector-orb ${running ? 'on' : ''}">${icon('live')}</div>
        <div>
          <div class="workshop-title">${running ? '正在采集当前直播间弹幕' : '弹幕归档采集未开启'}</div>
          <div class="workshop-sub" id="collectorStatus">
            ${running ? `每 3 秒抓取一次 · 本次已捕获 ${captured} 条 · 本地归档共 ${fmtNumber(totalArchived)} 条${collector.error ? ` · ${esc(collector.error)}` : ''}` : `本地归档共 ${fmtNumber(totalArchived)} 条 · 录制直播时会自动归档弹幕`}
          </div>
        </div>
      </div>
      <div class="card-actions">
        <button class="btn ${manual ? 'danger' : 'primary'}" data-action="toggle-collect">${icon(manual ? 'stop' : 'play')} ${manual ? '停止采集' : '开始采集弹幕'}</button>
        <button class="btn ghost sm" data-action="workshop-refresh">${icon('refresh')} 刷新</button>
        <button class="btn ghost sm danger" data-action="workshop-clear">${icon('trash')} 清空</button>
      </div>
    </div>
    <div id="workshopContent">${workshopContentHtml(app)}</div>
  </div>`;
}

// ============================================================================
// 录播中心
// ============================================================================
export function activeRecordsHtml(app) {
  const active = (app.records || []).filter((r) => ['recording', 'stopping'].includes(r.status));
  if (!active.length) return '';
  return `<div class="active-records">${active.map((rec) => {
    const files = rec.files || [];
    const elapsed = Math.max(0, (rec.ended_at || Date.now() / 1000) - rec.started_at);
    return `<div class="rec-active-card">
      <div class="row between"><span class="rec-pulse">${rec.status === 'stopping' ? '正在收尾' : '录制中'}</span><span class="badge pink">${esc(rec.quality || '原画')}</span></div>
      <div class="rec-title">${esc(rec.title || '直播录制')}</div>
      <div class="rec-meta"><span>${esc(rec.anchor || '')}</span><span>房间 ${rec.room_id}</span>${rec.auto ? '<span class="badge violet">自动录播</span>' : ''}</div>
      <div class="rec-metrics">
        <div class="rec-metric"><div class="v" data-elapsed="${rec.started_at}">${fmtDuration(elapsed)}</div><div class="k">录制时长</div></div>
        <div class="rec-metric"><div class="v">${fmtBytes(rec.total_bytes)}</div><div class="k">已写入大小</div></div>
        <div class="rec-metric"><div class="v">${files.length}</div><div class="k">分段数</div></div>
      </div>
      <div class="rec-file-chips">${files.slice(-4).map((f) => `<span class="rec-file-chip">${esc(f.name)} · ${fmtBytes(f.bytes)}</span>`).join('') || '<span class="field-hint">等待第一个分段写入…</span>'}</div>
      <div class="row" style="margin-top:12px">
        <button class="btn danger sm grow" data-action="stop-record" data-id="${rec.id}">${icon('stop')} 停止录制</button>
        <button class="btn ghost sm" data-action="open-path" data-path="${esc(rec.dir)}">${icon('folder')} 目录</button>
      </div>
    </div>`;
  }).join('')}</div>`;
}

export function recordListHtml(app) {
  const records = app.records || [];
  if (!records.length) return emptyBlock('record', '还没有录制记录', '开启「监听开播 + 自动录播」后，主播开播会自动开始分段录制；也可以点击上方「开始录制」手动录制当前直播。');
  return `<div class="record-list">${records.map((rec) => {
    const active = ['recording', 'stopping'].includes(rec.status);
    const files = rec.files || rec.segments || [];
    const statusBadge = rec.status === 'done' ? '<span class="badge green">已完成</span>' : rec.status === 'error' ? `<span class="badge red" title="${esc(rec.error || '')}">录制异常</span>` : active ? '<span class="badge pink">录制中</span>' : '<span class="badge amber">已中断</span>';
    return `<div class="record-row">
      <div class="record-thumb">${icon('play')}<span class="dur">${fmtDuration(rec.duration)}</span></div>
      <div class="record-main">
        <div class="record-title">${esc(rec.title || '直播录制')}${rec.auto ? ' <span class="badge violet">自动</span>' : ''}</div>
        <div class="record-sub">${statusBadge}<span>${esc(rec.anchor || '未知主播')}</span><span>${fmtDateTime(rec.started_at)}</span><span>${fmtBytes(rec.total_bytes)}</span><span>${files.length} 个分段</span><span>${esc(rec.quality || '原画')}</span>${rec.error ? `<span style="color:#ff9cae">${esc(rec.error.slice(0, 40))}</span>` : ''}</div>
      </div>
      <div class="record-actions">
        <button class="btn ghost sm" data-action="open-replay" data-id="${rec.id}" ${active ? 'disabled' : ''}>${icon('play')} 回放</button>
        <button class="btn ghost sm icon-only" data-action="open-path" data-path="${esc(rec.dir)}" title="打开录制目录">${icon('folder')}</button>
      </div>
    </div>`;
  }).join('')}</div>`;
}

export function recordsPage(app) {
  const task = activeTask(app);
  const rec = task.recording;
  const records = app.records || [];
  return `<div class="page-enter">
    <div class="card glow">
      <div class="records-top" style="margin-bottom:0">
        <div class="records-title-wrap">
          <div class="collector-orb ${rec ? 'on' : ''}">${icon('record')}</div>
          <div>
            <div class="workshop-title">${rec ? `正在录制：${esc(rec.title || '当前直播')}` : '直播录播工作台'}</div>
            <div class="workshop-sub">${rec ? `已录制 ${fmtDuration(Date.now() / 1000 - rec.started_at)} · ${fmtBytes(rec.total_bytes)} · ${(rec.files || []).length} 个分段` : '手动录制当前直播间，或开启自动录播：监听开播后自动分段录制并归档弹幕，下播自动停止'}</div>
          </div>
        </div>
        <div class="card-actions">
          ${rec
            ? `<button class="btn danger" data-action="stop-record" data-id="${rec.id}">${icon('stop')} 停止录制</button>`
            : `<button class="btn primary" data-action="start-record">${icon('record')} 开始录制当前直播</button>`}
          <button class="btn ghost" data-action="open-target" data-target="recordings">${icon('folder')} 录播目录</button>
        </div>
      </div>
      <div class="records-control-grid">
        <label class="switch"><input type="checkbox" data-task-field="monitor" ${task.monitor ? 'checked' : ''}/><span class="switch-track"></span><span class="switch-label">监听开播</span></label>
        <label class="switch"><input type="checkbox" data-task-field="auto_record" ${task.auto_record ? 'checked' : ''}/><span class="switch-track"></span><span class="switch-label">自动录播</span></label>
        <label class="ctrl-inline">录播清晰度
          <select class="select" data-task-select="record_qn">
            ${[[10000, '原画'], [400, '蓝光'], [250, '超清'], [150, '高清'], [80, '流畅']].map(([value, label]) => `<option value="${value}" ${Number(task.record_qn) === value ? 'selected' : ''}>${label}</option>`).join('')}
          </select>
        </label>
        <span class="field-hint">每 ${app.settings?.record_segment_minutes || 30} 分钟自动分段 · 可在「账号设置」修改分段时长</span>
      </div>
    </div>
    <div id="activeRecords" style="margin-top:14px">${activeRecordsHtml(app)}</div>
    <div class="card">
      <div class="card-head">
        <div><div class="card-title">${icon('list')} 录制历史</div><div class="card-sub">共 ${records.length} 条记录 · 回放支持弹幕同步与高能时间轴</div></div>
        <div class="card-actions">
          <button class="btn ghost sm" data-action="records-refresh">${icon('refresh')} 刷新列表</button>
        </div>
      </div>
      <div id="recordList">${recordListHtml(app)}</div>
    </div>
  </div>`;
}

// ============================================================================
// 下载追更
// ============================================================================
export function parseResultHtml(app) {
  const parsed = app.dl?.parse;
  if (!parsed) return '';
  const selectedQuality = app.dl.quality || 'best';
  const qualitySeg = `<div class="seg">${QUALITY_OPTIONS.map(([value, label]) => `<button class="seg-btn ${selectedQuality === value ? 'active' : ''}" data-action="dl-quality" data-value="${value}">${label}</button>`).join('')}</div>`;
  if (parsed.kind === 'season') {
    const season = parsed.season || {};
    return `<div class="dl-parse-result">
      <div class="dl-video-head">
        ${season.cover ? `<img class="dl-cover" src="${esc(season.cover)}" referrerpolicy="no-referrer" alt=""/>` : ''}
        <div style="flex:1;min-width:0">
          <div class="dl-title">${esc(season.title || '合集')}</div>
          <div class="dl-meta"><span class="badge cyan">合集</span><span>共 ${season.total || 0} 集</span><span>最新预览 ${Math.min(12, (parsed.archives || []).length)} 集</span></div>
          <div class="dl-options">${qualitySeg}<label class="switch"><input type="checkbox" id="dlSubLatest" ${app.dl.subscribeLatest ? 'checked' : ''}/><span class="switch-track"></span><span class="switch-label">订阅时下载最新一集</span></label></div>
        </div>
      </div>
      <div class="dl-pages">${(parsed.archives || []).slice(0, 10).map((a) => `<span class="sample-chip" title="${esc(a.title)}">${esc(a.title.length > 18 ? `${a.title.slice(0, 18)}…` : a.title)}</span>`).join('')}</div>
      <div class="row" style="margin-top:12px">
        <button class="btn primary" data-action="dl-subscribe-season" data-mid="${season.mid}" data-sid="${season.season_id}">${icon('heart')} 订阅合集追更</button>
        <span class="field-hint">新视频发布后会自动加入下载队列</span>
      </div>
    </div>`;
  }
  const video = parsed.video || {};
  const pages = parsed.pages || [];
  const selected = app.dl.selectedPages || new Set();
  return `<div class="dl-parse-result">
    <div class="dl-video-head">
      ${video.cover ? `<img class="dl-cover" src="${esc(video.cover)}" referrerpolicy="no-referrer" alt=""/>` : ''}
      <div style="flex:1;min-width:0">
        <div class="dl-title">${esc(video.title || '')}</div>
        <div class="dl-meta"><span class="badge pink">${esc(video.bvid || '')}</span><span>UP：${esc(video.owner_name || '未知')}</span><span>${fmtDuration(video.duration)}</span><span>${pages.length} 个分 P</span></div>
        ${parsed.season ? `<div class="hint-box" style="margin-top:8px">${icon('layers')}<span>该视频属于合集《${esc(parsed.season.title || '')}》（共 ${parsed.season.ep_count || '?'} 集）<button class="btn cyan sm" style="margin-left:8px" data-action="dl-subscribe-season" data-mid="${parsed.season.mid}" data-sid="${parsed.season.season_id}">订阅合集追更</button></span></div>` : ''}
      </div>
    </div>
    ${pages.length > 1 ? `<div class="row between" style="margin-top:12px"><span class="field-label">选择分 P（已选 ${selected.size} / ${pages.length}）</span><div class="row"><button class="btn ghost sm" data-action="dl-pages-all">全选</button><button class="btn ghost sm" data-action="dl-pages-none">清空</button></div></div>
      <div class="dl-pages">${pages.map((p) => `<label class="page-chip ${selected.has(p.index) ? 'on' : ''}"><input type="checkbox" data-dl-page="${p.index}" ${selected.has(p.index) ? 'checked' : ''}/><span title="${esc(p.title || '')}">P${p.index} ${esc(p.title || '')}</span></label>`).join('')}</div>` : ''}
    <div class="dl-options">
      ${qualitySeg}
      <label class="ctrl-inline">账号
        <select class="select" id="dlAccount" style="min-width:130px">
          <option value="">当前任务 Cookie</option>
          ${(app.accounts || []).map((a) => `<option value="${a.id}" ${app.dl.accountId === a.id ? 'selected' : ''}>${esc(a.display_name)}</option>`).join('')}
        </select>
      </label>
    </div>
    <div class="row" style="margin-top:12px">
      <button class="btn primary" data-action="dl-start">${icon('download')} 加入下载队列</button>
      <span class="field-hint">${selectedQuality === 'audio' ? '仅下载音频并转为 192kbps MP3' : '自动下载 DASH 视频 + 音频并合并 MP4'}</span>
    </div>
  </div>`;
}

export function downloadsQueueHtml(app) {
  const jobs = app.downloads || [];
  if (!jobs.length) return `<div class="empty-mini">还没有下载任务，解析视频链接后点击「加入下载队列」</div>`;
  return jobs.map((job) => {
    const active = ['queued', 'running'].includes(job.status);
    const statusLabel = { queued: '排队中', running: job.phase || '下载中', done: '已完成', error: '失败', cancelled: '已取消', interrupted: '已中断' }[job.status] || job.status;
    const statusClass = job.status === 'done' ? 'green' : job.status === 'error' ? 'red' : job.status === 'running' ? 'pink' : 'amber';
    const pct = Math.round((Number(job.progress) || 0) * 100);
    return `<div class="dl-job ${job.status === 'error' ? 'err' : ''}">
      ${job.cover ? `<img class="dl-job-cover" src="${esc(job.cover)}" referrerpolicy="no-referrer" alt=""/>` : `<div class="dl-job-cover"></div>`}
      <div class="dl-job-body">
        <div class="dl-job-title">${esc(job.title || job.bvid || '视频下载')}</div>
        <div class="dl-job-meta">
          <span class="badge ${statusClass}">${esc(statusLabel)}</span>
          <span>${esc(job.quality_label || job.quality || '')}</span>
          ${job.bvid ? `<span class="mono">${esc(job.bvid)}</span>` : ''}
          ${job.total_pages > 1 ? `<span>P${job.page}</span>` : ''}
          ${job.status === 'running' ? `<span class="num">${pct}%</span>${job.speed ? `<span>${esc(job.speed)}</span>` : ''}${job.eta ? `<span>剩余 ${esc(job.eta)}</span>` : ''}` : ''}
          ${job.status === 'done' ? `<span>${fmtBytes(job.size)}</span>` : ''}
        </div>
        ${active ? `<div class="progress"><i style="width:${Math.max(2, pct)}%"></i></div>` : ''}
        ${job.status === 'done' && job.filename ? `<div class="dl-filename" title="${esc(job.filename)}">${esc(job.filename.split(/[\\/]/).pop())}</div>` : ''}
        ${job.error ? `<div class="field-error show">${esc(job.error)}</div>` : ''}
      </div>
      <div class="dl-job-actions">
        ${active ? `<button class="icon-btn sm danger" data-action="dl-cancel" data-id="${job.id}" title="取消">${icon('x')}</button>` : ''}
        ${job.status === 'done' && job.filename ? `<button class="icon-btn sm" data-action="open-path" data-path="${esc(job.filename)}" title="打开文件">${icon('folder')}</button>` : ''}
        ${!active ? `<button class="icon-btn sm" data-action="dl-remove" data-id="${job.id}" title="移除记录">${icon('trash')}</button>` : ''}
      </div>
    </div>`;
  }).join('');
}

export function subscriptionsHtml(app) {
  const subs = app.subscriptions || [];
  if (!subs.length) return `<div class="empty-mini">还没有追更订阅。解析视频或合集链接后，可订阅合集或分 P 视频的更新。</div>`;
  return subs.map((sub) => {
    const kindLabel = sub.kind === 'season' ? '合集' : '多 P';
    return `<div class="sub-row">
      ${sub.cover ? `<img class="dl-job-cover" src="${esc(sub.cover)}" referrerpolicy="no-referrer" alt=""/>` : `<div class="dl-job-cover"></div>`}
      <div class="sub-body">
        <div class="sub-title">${esc(sub.title || (sub.kind === 'season' ? `合集 ${sub.season_id}` : sub.bvid))}</div>
        <div class="sub-meta">
          <span class="badge violet">${kindLabel}</span>
          <span>${esc(sub.quality || 'best')}</span>
          <span>${sub.enabled ? '追更中' : '已暂停'}</span>
          <span>检查于 ${sub.last_check ? fmtRelative(sub.last_check) : '尚未'}</span>
          ${sub.last_new_at ? `<span class="badge green">上次更新 ${fmtRelative(sub.last_new_at)}</span>` : ''}
          ${sub.last_error ? `<span style="color:#ff9cae" title="${esc(sub.last_error)}">${esc(sub.last_error.slice(0, 26))}</span>` : ''}
        </div>
      </div>
      <div class="sub-actions">
        <button class="icon-btn sm" data-action="sub-check" data-id="${sub.id}" title="立即检查更新">${icon('refresh')}</button>
        <label class="switch" title="启用 / 暂停追更"><input type="checkbox" data-sub-toggle="${sub.id}" ${sub.enabled ? 'checked' : ''}/><span class="switch-track"></span></label>
        <button class="icon-btn sm danger" data-action="sub-delete" data-id="${sub.id}" title="删除订阅">${icon('trash')}</button>
      </div>
    </div>`;
  }).join('');
}

export function downloadsPage(app) {
  const parsed = app.dl?.parse;
  return `<div class="page-enter downloads-layout">
    <div class="dl-col">
      <div class="card glow dl-parse-card">
        <div class="card-head">
          <div><div class="card-title">${icon('download')} 新建下载</div><div class="card-sub">支持 BV 号、视频链接、b23.tv 短链、多 P 视频与合集链接 · 原生下载不依赖 yt-dlp</div></div>
          <span class="badge cyan">内置 ffmpeg</span>
        </div>
        <div class="dl-input-row">
          <input class="input" id="dlUrl" placeholder="粘贴 B 站视频链接、BV 号或合集链接…" value="${esc(app.dl?.url || '')}" />
          <button class="btn primary" data-action="dl-parse">${icon('search')} 解析</button>
          ${parsed ? `<button class="btn ghost icon-only" data-action="dl-clear-parse" title="清除解析结果">${icon('x')}</button>` : ''}
        </div>
        <div class="hint-box" style="margin-top:10px">${icon('info')}<span>清晰度上限取决于当前 Cookie 对应账号：未登录通常 480P，登录后可到 1080P，大会员支持更高画质。</span></div>
        <div id="dlParseResult">${parseResultHtml(app)}</div>
      </div>
      <div class="card">
        <div class="card-head">
          <div><div class="card-title">${icon('list')} 下载队列</div><div class="card-sub">最多同时处理 2 个任务；完成后自动合并为 MP4 / 转为 MP3</div></div>
          <div class="card-actions">
            <span class="badge pink" id="dlCount">${(app.downloads || []).length} 个任务</span>
            <button class="btn ghost sm" data-action="open-target" data-target="downloads">${icon('folder')} 下载目录</button>
          </div>
        </div>
        <div class="dl-queue-list" id="dlQueueList">${downloadsQueueHtml(app)}</div>
      </div>
    </div>
    <div class="dl-col">
      <div class="card glow cyan">
        <div class="card-head">
          <div><div class="card-title">${icon('heart')} 追更订阅</div><div class="card-sub">订阅合集或分 P 视频，定时检查新内容并自动下载</div></div>
          <button class="btn ghost sm" data-action="sub-check-all">${icon('refresh')} 检查全部</button>
        </div>
        <div class="sub-list" id="subList">${subscriptionsHtml(app)}</div>
        <div class="hint-box" style="margin-top:12px">${icon('sparkles')}<span>使用方法：在上方粘贴视频或合集链接并解析，若视频属于合集会出现「订阅合集追更」；合集链接可直接订阅。</span></div>
      </div>
    </div>
  </div>`;
}

// ============================================================================
// 表情库
// ============================================================================
export function emoContentHtml(app) {
  const task = activeTask(app);
  const data = app.emoticons && app.emoticons.taskId === task.id ? app.emoticons.data : null;
  if (!data) return `<div class="card">${emptyBlock('smile', '还未加载表情', '点击上方「拉取表情」获取当前直播间专属表情与可用权限')}</div>`;
  if (data.loading && !(data.packages || []).length) {
    return `<div class="card">${emptyBlock('smile', '正在拉取表情…', data.status || '获取表情列表并缓存图片中')}</div>`;
  }
  const packages = data.packages || [];
  if (!packages.length) {
    return `<div class="card">${emptyBlock('smile', '没有可用表情', data.status || '当前直播间没有拉取到表情包，或 Cookie 已失效')}</div>`;
  }
  let pkgId = app.emoticons.pkgId;
  let pkg = packages.find((p) => p.pkg_id === pkgId);
  if (!pkg) pkg = packages[0];
  const emojis = pkg.emoticons || [];
  return `<div class="emo-layout">
    <div class="card tight">
      <div class="field-label" style="padding:2px 4px 8px">表情包（${packages.length}）</div>
      <div class="emo-pkgs">
        ${packages.map((p) => `<button class="emo-pkg-btn ${p.pkg_id === pkg.pkg_id ? 'active' : ''}" data-action="emo-pkg" data-id="${p.pkg_id}">
          <span class="emo-pkg-name">${esc(p.name || `表情包 ${p.pkg_id}`)}</span><span class="emo-pkg-count">${(p.emoticons || []).length}</span>
        </button>`).join('')}
      </div>
    </div>
    <div class="card">
      <div class="card-head">
        <div><div class="card-title">${icon('smile')} ${esc(pkg.name || '表情包')} <span class="badge ${pkg.perm ? 'green' : 'amber'}">${pkg.perm ? '全部可用' : '部分未解锁'}</span></div><div class="card-sub">${esc(data.status || '')}</div></div>
        <button class="btn ghost sm" data-action="emo-export" data-id="${pkg.pkg_id}">${icon('download')} 导出本包</button>
      </div>
      <div class="emo-grid">
        ${emojis.map((emo) => `<div class="emo-card ${emo.perm ? '' : 'locked'}">
          ${emo.perm ? '' : `<span class="emo-lock-tag">${icon('lock')}</span>`}
          ${emo.has_image ? `<img class="emo-img" src="${esc(emo.image_url)}" loading="lazy" alt="${esc(emo.name)}"/>` : `<div class="emo-fallback">${esc(emo.emoji || '😶')}</div>`}
          <div class="emo-name" title="${esc(emo.name)}">${esc(emo.name || emo.unique)}</div>
          <div class="emo-hover">
            ${emo.perm
              ? `<button class="btn primary" data-action="emo-add" data-unique="${esc(emo.unique)}">${icon('plus')} 消息库</button>
                 <button class="btn ghost" data-action="emo-send" data-unique="${esc(emo.unique)}">${icon('send')} 发送</button>`
              : `<div class="lock-text">${esc(emo.unlock_text || '未解锁')}</div>`}
          </div>
        </div>`).join('')}
      </div>
    </div>
  </div>`;
}

export function emoticonsPage(app) {
  const task = activeTask(app);
  const data = app.emoticons && app.emoticons.taskId === task.id ? app.emoticons.data : null;
  return `<div class="page-enter">
    <div class="card glow" style="margin-bottom:14px">
      <div class="card-head" style="margin-bottom:6px">
        <div><div class="card-title">${icon('smile')} 直播间专属表情</div><div class="card-sub">表情可用权限与当前账号绑定；拉取后会缓存图片到本地，可用于速发或加入消息库</div></div>
        <div class="card-actions">
          <button class="btn primary" data-action="emo-fetch">${icon('refresh')} 拉取表情</button>
          <button class="btn ghost sm" data-action="emo-fetch" data-force="1">${icon('refresh')} 强制刷新</button>
        </div>
      </div>
      <div class="field-hint" id="emoStatus">${esc(data?.status || '尚未拉取表情，点击「拉取表情」即可加载当前直播间的专属表情。')}</div>
    </div>
    <div id="emoContent">${emoContentHtml(app)}</div>
  </div>`;
}

// ============================================================================
// 账号设置
// ============================================================================
export function accountsHtml(app) {
  const accounts = app.accounts || [];
  if (!accounts.length) return `<div class="empty-mini">还没有保存账号。你可以手动粘贴 Cookie 添加，或使用扫码登录自动创建。</div>`;
  return accounts.map((acc) => {
    const st = acc.cookie_state || {};
    const hue = hashHue(acc.display_name || acc.id);
    const cls = cookieClass(st);
    const stateLabel = st.label || '未验证';
    return `<div class="account-row">
      <div class="account-avatar" style="--hue:${hue}">${esc((acc.display_name || 'A').slice(0, 1).toUpperCase())}</div>
      <div class="account-main">
        <div class="account-name">${esc(acc.display_name || '未命名账号')}<span class="badge ${cls === 'valid' ? 'green' : cls === 'bad' ? 'red' : cls === 'warn' ? 'amber' : ''}">${esc(stateLabel)}</span>${acc.uid ? `<span class="field-hint">UID ${esc(acc.uid)}</span>` : ''}</div>
        <div class="account-sub">${esc(st.detail || st.message || '尚未验证')}${st.checked_at ? ` · 验证于 ${fmtClock(st.checked_at, true)}` : ''}</div>
      </div>
      <div class="account-actions">
        <button class="icon-btn sm" data-action="account-verify" data-id="${acc.id}" title="验证登录态">${icon('check')}</button>
        <button class="icon-btn sm" data-action="account-qr" data-id="${acc.id}" title="扫码更新 Cookie">${icon('command')}</button>
        <button class="icon-btn sm" data-action="account-edit" data-id="${acc.id}" title="编辑账号">${icon('edit')}</button>
        <button class="icon-btn sm danger" data-action="account-delete" data-id="${acc.id}" title="删除账号">${icon('trash')}</button>
      </div>
    </div>`;
  }).join('');
}

export function settingsPage(app) {
  const s = app.settings || {};
  const task = activeTask(app);
  const overlayUrl = `${window.location.origin}/overlay?task=${encodeURIComponent(task.id || '')}`;
  const settingNumber = (key, label, desc, min, max, step) => `<div class="setting-row">
    <div class="setting-info"><div class="setting-name">${label}</div><div class="setting-desc">${desc}</div><div class="setting-error" data-error-for="${key}"></div></div>
    <div class="setting-control"><input class="input sm" type="number" min="${min}" max="${max}" step="${step}" value="${s[key]}" data-setting-number="${key}" /></div>
  </div>`;
  return `<div class="page-enter settings-layout">
    <div class="stack">
      <div class="card glow">
        <div class="card-head">
          <div><div class="card-title">${icon('users')} 账号库</div><div class="card-sub">保存多个 B 站账号；在任务顶部点击 Cookie 即可从账号库选择并绑定</div></div>
          <div class="card-actions">
            <button class="btn ghost sm" data-action="account-add-qr">${icon('command')} 扫码新增</button>
            <button class="btn primary sm" data-action="account-add">${icon('plus')} 新增账号</button>
          </div>
        </div>
        <div class="account-list" id="accountList">${accountsHtml(app)}</div>
        <div class="hint-box" style="margin-top:12px">${icon('info')}<span>账号 Cookie 只保存在本机 <b>config.json</b>。如果关闭「保存 Cookie」，写盘时会自动剔除任务与账号库里的 Cookie（内存中本次运行仍可使用）。</span></div>
      </div>
      <div class="card">
        <div class="card-head"><div><div class="card-title">${icon('monitor')} OBS 叠加层与迷你窗</div><div class="card-sub">给 OBS 浏览器源或直播画面使用的透明叠加页</div></div></div>
        <div class="hint-box pink">${icon('sparkles')}<span>在 OBS 中添加「浏览器源」，尺寸建议 <b>1920 × 1080</b>，宽度/高度留空或填满，背景默认透明。会实时显示当前任务状态与最近发送的弹幕。</span></div>
        <div class="overlay-url-box">
          <input class="input mono" id="overlayUrl" readonly value="${esc(overlayUrl)}" />
          <button class="btn primary" data-action="copy-overlay">${icon('copy')} 复制</button>
          <button class="btn ghost" data-action="preview-overlay">${icon('external')} 预览</button>
        </div>
        <div class="row" style="margin-top:12px">
          <button class="btn ghost sm" data-action="open-mini">${icon('monitor')} 打开迷你控制窗</button>
          <button class="btn ghost sm" data-action="open-mini-obs">${icon('refresh')} 复制叠加层地址（当前任务）</button>
        </div>
      </div>
    </div>
    <div class="stack">
      <div class="card">
        <div class="card-head"><div><div class="card-title">${icon('settings')} 全局设置</div><div class="card-sub">修改即时生效并防抖保存</div></div></div>
        <div class="setting-list">
          <div class="setting-row">
            <div class="setting-info"><div class="setting-name">保存 Cookie 到配置文件</div><div class="setting-desc">关闭后写盘时剔除任务与账号库里的 Cookie，适合共享电脑</div></div>
            <label class="switch"><input type="checkbox" data-setting-toggle="save_cookie" ${s.save_cookie ? 'checked' : ''}/><span class="switch-track"></span></label>
          </div>
          ${settingNumber('timeout_seconds', '网络请求超时（秒）', '1–30 秒，影响检测直播间、发送与拉取表情', 1, 30, 0.5)}
          ${settingNumber('history_interval_seconds', '实时弹幕刷新间隔（秒）', '1–60 秒，修改后会立即重启实时弹幕连接', 1, 60, 0.5)}
          ${settingNumber('monitor_interval_seconds', '开播监控间隔（秒）', '10–600 秒；开启监听/自动录播的任务按此频率检查开播', 10, 600, 5)}
          ${settingNumber('record_segment_minutes', '录播分段时长（分钟）', '5–720 分钟，下一个录制任务生效', 5, 720, 5)}
          <div class="setting-row">
            <div class="setting-info"><div class="setting-name">录播保存目录</div><div class="setting-desc">相对路径保存在应用目录下；当前：<span class="mono">${esc(s.recordings_path || '')}</span></div><div class="setting-error" data-error-for="recordings_dir"></div></div>
            <div class="setting-control wide"><input class="input sm" type="text" value="${esc(s.recordings_dir || 'recordings')}" data-setting-text="recordings_dir" /></div>
          </div>
        </div>
        <div class="row wrap" style="margin-top:12px">
          <button class="btn ghost sm" data-action="open-target" data-target="recordings">${icon('folder')} 录播目录</button>
          <button class="btn ghost sm" data-action="open-target" data-target="downloads">${icon('folder')} 下载目录</button>
          <button class="btn ghost sm" data-action="open-target" data-target="data">${icon('folder')} 数据目录</button>
          <button class="btn ghost sm" data-action="open-target" data-target="logs">${icon('folder')} 日志目录</button>
        </div>
      </div>
      <div class="card glow cyan">
        <div class="card-head"><div><div class="card-title">${icon('sparkles')} 关于 BiliGo</div><div class="card-sub">B 站直播助手 / 录播工作台</div></div><span class="badge pink">v${esc(app.settings?.version || '4.0.1')}</span></div>
        <div class="about-grid">
          <div class="about-chip"><div class="k">技术基线</div><div class="v">Python 标准库 + 本地 Web UI</div></div>
          <div class="about-chip"><div class="k">界面渲染</div><div class="v">Microsoft Edge 应用窗口</div></div>
          <div class="about-chip"><div class="k">第三方 Python 依赖</div><div class="v">0 个（仅内置 ffmpeg）</div></div>
          <div class="about-chip"><div class="k">本地服务</div><div class="v num">127.0.0.1:${esc(app.settings?.port || '')}</div></div>
        </div>
        <div class="hint-box" style="margin-top:12px">${icon('info')}<span>快捷键：<b>Ctrl + K</b> 打开命令面板 · <b>Esc</b> 关闭弹窗 / 命令面板。所有数据保存在应用目录，整个文件夹可拷贝带走。</span></div>
      </div>
    </div>
  </div>`;
}

// ============================================================================
// 运行日志
// ============================================================================
export function logsHtml(app) {
  const ui = app.logsUi || {};
  const filter = ui.filter || 'all';
  const search = (ui.search || '').trim().toLowerCase();
  const logs = (app.logs || []).filter((entry) => {
    if (filter !== 'all' && entry.level !== filter) return false;
    if (search && !(entry.message || '').toLowerCase().includes(search)) return false;
    return true;
  }).slice(-800);
  if (!logs.length) return `<div class="empty-mini">暂无日志输出</div>`;
  return logs.map((entry) => `<div class="log-line ${esc(entry.level || 'info')}">
    <span class="log-time">${esc(entry.clock || fmtClock(entry.at, true))}</span>
    <span class="log-lv ${esc(entry.level || 'info')}">${esc(entry.level || 'info')}</span>
    <span class="log-msg">${esc(entry.message || '')}</span>
  </div>`).join('');
}

export function logsPage(app) {
  const ui = app.logsUi || {};
  const filter = ui.filter || 'all';
  const filters = [['all', '全部'], ['info', 'INFO'], ['success', 'SUCCESS'], ['warning', 'WARN'], ['error', 'ERROR']];
  return `<div class="page-enter">
    <div class="logs-toolbar">
      <div class="seg">${filters.map(([value, label]) => `<button class="seg-btn ${filter === value ? 'active' : ''}" data-action="log-filter" data-value="${value}">${label}</button>`).join('')}</div>
      <input class="input sm" id="logSearch" style="width:220px" placeholder="搜索日志…" value="${esc(ui.search || '')}" />
      <label class="switch" style="margin-left:4px"><input type="checkbox" id="logAutoscroll" ${ui.autoscroll !== false ? 'checked' : ''}/><span class="switch-track"></span><span class="switch-label">自动滚动</span></label>
      <span class="spacer"></span>
      <span class="pill-counter" id="logCount">${(app.logs || []).length} 条</span>
      <button class="btn ghost sm" data-action="logs-clear-view">${icon('trash')} 清空显示</button>
      <a class="btn ghost sm" href="/api/logs/download" download>${icon('download')} 下载日志文件</a>
    </div>
    <div class="logs-terminal" id="logsTerminal">${logsHtml(app)}</div>
  </div>`;
}
