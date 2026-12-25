// 弹窗模块：Cookie / 扫码登录 / 文件选择 / 表情选择 / 账号编辑 / 命令面板 / 录播回放。
import {
  $, $$, api, esc, icon, openModal, closeTopModal, confirmDialog, toast, copyText,
  fmtClock, fmtDateTime, fmtDuration, fmtBytes, fmtNumber, fmtRelative, hashHue,
} from './core.js';
import { renderTimeline } from './charts.js';
import { DanmakuCanvasRenderer } from './danmaku.js';

// ============================================================================
// Cookie 弹窗
// ============================================================================
export function openCookieModal(app) {
  const task = app.task();
  if (!task) return;
  const st = task.cookie_state || {};
  const accounts = app.accounts || [];
  const modal = openModal({
    title: 'Cookie 与账号',
    subtitle: `当前任务「${task.name}」· 房间 ${task.room_id}`,
    size: 'lg',
    body: `
      <div class="stack">
        <div class="row wrap">
          <span class="badge ${st.state === 'valid' ? 'green' : st.state === 'expired' || st.state === 'malformed' ? 'red' : 'amber'}">${esc(st.label || '未验证')}</span>
          <span class="field-hint">${esc(st.detail || st.message || '未填写 Cookie')}</span>
          ${st.checked_text ? `<span class="field-hint">· 验证于 ${esc(st.checked_text)}</span>` : ''}
        </div>
        <div class="field">
          <label class="field-label">${icon('edit')} Cookie 字符串</label>
          <textarea class="textarea mono" id="cookieText" placeholder="SESSDATA=...; bili_jct=...; DedeUserID=...">${esc(task.cookie || '')}</textarea>
          <div class="row between">
            <span class="field-hint">请勿分享 Cookie；建议优先使用扫码登录，自动获取并验证。</span>
            <button class="btn ghost sm" id="cookieShowMask" type="button">隐藏 / 显示</button>
          </div>
        </div>
        <div class="row wrap">
          <button class="btn primary" id="cookieSaveBtn">${icon('check')} 保存并验证</button>
          <button class="btn ghost" id="cookieVerifyBtn">${icon('live')} 仅验证</button>
          <button class="btn cyan" id="cookieQrBtn">${icon('command')} 扫码登录</button>
          <button class="btn ghost" id="cookieClearAccountBtn" ${task.account_id ? '' : 'style="display:none"'}>${icon('x')} 解除账号绑定</button>
        </div>
        <div class="divider"></div>
        <div class="field">
          <label class="field-label">${icon('users')} 从账号库选择</label>
          <div class="row">
            <select class="select" id="cookieAccountSelect">
              <option value="">— 选择已保存的账号 —</option>
              ${accounts.map((acc) => `<option value="${acc.id}" ${task.account_id === acc.id ? 'selected' : ''}>${esc(acc.display_name)}${acc.uid ? ` · UID ${acc.uid}` : ''}（${esc(acc.cookie_state?.label || '')}）</option>`).join('')}
            </select>
            <button class="btn ghost" id="cookieBindBtn">${icon('check')} 绑定</button>
          </div>
          <span class="field-hint">绑定后该任务的 Cookie 会跟随账号库更新；在「账号设置」里可以管理或扫码新增账号。</span>
        </div>
      </div>`,
  });
  const textarea = modal.el.querySelector('#cookieText');
  modal.el.querySelector('#cookieShowMask').addEventListener('click', () => {
    textarea.style.webkitTextSecurity = textarea.style.webkitTextSecurity === 'disc' ? '' : 'disc';
  });
  modal.el.querySelector('#cookieSaveBtn').addEventListener('click', async () => {
    try {
      await api(`/api/tasks/${task.id}/cookie`, { method: 'POST', body: { cookie: textarea.value } });
      toast('Cookie 已保存，正在验证登录状态', 'success');
      modal.close();
      await app.refresh(true);
    } catch (err) {
      toast(err.message, 'error');
    }
  });
  modal.el.querySelector('#cookieVerifyBtn').addEventListener('click', async () => {
    try {
      await api(`/api/tasks/${task.id}/cookie/verify`, { method: 'POST' });
      toast('已发起 Cookie 验证', 'info');
      modal.close();
    } catch (err) {
      toast(err.message, 'error');
    }
  });
  modal.el.querySelector('#cookieQrBtn').addEventListener('click', () => {
    modal.close();
    openQrModal(app, { taskId: task.id, name: task.name });
  });
  modal.el.querySelector('#cookieBindBtn').addEventListener('click', async () => {
    const accountId = modal.el.querySelector('#cookieAccountSelect').value;
    try {
      await api(`/api/tasks/${task.id}/cookie`, { method: 'POST', body: { account_id: accountId } });
      toast(accountId ? '已绑定账号，Cookie 已同步' : '未选择账号', accountId ? 'success' : 'warning');
      modal.close();
      await app.refresh(true);
    } catch (err) {
      toast(err.message, 'error');
    }
  });
  modal.el.querySelector('#cookieClearAccountBtn').addEventListener('click', async () => {
    try {
      await api(`/api/tasks/${task.id}/cookie`, { method: 'POST', body: { account_id: '' } });
      toast('已解除账号绑定（Cookie 保留）', 'info');
      modal.close();
      await app.refresh(true);
    } catch (err) {
      toast(err.message, 'error');
    }
  });
}

