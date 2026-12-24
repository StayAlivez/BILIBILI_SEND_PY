// 纯 Canvas / DOM 图表：弹幕密度曲线、录播时间轴、词云。无第三方依赖。
import { esc, fmtClock } from './core.js';

const chartRegistry = new Map();

export function redrawAllCharts() {
  for (const [canvas, entry] of chartRegistry.entries()) {
    if (!canvas.isConnected) {
      chartRegistry.delete(canvas);
      continue;
    }
    try {
      entry.draw();
    } catch (err) {
      console.debug('chart redraw failed', err);
    }
  }
}

window.addEventListener('resize', () => {
  window.clearTimeout(window.__biligoChartResize);
  window.__biligoChartResize = window.setTimeout(redrawAllCharts, 140);
});

function prepareCanvas(canvas, height) {
  const dpr = Math.max(1, Math.min(2, window.devicePixelRatio || 1));
  const width = Math.max(240, canvas.clientWidth || canvas.parentElement?.clientWidth || 640);
  canvas.width = Math.round(width * dpr);
  canvas.height = Math.round(height * dpr);
  canvas.style.height = `${height}px`;
  const ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  return { ctx, width, height };
}

function roundedRect(ctx, x, y, w, h, r) {
  const radius = Math.min(r, w / 2, h / 2);
  ctx.beginPath();
  ctx.moveTo(x + radius, y);
  ctx.arcTo(x + w, y, x + w, y + h, radius);
  ctx.arcTo(x + w, y + h, x, y + h, radius);
  ctx.arcTo(x, y + h, x, y, radius);
  ctx.arcTo(x, y, x + w, y, radius);
  ctx.closePath();
}

