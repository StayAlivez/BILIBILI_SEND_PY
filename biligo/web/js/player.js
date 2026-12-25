// 直播播放器：本地 HLS 代理 + hls.js，含自定义控制条与悬浮弹幕。
import { $, toast } from './core.js';

export class LivePlayer {
  constructor(app) {
    this.app = app;
    this.host = $('#playerHost');
    this.video = $('#liveVideo');
    this.placeholder = $('#playerPlaceholder');
    this.placeholderTitle = $('#placeholderTitle');
    this.placeholderSub = $('#placeholderSub');
    this.connectBtn = $('#playerConnectBtn');
    this.statusEl = $('#playerStatus');
    this.danmakuLayer = $('#danmakuLayer');
    this.taskNameEl = $('#playerTaskName');
    this.hls = null;
    this.taskId = null;
    this.connecting = false;
    this.danmakuOn = true;
    this._lane = 0;
    this._bind();
  }

  _bind() {
    this.connectBtn.addEventListener('click', () => {
      const task = this.app.task();
      if (task) this.connect(task);
    });
    $('#playerReload').addEventListener('click', () => {
      const task = this.app.task();
      if (task) this.connect(task);
    });
    $('#playerOpenExternal').addEventListener('click', () => {
      const task = this.app.task();
      if (task) window.open(`https://live.bilibili.com/${task.room_id}`, '_blank');
    });
    $('#playerPlayBtn').addEventListener('click', () => this.togglePlay());
    $('#playerMuteBtn').addEventListener('click', () => this.toggleMute());
    $('#playerVolume').addEventListener('input', (event) => {
      const value = Number(event.target.value);
      this.video.volume = value;
      this.video.muted = value === 0;
      this._syncVolumeIcon();
    });
    $('#playerFullscreen').addEventListener('click', () => {
      if (document.fullscreenElement) document.exitFullscreen();
      else this.host.requestFullscreen?.().catch(() => {});
    });
    $('#playerDanmakuToggle').addEventListener('click', (event) => {
      this.danmakuOn = !this.danmakuOn;
      event.currentTarget.classList.toggle('off', !this.danmakuOn);
      if (!this.danmakuOn) this.danmakuLayer.innerHTML = '';
    });
    this.video.addEventListener('playing', () => {
      this._hidePlaceholder();
      this.statusEl.textContent = '直播中 · 实时';
      this._syncPlayIcon();
    });
    this.video.addEventListener('pause', () => {
      this.statusEl.textContent = this.video.currentTime > 0 ? '已暂停' : this.statusEl.textContent;
      this._syncPlayIcon();
    });
    this.video.addEventListener('volumechange', () => this._syncVolumeIcon());
    this.video.addEventListener('error', () => {
      if (this.hls) return;
      this._showPlaceholder('播放遇到问题', '浏览器无法直接播放该流，尝试重新连接', '重新连接');
    });
    this._syncPlayIcon();
    this._syncVolumeIcon();
  }

  _syncPlayIcon() {
    const use = $('#playerPlayBtn use');
    if (use) use.setAttribute('href', this.video.paused ? '#i-play' : '#i-pause');
  }

  _syncVolumeIcon() {
    const use = $('#playerMuteBtn use');
    if (use) use.setAttribute('href', this.video.muted || this.video.volume === 0 ? '#i-mute' : '#i-volume');
  }

  mount(slot) {
    if (!slot) return;
    if (this.host.parentElement !== slot) slot.appendChild(this.host);
    this.host.classList.add('mounted');
    this.host.classList.remove('hidden');
  }

  unmountToBody() {
    if (this.host.parentElement !== document.body) document.body.appendChild(this.host);
    this.host.classList.remove('mounted');
    this.host.classList.add('hidden');
    try { this.video.pause(); } catch {}
  }

  ensureTask(task) {
    if (!task) return;
    if (this.taskId !== task.id) {
      this.teardown();
      this.taskId = task.id;
      const live = task.room_live_status === 1;
      this.taskNameEl.textContent = task.name || `直播间 ${task.room_id}`;
      this.statusEl.textContent = live ? '准备连接直播流…' : '未开播';
      this._showPlaceholder(
        live ? (task.room_title || task.name || '正在直播') : '主播暂时未开播',
        live ? `${task.anchor_name || '主播'} · 点击连接后可在工作台直接观看` : '开播后可在工作台直接观看，或开启「监听开播」自动提醒/录播',
        live ? '连接直播' : '尝试连接'
      );
    } else {
      this.taskNameEl.textContent = task.name || `直播间 ${task.room_id}`;
    }
  }

  _showPlaceholder(title, sub, buttonLabel = '连接直播') {
    this.placeholder.classList.remove('hidden');
    this.placeholderTitle.textContent = title;
    this.placeholderSub.textContent = sub;
    this.connectBtn.querySelector('span').textContent = buttonLabel;
  }

  _hidePlaceholder() {
    this.placeholder.classList.add('hidden');
  }

  teardown() {
    if (this.hls) {
      try { this.hls.destroy(); } catch {}
      this.hls = null;
    }
    try {
      this.video.pause();
      this.video.removeAttribute('src');
      this.video.load();
    } catch {}
    this.connecting = false;
    this.danmakuLayer.innerHTML = '';
    this.statusEl.textContent = '未连接';
  }