// ============================================================================
// 扫码登录弹窗
// ============================================================================
export function openQrModal(app, options = {}) {
  const { taskId = '', accountId = '', name = '' } = options;
  const targetLabel = taskId ? `登录后自动绑定到任务「${app.task(taskId)?.name || taskId}」` : accountId ? '登录后更新所选账号的 Cookie' : '登录后自动保存到账号库';
  const modal = openModal({
    title: '扫码登录',
    subtitle: targetLabel,
    size: 'sm',
    body: `
      <div class="qr-layout">
        <div class="qr-box" id="qrBox"><div class="field-hint">正在生成二维码…</div></div>
        <div class="qr-status" id="qrStatus"><span class="field-hint">正在连接 B 站登录服务…</span></div>
        <div class="field-hint">打开「哔哩哔哩」手机客户端，使用扫一扫扫描二维码并确认登录。二维码过期会自动提示刷新。</div>
        <button class="btn ghost sm" id="qrRefreshBtn" style="display:none">${icon('refresh')} 刷新二维码</button>
      </div>`,
  });
  const qrBox = modal.el.querySelector('#qrBox');
  const statusEl = modal.el.querySelector('#qrStatus');
  const refreshBtn = modal.el.querySelector('#qrRefreshBtn');
  let key = '';
  let timer = null;
  let stopped = false;

  const setStatus = (text, kind = '') => {
    statusEl.className = `qr-status ${kind}`;
    statusEl.innerHTML = `${kind === 'loading' ? '<span class="spinner"></span>' : ''}<span>${esc(text)}</span>`;
  };

  const stop = () => {
    stopped = true;
    if (timer) clearInterval(timer);
    timer = null;
  };

  const renderQr = (url) => {
    qrBox.innerHTML = '';
    if (typeof window.QRCode === 'function') {
      new window.QRCode(qrBox, {
        text: url,
        width: 218,
        height: 218,
        colorDark: '#0b0e17',
        colorLight: '#ffffff',
        correctLevel: window.QRCode.CorrectLevel.M,
      });
    } else {
      qrBox.innerHTML = `<div class="field-hint">二维码组件未加载</div>`;
    }
  };

  const poll = async () => {
    if (stopped || !key) return;
    try {
      const res = await api('/api/qr/poll', {
        method: 'POST',
        body: { key, task_id: taskId, account_id: accountId, name },
      });
      const state = res.state;
      if (state === 'waiting') {
        setStatus('等待扫码… 请使用哔哩哔哩 App 扫描二维码', 'loading');
      } else if (state === 'scanned') {
        setStatus('已扫码，请在手机上点击确认登录', 'loading');
      } else if (state === 'expired') {
        stop();
        setStatus('二维码已过期，请刷新后重试', 'error');
        refreshBtn.style.display = '';
      } else if (state === 'success') {
        stop();
        setStatus('登录成功，Cookie 已写入并开始验证', 'success');
        toast('扫码登录成功，Cookie 已同步', 'success');
        setTimeout(async () => {
          modal.close();
          await app.refresh(true);
        }, 750);
      } else {
        stop();
        setStatus(res.message || '扫码登录失败', 'error');
        refreshBtn.style.display = '';
      }
    } catch (err) {
      stop();
      setStatus(err.message || '轮询登录状态失败', 'error');
      refreshBtn.style.display = '';
    }
  };

  const start = async () => {
    stop();
    stopped = false;
    refreshBtn.style.display = 'none';
    qrBox.innerHTML = `<div class="field-hint">正在生成二维码…</div>`;
    setStatus('正在生成登录二维码…', 'loading');
    try {
      const res = await api('/api/qr/generate', { method: 'POST' });
      key = res.key;
      renderQr(res.url);
      setStatus('等待扫码… 请使用哔哩哔哩 App 扫描二维码', 'loading');
      timer = setInterval(poll, 1800);
    } catch (err) {
      setStatus(err.message || '获取二维码失败', 'error');
      refreshBtn.style.display = '';
    }
  };

  refreshBtn.addEventListener('click', start);
  modal.wrap.addEventListener('transitionend', () => {}, { once: true });
  modal.el.addEventListener('remove', stop);
  const observer = new MutationObserver(() => {
    if (!document.body.contains(modal.el)) {
      stop();
      observer.disconnect();
    }
  });
  observer.observe(document.body, { childList: true, subtree: true });
  start();
}

