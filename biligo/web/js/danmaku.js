// 录播回放弹幕渲染器：仿原版网页播放器效果（Canvas 绘制）
// * 白色粗描边文字，自右向左匀速滚动，不再显示昵称前缀；
// * 轨道自动避让重叠，相同速度穿过画面（约 8.2 秒划过屏幕宽度）；
// * 与 video.currentTime 严格同步：暂停/拖动/倍速/切分段都能对应到准确位置；
// * 只绘制在视频画面区域内（object-fit: contain 的黑边不画弹幕）。
const FONT_STACK = '"Microsoft YaHei", "PingFang SC", "Noto Sans SC", "SimHei", sans-serif';

export class DanmakuCanvasRenderer {
  constructor(canvas, options = {}) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.video = options.video || null;
    this.items = [];
    this.enabled = true;
    this.crossSeconds = options.crossSeconds || 8.2;
    this.baseOffset = 0;
    this.active = [];
    this.cursor = 0;
    this.laneTail = [];
    this._lastOffset = null;
    this._metricsKey = '';
    this._raf = null;
    this._destroyed = false;
    this._pxSpeed = 1;
    this._width = 0;
    this._height = 0;
    this._content = { left: 0, top: 0, w: 0, h: 0 };
    this._font = 22;
    this._lineHeight = 32;
    this._laneCount = 1;
    this._gap = 12;
    this._frame = this._frame.bind(this);
    this._raf = requestAnimationFrame(this._frame);
  }

  setVideo(video) {
    this.video = video;
    this.reset();
  }

  setItems(items) {
    this.items = (items || [])
      .map((d) => ({
        offset: Number(d?.offset),
        text: String(d?.text ?? '').replace(/\s+/g, ' ').trim(),
      }))
      .filter((d) => Number.isFinite(d.offset) && d.text)
      .map((d) => ({ offset: Math.max(0, d.offset), text: d.text.slice(0, 60) }))
      .sort((a, b) => a.offset - b.offset || a.text.localeCompare(b.text));
    this.reset();
  }

  setBaseOffset(offset) {
    const value = Number(offset) || 0;
    if (value !== this.baseOffset) {
      this.baseOffset = value;
      this.reset();
    }
  }

  setEnabled(enabled) {
    this.enabled = !!enabled;
    this.reset();
    if (!this.enabled) this._clear();
  }

  /** 拖动进度条 / 切分段后调用，下一帧按当前时间重新铺排弹幕。 */
  reset() {
    this.active = [];
    this.cursor = 0;
    this.laneTail = [];
    this._lastOffset = null;
  }

  destroy() {
    this._destroyed = true;
    if (this._raf != null) cancelAnimationFrame(this._raf);
    this._raf = null;
    this._clear();
  }

  _clear() {
    const ctx = this.ctx;
    if (!ctx) return;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, this.canvas.width || 0, this.canvas.height || 0);
  }

  _frame() {
    if (this._destroyed) return;
    this._raf = requestAnimationFrame(this._frame);
    this._draw();
  }

  _contentRect(width, height) {
    let left = 0;
    let top = 0;
    let w = width;
    let h = height;
    const vw = Number(this.video?.videoWidth) || 0;
    const vh = Number(this.video?.videoHeight) || 0;
    if (vw > 0 && vh > 0) {
      const scale = Math.min(width / vw, height / vh);
      w = vw * scale;
      h = vh * scale;
      left = (width - w) / 2;
      top = (height - h) / 2;
    }
    return { left, top, w, h };
  }

  _measure(text, font) {
    this.ctx.font = `700 ${font}px ${FONT_STACK}`;
    return this.ctx.measureText(text).width;
  }

  _lowerBound(offset) {
    let lo = 0;
    let hi = this.items.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (this.items[mid].offset < offset) lo = mid + 1;
      else hi = mid;
    }
    return lo;
  }

  _tryPlace(item, offset, width, font) {
    const textWidth = this._measure(item.text, font);
    const gap = this._gap;
    let lane = -1;
    for (let i = 0; i < this._laneCount; i += 1) {
      const tail = this.laneTail[i];
      if (!tail) { lane = i; break; }
      // 上一条是否已经完全进入画面并留出安全间距
      if ((offset - tail.offset) * this._pxSpeed >= tail.width + gap) { lane = i; break; }
    }
    if (lane < 0) return false;
    this.laneTail[lane] = { offset, width: textWidth };
    const duration = (width + textWidth) / this._pxSpeed;
    this.active.push({ offset, text: item.text, lane, width: textWidth, duration });
    return true;
  }

  _resetAt(offset, width, font) {
    this.active = [];
    this.laneTail = [];
    this._lastOffset = offset;
    const windowStart = offset - this.crossSeconds * 2.2;
    let idx = this._lowerBound(Math.max(0, windowStart));
    this.cursor = idx;
    // 先把当前时刻仍在屏幕内的弹幕按原时间顺序补排进轨道
    while (idx < this.items.length && this.items[idx].offset <= offset) {
      const item = this.items[idx];
      idx += 1;
      if (offset - item.offset > this.crossSeconds * 1.8) continue;
      this._tryPlace(item, item.offset, width, font);
      this.cursor = idx;
    }
    this.active = this.active.filter((a) => offset - a.offset < a.duration);
  }

  _draw() {
    const wrap = this.canvas.parentElement;
    if (!wrap || !this.ctx) return;
    const width = wrap.clientWidth;
    const height = wrap.clientHeight;
    if (width <= 0 || height <= 0) return;

    const dpr = Math.max(1, Math.min(2.5, window.devicePixelRatio || 1));
    const backingW = Math.round(width * dpr);
    const backingH = Math.round(height * dpr);
    if (this.canvas.width !== backingW || this.canvas.height !== backingH) {
      this.canvas.width = backingW;
      this.canvas.height = backingH;
    }
    const ctx = this.ctx;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);
    if (!this.enabled || !this.video) return;

    const content = this._contentRect(width, height);
    const vw = Number(this.video.videoWidth) || 0;
    const vh = Number(this.video.videoHeight) || 0;
    const metricsKey = `${width}x${height}:${Math.round(content.w)}x${Math.round(content.h)}:${vw}x${vh}`;
    if (metricsKey !== this._metricsKey) {
      this._metricsKey = metricsKey;
      this.reset();
    }
    this._width = width;
    this._height = height;
    this._content = content;

    const font = Math.max(13, Math.min(36, Math.round(content.h * 0.052)));
    const lineHeight = Math.round(font * 1.45);
    const topPad = Math.round(content.h * 0.035);
    const usable = Math.max(lineHeight, content.h * 0.86 - topPad);
    this._font = font;
    this._lineHeight = lineHeight;
    this._laneCount = Math.max(1, Math.floor(usable / lineHeight));
    this._gap = Math.max(10, font * 0.55);
    this._pxSpeed = Math.max(40, (content.w + 1) / this.crossSeconds);

    const offsetRaw = this.baseOffset + (Number(this.video.currentTime) || 0);
    if (!Number.isFinite(offsetRaw)) return;
    const offset = Math.max(0, offsetRaw);

    if (this._lastOffset === null || offset < this._lastOffset - 0.02 || offset - this._lastOffset > 1.1) {
      this._resetAt(offset, content.w, font);
    } else {
      while (this.cursor < this.items.length && this.items[this.cursor].offset <= offset) {
        const item = this.items[this.cursor];
        this.cursor += 1;
        if (offset - item.offset > this.crossSeconds * 1.8) continue;
        if (this.active.length >= 260) continue;
        this._tryPlace(item, item.offset, content.w, font);
      }
      this._lastOffset = offset;
    }
    this.active = this.active.filter((a) => offset - a.offset < a.duration);
    if (!this.active.length) return;

    ctx.save();
    ctx.beginPath();
    ctx.rect(content.left, content.top, content.w, content.h);
    ctx.clip();
    ctx.font = `700 ${font}px ${FONT_STACK}`;
    ctx.textBaseline = 'middle';
    ctx.lineJoin = 'round';
    ctx.lineCap = 'round';
    ctx.lineWidth = Math.max(2, font * 0.105);
    ctx.strokeStyle = 'rgba(10, 10, 14, 0.92)';
    ctx.fillStyle = '#ffffff';
    ctx.shadowColor = 'rgba(0, 0, 0, 0.55)';
    ctx.shadowBlur = Math.max(1, font * 0.08);
    ctx.shadowOffsetY = Math.max(1, font * 0.03);

    for (const item of this.active) {
      const elapsed = offset - item.offset;
      const x = content.w - elapsed * this._pxSpeed;
      if (x > content.w || x + item.width < 0) continue;
      const y = content.top + topPad + item.lane * lineHeight + lineHeight * 0.5;
      const canvasX = content.left + x;
      ctx.strokeText(item.text, canvasX, y);
      ctx.fillText(item.text, canvasX, y);
    }
    ctx.restore();
  }
}