// ------------------------------------------------------------------ 密度面积图
export function renderAreaChart(canvas, buckets, options = {}) {
  if (!canvas) return;
  const height = options.height || 230;
  let hoverIndex = -1;

  const draw = () => {
    const { ctx, width, height: h } = prepareCanvas(canvas, height);
    const points = Array.isArray(buckets) ? buckets : [];
    ctx.clearRect(0, 0, width, h);
    if (!points.length) {
      ctx.fillStyle = 'rgba(160, 174, 208, .55)';
      ctx.font = '13px "Microsoft YaHei UI", sans-serif';
      ctx.textAlign = 'center';
      ctx.fillText('暂无弹幕数据，点击上方「开始采集」', width / 2, h / 2);
      return;
    }
    const pad = { left: 44, right: 18, top: 20, bottom: 30 };
    const plotW = Math.max(10, width - pad.left - pad.right);
    const plotH = Math.max(10, h - pad.top - pad.bottom);
    const counts = points.map((p) => Number(p.count) || 0);
    const maxRaw = Math.max(1, ...counts);
    const magnitude = Math.pow(10, Math.max(0, Math.floor(Math.log10(maxRaw))));
    const step = Math.max(1, Math.ceil(maxRaw / 4 / (magnitude / 2 || 1)) * (magnitude / 2 || 1));
    const maxY = Math.max(1, step * 4);
    const xOf = (i) => pad.left + (points.length === 1 ? plotW / 2 : (i / (points.length - 1)) * plotW);
    const yOf = (v) => pad.top + plotH - (Math.max(0, v) / maxY) * plotH;

    // 网格
    ctx.save();
    ctx.font = '11px "Bahnschrift", "Segoe UI", sans-serif';
    ctx.textAlign = 'right';
    ctx.textBaseline = 'middle';
    for (let g = 0; g <= 4; g += 1) {
      const y = pad.top + plotH - (g / 4) * plotH;
      ctx.strokeStyle = 'rgba(255,255,255,.055)';
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(pad.left, y + 0.5);
      ctx.lineTo(width - pad.right, y + 0.5);
      ctx.stroke();
      ctx.fillStyle = 'rgba(150,163,196,.62)';
      ctx.fillText(String(Math.round((maxY * g) / 4)), pad.left - 8, y);
    }
    // X 轴标签
    ctx.textAlign = 'center';
    ctx.textBaseline = 'top';
    const labelCount = Math.min(points.length, 5);
    for (let k = 0; k < labelCount; k += 1) {
      const idx = Math.round((k / Math.max(1, labelCount - 1)) * (points.length - 1));
      const point = points[idx];
      ctx.fillStyle = 'rgba(150,163,196,.55)';
      const label = fmtClock(point.t).replace(/^(\d{2}:\d{2})$/, '$1');
      ctx.fillText(label, Math.min(width - 26, Math.max(pad.left + 18, xOf(idx))), h - pad.bottom + 10);
    }

    // 平滑曲线
    const coords = points.map((p, i) => [xOf(i), yOf(Number(p.count) || 0)]);
    const trace = () => {
      ctx.beginPath();
      ctx.moveTo(coords[0][0], coords[0][1]);
      for (let i = 1; i < coords.length; i += 1) {
        const prev = coords[i - 1];
        const cur = coords[i];
        const midX = (prev[0] + cur[0]) / 2;
        ctx.bezierCurveTo(midX, prev[1], midX, cur[1], cur[0], cur[1]);
      }
    };

    // 面积填充
    const fill = ctx.createLinearGradient(0, pad.top, 0, pad.top + plotH);
    fill.addColorStop(0, 'rgba(251,114,153,.34)');
    fill.addColorStop(0.55, 'rgba(139,124,246,.14)');
    fill.addColorStop(1, 'rgba(0,174,236,.015)');
    trace();
    ctx.lineTo(coords[coords.length - 1][0], pad.top + plotH);
    ctx.lineTo(coords[0][0], pad.top + plotH);
    ctx.closePath();
    ctx.fillStyle = fill;
    ctx.fill();

    // 曲线
    const lineGradient = ctx.createLinearGradient(pad.left, 0, width - pad.right, 0);
    lineGradient.addColorStop(0, '#fb7299');
    lineGradient.addColorStop(0.55, '#c98cff');
    lineGradient.addColorStop(1, '#00aeec');
    ctx.save();
    ctx.shadowColor = 'rgba(251,114,153,.55)';
    ctx.shadowBlur = 16;
    ctx.strokeStyle = lineGradient;
    ctx.lineWidth = 2.4;
    ctx.lineJoin = 'round';
    ctx.lineCap = 'round';
    trace();
    ctx.stroke();
    ctx.restore();

    // 数据点（稀疏时）
    if (points.length <= 60) {
      for (const [x, y] of coords) {
        ctx.beginPath();
        ctx.arc(x, y, 2.4, 0, Math.PI * 2);
        ctx.fillStyle = '#ffd3e2';
        ctx.fill();
      }
    }

    // Hover
    if (hoverIndex >= 0 && hoverIndex < coords.length) {
      const [hx, hy] = coords[hoverIndex];
      ctx.strokeStyle = 'rgba(255,255,255,.22)';
      ctx.setLineDash([4, 4]);
      ctx.beginPath();
      ctx.moveTo(hx, pad.top);
      ctx.lineTo(hx, pad.top + plotH);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.beginPath();
      ctx.arc(hx, hy, 5.5, 0, Math.PI * 2);
      ctx.fillStyle = '#fb7299';
      ctx.shadowColor = '#fb7299';
      ctx.shadowBlur = 16;
      ctx.fill();
      ctx.shadowBlur = 0;
      ctx.beginPath();
      ctx.arc(hx, hy, 2.2, 0, Math.PI * 2);
      ctx.fillStyle = '#fff';
      ctx.fill();
    }
  };

  const tip = ensureTip(canvas);
  const onMove = (event) => {
    const points = Array.isArray(buckets) ? buckets : [];
    if (!points.length) return;
    const rect = canvas.getBoundingClientRect();
    const x = event.clientX - rect.left;
    const padL = 44;
    const padR = 18;
    const plotW = Math.max(10, rect.width - padL - padR);
    const ratio = Math.max(0, Math.min(1, (x - padL) / plotW));
    const idx = Math.round(ratio * (points.length - 1));
    if (idx !== hoverIndex) {
      hoverIndex = idx;
      draw();
    }
    const point = points[hoverIndex];
    tip.innerHTML = `<span class="tip-time">${esc(fmtClock(point.t, true))}</span><span class="tip-val"><b>${point.count}</b> 条</span>`;
    tip.style.opacity = '1';
    const tipX = Math.min(rect.width - 120, Math.max(8, x - 55));
    tip.style.left = `${tipX}px`;
    tip.style.top = '4px';
  };
  const onLeave = () => {
    hoverIndex = -1;
    tip.style.opacity = '0';
    draw();
  };
  if (!canvas._chartHoverBound) {
    canvas._chartHoverBound = true;
    canvas.addEventListener('mousemove', (e) => canvas._chartOnMove?.(e));
    canvas.addEventListener('mouseleave', () => canvas._chartOnLeave?.());
  }
  canvas._chartOnMove = onMove;
  canvas._chartOnLeave = onLeave;
  chartRegistry.set(canvas, { draw });
  draw();
}