// ============================================================================
// 文件选择器
// ============================================================================
export function openFilePicker(app, options = {}) {
  const { kind = 'novel', title = '选择小说文件' } = options;
  return new Promise((resolve) => {
    let settled = false;
    let currentPath = '';
    let parentPath = null;
    let chosen = '';
    let modal = null;
    const finish = (value) => {
      if (settled) return;
      settled = true;
      resolve(value);
      modal?.close();
    };
    modal = openModal({
      title,
      subtitle: kind === 'novel' ? '仅显示 .txt / .md 文本文件' : '选择 JSON 文件',
      size: 'md',
      className: 'fs-modal',
      body: `
        <div class="fs-roots" id="fsRoots"></div>
        <div class="fs-path-row">
          <input class="input sm mono grow" id="fsPathInput" placeholder="输入或粘贴文件夹路径，回车跳转…" autocomplete="off" spellcheck="false" />
          <button class="btn ghost sm" id="fsGo">${icon('chevron-right')} 前往</button>
        </div>
        <div class="fs-list" id="fsList"></div>
        <div class="fs-foot">
          <button class="btn ghost sm" id="fsUp">${icon('chevron-left')} 上一级</button>
          <button class="btn ghost sm" id="fsHome">${icon('home')} 根目录</button>
          <span class="spacer"></span>
          <span class="field-hint" id="fsChosen" style="max-width:260px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap"></span>
          <button class="btn primary sm" id="fsPick" disabled>${icon('check')} 选择该文件</button>
        </div>`,
      onClose: () => {
        if (!settled) {
          settled = true;
          resolve(null);
        }
      },
    });
    const el = modal.el;
    const rootsEl = el.querySelector('#fsRoots');
    const pathInput = el.querySelector('#fsPathInput');
    const goBtn = el.querySelector('#fsGo');
    const listEl = el.querySelector('#fsList');
    const chosenEl = el.querySelector('#fsChosen');
    const pickBtn = el.querySelector('#fsPick');
    const upBtn = el.querySelector('#fsUp');

    const setChosen = (value) => {
      chosen = value || '';
      chosenEl.textContent = chosen ? chosen.split(/[\\/]/).pop() : '';
      chosenEl.title = chosen;
      pickBtn.disabled = !chosen;
      $$('.fs-item', listEl).forEach((item) => {
        item.style.background = item.dataset.path === chosen ? 'rgba(251,114,153,.18)' : '';
      });
    };

    const load = async (path = '') => {
      try {
        const res = await api(`/api/fs/list?kind=${encodeURIComponent(kind)}&path=${encodeURIComponent(path)}`);
        currentPath = res.path || '';
        parentPath = res.parent || null;
        pathInput.value = currentPath;
        upBtn.disabled = !currentPath;
        if ((res.roots || []).length) {
          rootsEl.innerHTML = res.roots.map((root) => `<button class="fs-root-chip" data-root="${esc(root.path)}">${esc(root.name)}</button>`).join('');
        } else if (!rootsEl.childElementCount) {
          rootsEl.innerHTML = '<button class="fs-root-chip" data-root="__roots__">磁盘 / 快捷目录</button>';
        }
        const rows = [];
        for (const dir of res.dirs || []) {
          rows.push(`<button class="fs-item" data-dir="${esc(dir.path)}">${icon('folder')}<span>${esc(dir.name)}</span></button>`);
        }
        for (const file of res.files || []) {
          rows.push(`<button class="fs-item file" data-file="${esc(file.path)}">${icon('library')}<span>${esc(file.name)}</span><span class="size">${fmtBytes(file.size)}</span></button>`);
        }
        listEl.innerHTML = rows.join('') || '<div class="empty-mini">此目录没有可选文件</div>';
        setChosen('');
      } catch (err) {
        if (!rootsEl.childElementCount) {
          rootsEl.innerHTML = '<button class="fs-root-chip" data-root="__roots__">磁盘 / 快捷目录</button>';
        }
        listEl.innerHTML = `<div class="empty-mini">${esc(err.message)}<br/><br/>可以点击上方快捷目录，或在路径框输入其它文件夹后回车。</div>`;
      }
    };

    rootsEl.addEventListener('click', (event) => {
      const btn = event.target.closest('[data-root]');
      if (btn) load(btn.dataset.root === '__roots__' ? '' : btn.dataset.root);
    });
    const goTypedPath = () => {
      const typed = (pathInput.value || '').trim();
      if (!typed) {
        load('');
        return;
      }
      load(typed);
    };
    goBtn.addEventListener('click', goTypedPath);
    pathInput.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') {
        event.preventDefault();
        goTypedPath();
      }
    });
    listEl.addEventListener('click', (event) => {
      const dir = event.target.closest('[data-dir]');
      if (dir) {
        load(dir.dataset.dir);
        return;
      }
      const file = event.target.closest('[data-file]');
      if (file) setChosen(file.dataset.file);
    });
    listEl.addEventListener('dblclick', (event) => {
      const file = event.target.closest('[data-file]');
      if (file) finish(file.dataset.file);
    });
    upBtn.addEventListener('click', () => {
      if (parentPath) load(parentPath);
    });
    el.querySelector('#fsHome').addEventListener('click', () => load(''));
    pickBtn.addEventListener('click', () => {
      if (chosen) finish(chosen);
    });
    load('');
  });
}

// ============================================================================
// 账号编辑弹窗
// ============================================================================
export function openAccountModal(app, accountId = null) {
  const account = accountId ? (app.accounts || []).find((a) => a.id === accountId) : null;
  const modal = openModal({
    title: account ? `编辑账号 · ${account.display_name}` : '新增账号',
    subtitle: 'Cookie 仅保存在本机 config.json',
    size: 'md',
    body: `
      <div class="stack">
        <div class="field">
          <label class="field-label">账号备注名</label>
          <input class="input" id="accName" maxlength="30" placeholder="例如：主号 / 小号" value="${esc(account?.name || '')}" />
        </div>
        <div class="field">
          <label class="field-label">Cookie</label>
          <textarea class="textarea mono" id="accCookie" placeholder="SESSDATA=...; bili_jct=...; DedeUserID=...">${esc(account?.cookie || '')}</textarea>
          <span class="field-hint">也可以先保存，再通过顶部「扫码登录」自动更新 Cookie。</span>
        </div>
        <div class="modal-actions">
          <button class="btn ghost" data-acc-cancel>取消</button>
          <button class="btn primary" data-acc-save>${icon('check')} ${account ? '保存' : '创建账号'}</button>
        </div>
      </div>`,
  });
  const close = () => modal.close();
  modal.el.querySelector('[data-acc-cancel]').addEventListener('click', close);
  modal.el.querySelector('[data-acc-save]').addEventListener('click', async () => {
    const name = modal.el.querySelector('#accName').value.trim();
    const cookie = modal.el.querySelector('#accCookie').value.trim();
    if (!cookie) {
      toast('请填写 Cookie，或使用扫码登录', 'warning');
      return;
    }
    try {
      if (account) {
        await api(`/api/accounts/${account.id}`, { method: 'PATCH', body: { name, cookie } });
        toast('账号已更新', 'success');
      } else {
        await api('/api/accounts', { method: 'POST', body: { name, cookie } });
        toast('账号已添加，正在验证登录态', 'success');
      }
      close();
      await app.refresh(true);
    } catch (err) {
      toast(err.message, 'error');
    }
  });
}