  async connect(task) {
    if (!task || this.connecting) return;
    this.teardown();
    this.taskId = task.id;
    this.connecting = true;
    this.taskNameEl.textContent = task.name || `直播间 ${task.room_id}`;
    this._showPlaceholder('正在连接直播流…', '通过本地代理获取 HLS 播放列表', '连接中…');
    this.statusEl.textContent = '连接中…';
    const source = `/api/hls/master?task_id=${encodeURIComponent(task.id)}&t=${Date.now()}`;
    const fail = (message) => {
      this.connecting = false;
      this.statusEl.textContent = '连接失败';
      this._showPlaceholder('直播连接失败', message || '主播可能未开播，或直播流暂时不可用', '重新连接');
    };
    try {
      const probe = await fetch(source, { cache: 'no-store' });
      if (!probe.ok) {
        const text = await probe.text();
        fail(text || `HTTP ${probe.status}`);
        return;
      }
    } catch (err) {
      fail('无法连接本地服务');
      return;
    }
    if (!window.Hls || !window.Hls.isSupported()) {
      if (this.video.canPlayType('application/vnd.apple.mpegurl')) {
        this.video.src = source;
        this.video.play().catch(() => {});
        this.connecting = false;
        return;
      }
      fail('浏览器不支持 HLS 播放');
      return;
    }
    const hls = new window.Hls({
      lowLatencyMode: true,
      liveSyncDurationCount: 2,
      backBufferLength: 30,
      enableWorker: true,
      maxBufferLength: 12,
    });
    this.hls = hls;
    let recovered = 0;
    hls.on(window.Hls.Events.MANIFEST_PARSED, () => {
      this.connecting = false;
      this.video.muted = false;
      this.video.volume = Number($('#playerVolume').value) || 0.7;
      this.video.play().then(() => {
        this._hidePlaceholder();
        this.statusEl.textContent = '直播中 · 实时';
      }).catch((err) => {
        this._hidePlaceholder();
        this.statusEl.textContent = '点击播放';
        toast(`自动播放被拦截：${err.message || err}`, 'warning', 2400);
      });
    });
    hls.on(window.Hls.Events.ERROR, (_event, data) => {
      if (!data.fatal) return;
      if ((data.type === 'networkError' || data.type === 'mediaError') && recovered < 2) {
        recovered += 1;
        if (data.type === 'networkError') hls.startLoad();
        else hls.recoverMediaError();
        return;
      }
      this.hls = null;
      try { hls.destroy(); } catch {}
      this.connecting = false;
      fail(`${data.type}: ${data.details}`);
    });
    hls.loadSource(source);
    hls.attachMedia(this.video);
  }

  togglePlay() {
    if (!this.video.currentSrc && !this.hls) {
      const task = this.app.task();
      if (task) this.connect(task);
      return;
    }
    if (this.video.paused) this.video.play().catch(() => {});
    else this.video.pause();
  }

  toggleMute() {
    this.video.muted = !this.video.muted;
    if (!this.video.muted && this.video.volume === 0) this.video.volume = 0.6;
    this._syncVolumeIcon();
  }

  spawnDanmaku(item) {
    if (!this.danmakuOn || !this.host.parentElement || this.host.classList.contains('hidden')) return;
    if (!this.video.currentSrc && !this.hls) return;
    const layer = this.danmakuLayer;
    const text = String(item.text || '').replace(/\s+/g, ' ').trim().slice(0, 60);
    if (!text) return;
    const layerW = layer.clientWidth || this.video.clientWidth || 640;
    const layerH = layer.clientHeight || this.video.clientHeight || 360;
    if (layerW <= 0 || layerH <= 0) return;
    while (layer.childElementCount > 60) layer.firstElementChild?.remove();

    const fontSize = Math.max(15, Math.min(30, Math.round(layerH * 0.052)));
    const lineHeight = Math.round(fontSize * 1.55);
    const lanes = Math.max(3, Math.floor((layerH * 0.84) / lineHeight));
    const lane = this._lane % lanes;
    this._lane += 1;
    const top = Math.round(layerH * 0.03 + lane * lineHeight);

    const span = document.createElement('span');
    span.className = 'fly-danmaku';
    span.textContent = text;
    span.style.top = `${top}px`;
    span.style.fontSize = `${fontSize}px`;
    // 起始点固定在弹幕层最右边缘（left:100%），随后按真实像素距离匀速划过整个画面
    layer.appendChild(span);
    const textWidth = span.getBoundingClientRect().width;
    const distance = layerW + textWidth + 8;
    const speed = Math.max(80, layerW / 8.2); // 与回放弹幕一致：约 8.2 秒划过屏幕宽度
    const duration = (distance / speed) * 1000;
    const remove = () => span.remove();
    if (typeof span.animate === 'function') {
      const anim = span.animate(
        [{ transform: 'translateX(0px)' }, { transform: `translateX(-${distance}px)` }],
        { duration, easing: 'linear' }
      );
      anim.onfinish = remove;
      anim.oncancel = remove;
    } else {
      // 极端旧内核兜底
      span.style.transition = `transform ${duration}ms linear`;
      requestAnimationFrame(() => { span.style.transform = `translateX(-${distance}px)`; });
      setTimeout(remove, duration + 120);
    }
  }

  pushHistoryItems(items, animate = true) {
    if (!animate) return;
    for (const item of items.slice(-8)) this.spawnDanmaku(item);
  }
}