function ensureTip(canvas) {
  const parent = canvas.parentElement;
  if (!parent) return { style: {}, set innerHTML(v) {} };
  parent.classList.add('chart-wrap');
  let tip = parent.querySelector('.chart-tip');
  if (!tip) {
    tip = document.createElement('div');
    tip.className = 'chart-tip';
    parent.appendChild(tip);
  }
  return tip;
}

// ------------------------------------------------------------------ 录播时间轴
export function renderTimeline(canvas, options = {}) {
  if (!canvas) return;
  const {
    buckets = [], start = 0, bucketSeconds = 30, duration = 0, highlights = [], playhead = 0, onSeek = null,
  } = options;
  const draw = () => {
    const { ctx, width } = prepareCanvas(canvas, 74);
    const h = 74;
    ctx.clearRect(0, 0, width, h);
    roundedRect(ctx, 0, 0, width, h, 12);
    ctx.fillStyle = 'rgba(255,255,255,.035)';
    ctx.fill();
    if (!buckets.length || duration <= 0) {
      ctx.fillStyle = 'rgba(160,174,208,.5)';
      ctx.font = '12px "Microsoft YaHei UI", sans-serif';
      ctx.textAlign = 'center';
      ctx.fillText('暂无弹幕时间轴数据', width / 2, h / 2 + 4);
      return;
    }
    const maxCount = Math.max(1, ...buckets.map((b) => Number(b.count) || 0));
    const barW = width / buckets.length;
    // 高能区域
    for (const hl of highlights) {
      const x0 = ((hl.start - start) / duration) * width;
      const x1 = ((hl.end - start) / duration) * width;
      ctx.fillStyle = 'rgba(0,174,236,.16)';
      ctx.fillRect(Math.max(0, x0), 2, Math.max(2, x1 - x0), h - 4);
    }
    // 柱状
    const grad = ctx.createLinearGradient(0, 0, width, 0);
    grad.addColorStop(0, 'rgba(251,114,153,.85)');
    grad.addColorStop(1, 'rgba(0,174,236,.85)');
    ctx.fillStyle = grad;
    for (let i = 0; i < buckets.length; i += 1) {
      const count = Number(buckets[i].count) || 0;
      const barH = Math.max(3, (count / maxCount) * (h - 20));
      const x = i * barW;
      roundedRect(ctx, x + 1, h - 8 - barH, Math.max(1.5, barW - 2), barH, 2);
      ctx.fill();
    }
    // 播放头
    const px = Math.max(0, Math.min(width, (playhead / duration) * width));
    ctx.strokeStyle = '#ffd7e4';
    ctx.lineWidth = 1.5;
    ctx.shadowColor = '#fb7299';
    ctx.shadowBlur = 10;
    ctx.beginPath();
    ctx.moveTo(px, 3);
    ctx.lineTo(px, h - 3);
    ctx.stroke();
    ctx.shadowBlur = 0;
    ctx.beginPath();
    ctx.arc(px, 6, 4, 0, Math.PI * 2);
    ctx.fillStyle = '#fb7299';
    ctx.fill();
    // 刻度
    ctx.fillStyle = 'rgba(170,182,214,.6)';
    ctx.font = '10px "Bahnschrift", sans-serif';
    ctx.textAlign = 'left';
    for (let i = 0; i <= 4; i += 1) {
      const sec = (duration * i) / 4;
      const label = `${String(Math.floor(sec / 60)).padStart(2, '0')}:${String(Math.floor(sec % 60)).padStart(2, '0')}`;
      const x = (width * i) / 4;
      ctx.textAlign = i === 0 ? 'left' : i === 4 ? 'right' : 'center';
      ctx.fillText(label, Math.max(4, Math.min(width - 4, x)), h - 2);
    }
  };
  if (!canvas._timelineSeekBound) {
    canvas._timelineSeekBound = true;
    canvas.addEventListener('click', (event) => {
      const state = canvas._timelineState;
      if (!state || typeof state.onSeek !== 'function' || !state.duration) return;
      const rect = canvas.getBoundingClientRect();
      const ratio = Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width));
      state.onSeek(ratio * state.duration);
    });
  }
  canvas._timelineState = { start, duration, onSeek };
  chartRegistry.set(canvas, { draw });
  draw();
}