// ============================================================================
// 单条速发：表情选择
// ============================================================================
export function openEmojiPicker(app) {
  const task = app.task();
  if (!task) return;
  const modal = openModal({
    title: '选择直播间表情',
    subtitle: '点击表情即可附加到单条速发输入框',
    size: 'lg',
    body: `<div id="emoPickBody">${emptyBlock('smile', '正在读取表情库…', '')}</div>`,
  });
  const bodyEl = modal.el.querySelector('#emoPickBody');
  const render = async () => {
    try {
      const res = await api(`/api/tasks/${task.id}/emoticons`);
      const packages = res.packages || [];
      if (!packages.length) {
        bodyEl.innerHTML = `<div class="empty-state"><div class="empty-ic">${icon('smile')}</div><div class="empty-title">还没有拉取表情</div><div class="empty-sub">${esc(res.status || '点击下方按钮拉取当前直播间专属表情')}</div><button class="btn primary" id="emoPickFetch">${icon('refresh')} 拉取表情</button></div>`;
        bodyEl.querySelector('#emoPickFetch')?.addEventListener('click', async () => {
          try {
            await api(`/api/tasks/${task.id}/emoticons/fetch`, { method: 'POST', body: { force: false } });
            toast('正在拉取表情，请稍候…', 'info');
            const timer = setInterval(async () => {
              try {
                const check = await api(`/api/tasks/${task.id}/emoticons`);
                if ((check.packages || []).length || !check.loading) {
                  clearInterval(timer);
                  render();
                }
              } catch {
                clearInterval(timer);
              }
            }, 1200);
          } catch (err) {
            toast(err.message, 'error');
          }
        });
        return;
      }
      const flat = [];
      packages.forEach((pkg) => {
        (pkg.emoticons || []).forEach((emo) => flat.push({ ...emo, pkg: pkg.name }));
      });
      bodyEl.innerHTML = `<div class="emo-layout">
        <div class="card tight"><div class="field-label" style="padding:2px 4px 8px">表情包（${packages.length}）</div>
          <div class="emo-pkgs">${packages.map((p, idx) => `<button class="emo-pkg-btn ${idx === 0 ? 'active' : ''}" data-pick-pkg="${p.pkg_id}"><span class="emo-pkg-name">${esc(p.name || `表情包 ${p.pkg_id}`)}</span><span class="emo-pkg-count">${p.emoticons.length}</span></button>`).join('')}</div>
        </div>
        <div class="card"><div class="emo-grid" id="emoPickGrid"></div></div>
      </div>`;
      const gridEl = bodyEl.querySelector('#emoPickGrid');
      let currentPkg = packages[0].pkg_id;
      const drawPkg = () => {
        const items = flat.filter((emo) => emo.pkg === (packages.find((p) => p.pkg_id === currentPkg)?.name || ''));
        gridEl.innerHTML = items.map((emo) => `<div class="emo-card ${emo.perm ? '' : 'locked'}">
          ${emo.has_image ? `<img class="emo-img" src="${esc(emo.image_url)}" loading="lazy" alt=""/>` : `<div class="emo-fallback">${esc(emo.emoji || '😶')}</div>`}
          <div class="emo-name">${esc(emo.name || emo.unique)}</div>
          <div class="emo-hover">${emo.perm ? `<button class="btn primary" data-pick-emo="${esc(emo.unique)}">${icon('check')} 选择</button>` : `<div class="lock-text">${esc(emo.unlock_text || '未解锁')}</div>`}</div>
        </div>`).join('');
      };
      drawPkg();
      bodyEl.addEventListener('click', (event) => {
        const pkgBtn = event.target.closest('[data-pick-pkg]');
        if (pkgBtn) {
          currentPkg = Number(pkgBtn.dataset.pickPkg);
          $$('[data-pick-pkg]', bodyEl).forEach((b) => b.classList.toggle('active', Number(b.dataset.pickPkg) === currentPkg));
          drawPkg();
          return;
        }
        const emoBtn = event.target.closest('[data-pick-emo]');
        if (emoBtn) {
          const emo = flat.find((e) => e.unique === emoBtn.dataset.pickEmo);
          if (!emo) return;
          app.singleEmote = {
            unique: emo.unique,
            name: emo.name,
            emoji: emo.emoji,
            url: emo.url,
            image_url: emo.image_url,
            perm: emo.perm,
            combinable: emo.combinable,
          };
          if (!emo.combinable) app.singleText = '';
          modal.close();
          app.renderPage();
        }
      });
    } catch (err) {
      bodyEl.innerHTML = `<div class="empty-mini">${esc(err.message)}</div>`;
    }
  };
  render();
}

function emptyBlock(ic, title, sub) {
  return `<div class="empty-state"><div class="empty-ic">${icon(ic)}</div><div class="empty-title">${esc(title)}</div><div class="empty-sub">${esc(sub)}</div></div>`;
}

// ============================================================================
// 新建任务弹窗
// ============================================================================
export function openNewTaskModal(app) {
  const active = app.task ? app.task() : (app.active || app.tasks[0] || null);
  const accounts = app.accounts || [];
  const modal = openModal({
    title: '新建任务',
    subtitle: '填写直播间号创建独立任务；不会复制模板房间号，也不会与其它任务共用消息库',
    size: 'md',
    className: 'new-task-modal',
    body: `
      <div class="stack">
        <div class="field">
          <label class="field-label">任务名称 <span class="field-hint">（可留空，默认用直播间号命名）</span></label>
          <input class="input" id="newTaskName" maxlength="40" placeholder="例如：猫雷直播间" autocomplete="off" />
        </div>
        <div class="field">
          <label class="field-label">直播间号 <span class="field-hint">必填，支持短号或长号</span></label>
          <input class="input" id="newTaskRoom" type="number" min="1" step="1" inputmode="numeric" placeholder="输入 B 站直播间号，如 22676119" autocomplete="off" />
          <div class="field-error" id="newTaskError"></div>
        </div>
        <div class="field">
          <label class="field-label">账号 / Cookie</label>
          <select class="select" id="newTaskAccount">
            <option value="">暂不绑定（稍后在任务里粘贴 Cookie 或扫码登录）</option>
            ${active?.cookie ? `<option value="copy">复制当前任务「${esc(active.name || active.room_id)}」的 Cookie</option>` : ''}
            ${accounts.map((acc) => `<option value="acc:${esc(acc.id)}">账号库：${esc(acc.display_name || acc.name || '未命名账号')}${acc.cookie ? '' : '（未填写 Cookie）'}</option>`).join('')}
          </select>
          <span class="field-hint">Cookie 属于账号而非任务；同一个账号可以给多个任务使用，也可以为每个任务单独扫码。</span>
        </div>
        <div class="hint-box">${icon('info')}<span>新任务会自动创建一份<b>独立消息库</b>（复制当前任务的消息内容），不会与其它任务共用文件；创建后可继续在「消息库」页切换或修改。</span></div>
        <div class="row" style="justify-content:flex-end;gap:8px;margin-top:4px">
          <button class="btn ghost" id="newTaskCancel">取消</button>
          <button class="btn primary" id="newTaskSubmit">${icon('plus')} 创建任务</button>
        </div>
      </div>`,
  });
  const el = modal.el;
  const nameInput = el.querySelector('#newTaskName');
  const roomInput = el.querySelector('#newTaskRoom');
  const accountSelect = el.querySelector('#newTaskAccount');
  const errorEl = el.querySelector('#newTaskError');
  const submitBtn = el.querySelector('#newTaskSubmit');
  const showError = (msg) => {
    errorEl.textContent = msg || '';
    errorEl.classList.toggle('show', !!msg);
    roomInput.classList.toggle('invalid', !!msg);
  };
  el.querySelector('#newTaskCancel').addEventListener('click', () => modal.close());
  let submitting = false;
  const submit = async () => {
    if (submitting) return;
    const roomRaw = String(roomInput.value || '').trim();
    const room = Number(roomRaw);
    if (!roomRaw || !Number.isFinite(room) || !Number.isInteger(room) || room <= 0) {
      showError('请输入有效的正整数直播间号');
      roomInput.focus();
      return;
    }
    showError('');
    submitting = true;
    submitBtn.disabled = true;
    try {
      const body = { action: 'add', name: nameInput.value.trim(), room_id: room };
      const acc = accountSelect.value || '';
      if (acc === 'copy' && active?.cookie) body.cookie = active.cookie;
      else if (acc.startsWith('acc:')) body.account_id = acc.slice(4);
      await api('/api/tasks', { method: 'POST', body });
      modal.close();
      toast('任务已创建，已生成独立消息库', 'success', 2000);
      await app.refresh(true);
      if (app.page !== 'send') await app.go('send');
    } catch (err) {
      showError((err.errors && err.errors.room_id) || err.message || '创建任务失败');
      submitting = false;
      submitBtn.disabled = false;
    }
  };
  submitBtn.addEventListener('click', submit);
  for (const input of [nameInput, roomInput]) {
    input.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') {
        event.preventDefault();
        submit();
      }
    });
  }
  setTimeout(() => nameInput.focus(), 60);
}