// ------------------------------------------------------------------ 词云
const CLOUD_COLORS = [
  '#ff8fb3', '#5fd4ff', '#c9a6ff', '#ffd166', '#7ef0c0',
  '#fb7299', '#00aeec', '#f5f7ff', '#ff9f6e', '#9be564',
];

export function renderWordCloud(container, words) {
  if (!container) return;
  container.innerHTML = '';
  if (!Array.isArray(words) || !words.length) {
    container.innerHTML = '<div class="empty-mini">采集到弹幕之后，这里会出现高频词云</div>';
    return;
  }
  const width = Math.max(300, container.clientWidth || 460);
  const height = Math.max(260, container.clientHeight || 300);
  const measure = document.createElement('canvas').getContext('2d');
  const placed = [];
  const maxCount = Math.max(1, ...words.map((w) => w.count || 1));

  const items = words.slice(0, 38).map((word, index) => {
    const ratio = Math.sqrt((word.count || 1) / maxCount);
    const fontSize = Math.round(13 + ratio * 30 + (String(word.text).length <= 2 ? 4 : 0));
    measure.font = `700 ${fontSize}px "Microsoft YaHei UI", sans-serif`;
    const textW = measure.measureText(word.text).width;
    return {
      ...word,
      index,
      fontSize,
      w: Math.ceil(textW) + 14,
      h: Math.ceil(fontSize * 1.3) + 4,
      color: CLOUD_COLORS[index % CLOUD_COLORS.length],
      placed: false,
    };
  });
  items.sort((a, b) => b.count - a.count);

  const centerX = width / 2;
  const centerY = height / 2;
  items.forEach((item, order) => {
    const golden = 2.399963229728653;
    for (let attempt = 0; attempt < 180; attempt += 1) {
      const angle = order * 1.7 + attempt * golden * 0.35;
      const radius = 4 + attempt * 3.1;
      const x = centerX + Math.cos(angle) * radius * 1.62 - item.w / 2;
      const y = centerY + Math.sin(angle) * radius * 0.72 - item.h / 2;
      if (x < 4 || y < 4 || x + item.w > width - 4 || y + item.h > height - 4) continue;
      const rect = { x, y, w: item.w, h: item.h };
      const overlap = placed.some(
        (other) => !(rect.x + rect.w + 3 < other.x || rect.x > other.x + other.w + 3 || rect.y + rect.h + 2 < other.y || rect.y > other.y + other.h + 2)
      );
      if (!overlap) {
        item.x = x;
        item.y = y;
        item.placed = true;
        placed.push(rect);
        break;
      }
    }
  });

  const fragment = document.createDocumentFragment();
  items.forEach((item) => {
    if (!item.placed) return;
    const span = document.createElement('span');
    span.className = 'cloud-word';
    span.textContent = item.text;
    span.title = `${item.text} · 出现 ${item.count} 次`;
    span.style.left = `${item.x}px`;
    span.style.top = `${item.y}px`;
    span.style.fontSize = `${item.fontSize}px`;
    span.style.color = item.color;
    span.style.animationDelay = `${Math.min(400, item.index * 18)}ms`;
    fragment.appendChild(span);
  });
  container.appendChild(fragment);
}