// ============================================================================
// 命令面板
// ============================================================================
export function openCommandPalette(app) {
  const root = $('#paletteRoot');
  if (root.childElementCount) return;
  const pages = app.pagesMeta || [];
  const actions = [
    { group: '动作', icon: 'plus', label: '新建任务…', sub: '填写直播间号创建独立任务', run: () => openNewTaskModal(app) },
    { group: '动作', icon: 'play', label: '启动 / 停止当前任务', sub: '发送控制', run: () => app.toggleRun() },
    { group: '动作', icon: 'live', label: '检测当前直播间与权限', sub: '刷新房间 / 登录态 / 权限', run: () => app.detect() },
    { group: '动作', icon: 'record', label: '开始 / 停止当前直播录制', sub: '录播', run: () => app.toggleRecord() },
    { group: '动作', icon: 'user', label: '打开 Cookie 与账号', sub: '粘贴或切换账号', run: () => openCookieModal(app) },
    { group: '动作', icon: 'command', label: '扫码登录当前任务', sub: 'B 站 App 扫码', run: () => openQrModal(app, { taskId: app.task().id, name: app.task().name }) },
    { group: '动作', icon: 'monitor', label: '打开迷你控制窗', sub: '轻量窗口', run: () => app.openMini() },
    { group: '动作', icon: 'refresh', label: '刷新全部状态', sub: '重新读取配置与运行态', run: () => app.refresh(true) },
    { group: '动作', icon: 'copy', label: '复制 OBS 叠加层地址', sub: '当前任务', run: () => app.copyOverlay() },
    ...app.tasks.map((task) => ({
      group: '任务',
      icon: task.runtime?.running ? 'send' : 'home',
      label: `切换到任务：${task.name}`,
      sub: `房间 ${task.room_id}`,
      run: () => app.selectTask(task.id),
    })),
    ...pages.map((page) => ({
      group: '页面',
      icon: page.icon,
      label: `前往：${page.label}`,
      sub: page.group,
      run: () => app.go(page.id),
    })),
  ];
  let filtered = actions.slice();
  let activeIndex = 0;
  const el = document.createElement('div');
  el.className = 'palette-backdrop';
  el.innerHTML = `
    <div class="palette" role="dialog">
      <div class="palette-input-wrap">${icon('search')}<input class="palette-input" placeholder="搜索页面、任务或动作…" autocomplete="off" spellcheck="false"/></div>
      <div class="palette-list" id="paletteList"></div>
    </div>`;
  root.appendChild(el);
  requestAnimationFrame(() => el.classList.add('show'));
  const input = el.querySelector('.palette-input');
  const listEl = el.querySelector('#paletteList');
  const close = () => {
    el.classList.remove('show');
    setTimeout(() => el.remove(), 160);
    document.removeEventListener('keydown', onKey, true);
  };
  const execute = (item) => {
    if (!item) return;
    close();
    try { item.run(); } catch (err) { toast(err.message || String(err), 'error'); }
  };
  const draw = () => {
    if (!filtered.length) {
      listEl.innerHTML = `<div class="palette-empty">没有匹配的命令</div>`;
      return;
    }
    listEl.innerHTML = filtered.map((item, index) => `<button class="palette-item ${index === activeIndex ? 'active' : ''}" data-palette-index="${index}">
      ${icon(item.icon)}<span>${esc(item.label)}</span><span class="p-sub">${esc(item.sub || item.group)}</span>
    </button>`).join('');
    listEl.querySelector('.palette-item.active')?.scrollIntoView({ block: 'nearest' });
  };
  const update = () => {
    const query = input.value.trim().toLowerCase();
    filtered = !query ? actions.slice() : actions.filter((item) => `${item.label} ${item.sub || ''} ${item.group}`.toLowerCase().includes(query));
    activeIndex = 0;
    draw();
  };
  const onKey = (event) => {
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      close();
    } else if (event.key === 'ArrowDown') {
      event.preventDefault();
      if (filtered.length) {
        activeIndex = (activeIndex + 1) % filtered.length;
        draw();
      }
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      if (filtered.length) {
        activeIndex = (activeIndex - 1 + filtered.length) % filtered.length;
        draw();
      }
    } else if (event.key === 'Enter') {
      event.preventDefault();
      execute(filtered[activeIndex]);
    }
  };
  input.addEventListener('input', update);
  input.addEventListener('keydown', onKey);
  el.addEventListener('mousedown', (event) => {
    if (event.target === el) close();
  });
  listEl.addEventListener('click', (event) => {
    const btn = event.target.closest('[data-palette-index]');
    if (btn) execute(filtered[Number(btn.dataset.paletteIndex)]);
  });
  document.addEventListener('keydown', onKey, true);
  draw();
  setTimeout(() => input.focus(), 30);
  return close;
}

// ============================================================================
// 录播回放
// ============================================================================
export function openReplayModal(app, recId) {
  let modal = null;
  let rec = null;
  let currentSeg = 0;
  let timelineCanvas = null;
  let video = null;
  let layer = null;
  let duration = 0;
  let startedAt = 0;
  let buckets = [];
  let bucketSeconds = 15;
  let syncDanmaku = true;
  let rafPending = false;
  let dmRenderer = null;
  let exportTimer = null;
  let exportJob = null;

  const design = () => {
    const segs = rec.files || [];
    const total = Math.max(1, rec.duration || (rec.ended_at - rec.started_at) || 1);
    bucketSeconds = total <= 300 ? 10 : total <= 1800 ? 30 : total <= 7200 ? 60 : 180;
    const count = Math.max(1, Math.ceil(total / bucketSeconds));
    buckets = Array.from({ length: count }, (_, i) => ({ t: startedAt + i * bucketSeconds, count: 0 }));
    for (const dm of rec.danmaku || []) {
      const idx = Math.max(0, Math.min(count - 1, Math.floor((dm.offset || 0) / bucketSeconds)));
      buckets[idx].count += 1;
    }
    return segs;
  };

  const offsetToSeg = (offset) => {
    const segs = rec.files || [];
    let idx = 0;
    for (let i = 0; i < segs.length; i += 1) {
      const start = Number(segs[i].start_offset) || 0;
      const nextStart = i + 1 < segs.length ? Number(segs[i + 1].start_offset) || start : Infinity;
      if (offset >= start && offset < (Number.isFinite(nextStart) ? nextStart : Infinity)) {
        idx = i;
        break;
      }
    }
    return idx;
  };

  const drawTimeline = () => {
    if (!timelineCanvas) return;
    const cur = currentOffset();
    renderTimeline(timelineCanvas, {
      buckets,
      start: startedAt,
      duration: Math.max(1, rec.ended_at ? rec.ended_at - startedAt : duration),
      highlights: rec.highlights || [],
      playhead: cur,
      onSeek: (sec) => seekToOffset(sec),
    });
  };

  const currentOffset = () => {
    const segs = rec.files || [];
    const seg = segs[currentSeg];
    if (!seg) return 0;
    return (Number(seg.start_offset) || 0) + (video?.currentTime || 0);
  };

  const resetDanmaku = (offset = null) => {
    if (!dmRenderer) return;
    dmRenderer.reset();
    if (offset !== null) dmRenderer._lastOffset = offset;
  };

  const updateSideDanmaku = (offset) => {
    const rows = $$('.replay-dm-row', modal.el);
    let best = null;
    let bestDiff = Infinity;
    for (const row of rows) {
      const d = Math.abs(Number(row.dataset.offset) - offset);
      if (d < bestDiff) {
        bestDiff = d;
        best = row;
      }
    }
    rows.forEach((row) => row.classList.toggle('cur', row === best && bestDiff < 12));
    best?.scrollIntoView({ block: 'nearest' });
  };

  const onTimeUpdate = () => {
    if (!video || !rec) return;
    const cur = currentOffset();
    updateSideDanmaku(cur);
    if (!rafPending) {
      rafPending = true;
      requestAnimationFrame(() => {
        rafPending = false;
        drawTimeline();
      });
    }
  };

  const updateSegChips = () => {
    $$('.seg-chip', modal.el).forEach((chip, idx) => chip.classList.toggle('active', idx === currentSeg));
  };

  let loadToken = 0;
  const loadSegment = (index, offsetInSeg = 0, autoPlay = true) => {
    const segs = rec.files || [];
    if (!segs[index]) return;
    currentSeg = index;
    updateSegChips();
    loadToken += 1;
    const token = loadToken;
    const segStart = Number(segs[index].start_offset) || 0;
    if (dmRenderer) dmRenderer.setBaseOffset(segStart);
    resetDanmaku(segStart + offsetInSeg);
    video.src = segs[index].url;
    video.load();
    video.onloadedmetadata = () => {
      if (token !== loadToken) return;
      try {
        video.currentTime = Math.max(0, Math.min(offsetInSeg, Math.max(0, (video.duration || 0) - 0.1)));
      } catch {}
      resetDanmaku();
      drawTimeline();
      if (autoPlay) video.play().catch(() => {});
    };
  };

  const seekToOffset = (offset) => {
    const segs = rec.files || [];
    if (!segs.length) return;
    const clamped = Math.max(0, Math.min(offset, Math.max(1, (rec.ended_at || startedAt + duration) - startedAt)));
    const idx = offsetToSeg(clamped);
    const segStart = Number(segs[idx].start_offset) || 0;
    loadSegment(idx, clamped - segStart, true);
  };

  const modalPromise = api(`/api/records/${encodeURIComponent(recId)}`).then((res) => {
    rec = res.record;
    if (!rec) throw new Error('录制不存在');
    const segs = rec.files || [];
    if (!segs.length) throw new Error('这条录制没有可回放的分段文件');
    duration = Math.max(1, rec.duration || (rec.ended_at - rec.started_at));
    startedAt = Number(rec.started_at) || 0;
    design();
    const dmCount = (rec.danmaku || []).length;
    modal = openModal({
      title: `回放 · ${rec.title || '直播录制'}`,
      subtitle: `${rec.anchor || '未知主播'} · ${fmtDateTime(rec.started_at)} · ${fmtBytes(rec.total_bytes)}`,
      size: 'xl',
      className: 'replay-modal',
      body: `
        <div class="replay-grid">
          <div>
            <div class="replay-player-wrap">
              <video id="replayVideo" controls playsinline preload="metadata"></video>
              <canvas class="replay-danmaku-layer" id="replayDanmakuLayer"></canvas>
            </div>
            <div class="replay-toolbar">
              <div class="replay-seg-chips">${segs.map((seg, idx) => `<button class="seg-chip" data-replay-seg="${idx}">P${idx + 1} · ${fmtDuration(seg.start_offset || 0)}</button>`).join('')}</div>
              <span class="spacer"></span>
              <button class="btn primary sm" id="replayExportBtn" type="button">${icon('download')} 导出弹幕版</button>
              <label class="switch"><input type="checkbox" id="replaySync" checked/><span class="switch-track"></span><span class="switch-label">弹幕同步</span></label>
            </div>
            <div class="replay-export-info field-hint" id="replayExportInfo"></div>
            <div class="replay-timeline-wrap"><canvas id="replayTimeline"></canvas></div>
          </div>
          <div class="replay-side">
            <div class="replay-info">
              <div class="replay-info-title">${esc(rec.title || '直播录制')}</div>
              <div class="replay-info-meta">
                <div>时长 ${fmtDuration(duration)} · ${segs.length} 个分段 · ${fmtBytes(rec.total_bytes)}</div>
                <div>清晰度 ${esc(rec.quality || '原画')} · 弹幕 ${dmCount} 条</div>
                <div>${rec.auto ? '自动录播' : '手动录制'} · 目录 ${esc(rec.dir || '')}</div>
              </div>
            </div>
            <div class="replay-info" style="flex:1;min-height:0">
              <div class="row between" style="margin-bottom:6px"><span class="replay-info-title">高能时刻</span><span class="badge amber">${(rec.highlights || []).length}</span></div>
              <div class="replay-highlights">
                ${(rec.highlights || []).map((hl) => `<button class="replay-hl" data-replay-offset="${Math.max(0, hl.start - startedAt)}">${icon('zap')}<span class="replay-hl-time">${fmtDuration(hl.start - startedAt)}</span><span class="highlights-sample">${esc((hl.samples || [])[0] || '')}</span><span class="replay-hl-count">${hl.count}</span></button>`).join('') || '<div class="empty-mini">暂无高能标记</div>'}
              </div>
            </div>
            <div class="replay-info" style="flex:1.4;min-height:0;display:flex;flex-direction:column">
              <div class="row between" style="margin-bottom:6px"><span class="replay-info-title">同步弹幕</span><span class="field-hint">点击跳转</span></div>
              <div class="replay-danmaku-list" id="replayDmList">
                ${(rec.danmaku || []).slice(0, 600).map((dm) => `<div class="replay-dm-row" data-offset="${dm.offset}"><span class="replay-dm-time">${fmtDuration(dm.offset)}</span><span><b>${esc(dm.nickname || '匿名')}</b>：${esc(dm.text)}</span></div>`).join('') || '<div class="empty-mini">录制期间没有采集到弹幕</div>'}
              </div>
            </div>
          </div>
        </div>`,
      onClose: () => {
        if (exportTimer) { clearInterval(exportTimer); exportTimer = null; }
        if (dmRenderer) { dmRenderer.destroy(); dmRenderer = null; }
        if (video) {
          try { video.pause(); video.removeAttribute('src'); video.load(); } catch {}
        }
      },
    });
    timelineCanvas = modal.el.querySelector('#replayTimeline');
    video = modal.el.querySelector('#replayVideo');
    layer = modal.el.querySelector('#replayDanmakuLayer');
    dmRenderer = new DanmakuCanvasRenderer(layer);
    dmRenderer.setVideo(video);
    dmRenderer.setItems(rec.danmaku || []);
    dmRenderer.setEnabled(syncDanmaku);
    video.addEventListener('timeupdate', onTimeUpdate);
    video.addEventListener('seeked', () => { dmRenderer?.reset(); });
    video.addEventListener('ended', () => {
      if (currentSeg + 1 < (rec.files || []).length) loadSegment(currentSeg + 1, 0, true);
    });
    modal.el.addEventListener('click', (event) => {
      const segBtn = event.target.closest('[data-replay-seg]');
      if (segBtn) {
        loadSegment(Number(segBtn.dataset.replaySeg), 0, true);
        return;
      }
      const hlBtn = event.target.closest('[data-replay-offset]');
      if (hlBtn) {
        seekToOffset(Number(hlBtn.dataset.replayOffset));
        return;
      }
      const dmRow = event.target.closest('.replay-dm-row');
      if (dmRow) seekToOffset(Number(dmRow.dataset.offset));
    });
    modal.el.querySelector('#replaySync').addEventListener('change', (event) => {
      syncDanmaku = event.target.checked;
      dmRenderer?.setEnabled(syncDanmaku);
    });

    // ---------------- 导出带弹幕视频（后端烧录 ASS 字幕） ----------------
    const exportBtn = modal.el.querySelector('#replayExportBtn');
    const exportInfo = modal.el.querySelector('#replayExportInfo');
    const activeRecord = ['recording', 'stopping'].includes(rec.status);
    const hasDanmaku = (rec.danmaku || []).length > 0;
    const stopExportPoll = () => {
      if (exportTimer) { clearInterval(exportTimer); exportTimer = null; }
    };
    const updateExportUi = (job) => {
      const prev = exportJob?.status;
      exportJob = job;
      if (!exportBtn || !exportInfo) return;
      exportBtn.disabled = false;
      if (!job) {
        exportBtn.dataset.mode = 'start';
        exportBtn.innerHTML = `${icon('download')} 导出弹幕版`;
        exportBtn.disabled = activeRecord || !hasDanmaku;
        exportInfo.textContent = activeRecord
          ? '录制结束后可导出内嵌弹幕视频'
          : !hasDanmaku ? '录制期间没有采集到弹幕，无法导出' : '把弹幕按原版滚动样式烧录进 MP4（保存到 exports 目录）';
        return;
      }
      if (job.status === 'queued' || job.status === 'running') {
        const pct = Math.round(Number(job.progress) || 0);
        exportBtn.dataset.mode = 'running';
        exportBtn.disabled = true;
        exportBtn.innerHTML = `${icon('refresh')} 导出中 ${pct}%`;
        exportInfo.textContent = job.message || '正在烧录弹幕并转码…';
      } else if (job.status === 'done') {
        exportBtn.dataset.mode = 'download';
        exportBtn.innerHTML = `${icon('download')} 下载弹幕视频`;
        exportInfo.innerHTML = `已导出：${esc(job.output_name || '弹幕版视频')} · 点击按钮下载，或到 exports 目录查看`;
        if (prev !== 'done') toast('弹幕版视频导出完成，可点击下载', 'success', 4200);
      } else if (job.status === 'error') {
        exportBtn.dataset.mode = 'start';
        exportBtn.innerHTML = `${icon('refresh')} 重新导出`;
        exportInfo.textContent = `导出失败：${job.error || job.message || '未知错误'}`;
      } else {
        exportBtn.dataset.mode = 'start';
        exportBtn.innerHTML = `${icon('download')} 导出弹幕版`;
        exportInfo.textContent = '已取消导出';
      }
    };
    const pollExport = async () => {
      if (!modal) return;
      try {
        const res = await api(`/api/records/${encodeURIComponent(recId)}/export`);
        const job = res.job || null;
        updateExportUi(job);
        if (job && ['queued', 'running'].includes(job.status)) {
          if (!exportTimer) exportTimer = setInterval(pollExport, 900);
        } else {
          stopExportPoll();
        }
      } catch (err) {
        stopExportPoll();
      }
    };
    if (exportBtn) {
      exportBtn.addEventListener('click', async () => {
        const mode = exportBtn.dataset.mode || 'start';
        if (mode === 'download') {
          const link = document.createElement('a');
          link.href = `/api/records/${encodeURIComponent(recId)}/export/file`;
          link.download = exportJob?.output_name || 'danmaku-video.mp4';
          document.body.appendChild(link);
          link.click();
          link.remove();
          toast('开始下载弹幕版视频，请留意浏览器下载列表', 'info', 3600);
          return;
        }
        if (mode === 'running' || exportBtn.disabled) return;
        try {
          exportBtn.disabled = true;
          exportBtn.innerHTML = `${icon('refresh')} 准备导出…`;
          const res = await api(`/api/records/${encodeURIComponent(recId)}/export`, { method: 'POST', body: {} });
          updateExportUi(res.job);
          if (!exportTimer) exportTimer = setInterval(pollExport, 900);
        } catch (err) {
          updateExportUi(null);
          exportInfo.textContent = `导出失败：${err.message || '无法开始导出'}`;
          toast(err.message || '无法开始导出', 'error', 4200);
        }
      });
      updateExportUi(null);
      pollExport();
    }

    loadSegment(0, 0, false);
    drawTimeline();
  }).catch((err) => {
    toast(err.message || '打开回放失败', 'error');
  });
  return modalPromise;
}
