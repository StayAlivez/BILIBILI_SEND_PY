"""弹幕工坊：对已采集的弹幕做密度、词频、活跃用户与高能时段分析。

纯函数模块，不访问网络与数据库，方便单元测试。
"""

from __future__ import annotations

import csv
import io
import math
import re
import time
from collections import Counter, defaultdict
from datetime import datetime
from typing import Any, Iterable, Sequence

_CJK_RUN_RE = re.compile(r"[A-Za-z0-9]+|[\u4e00-\u9fff]+")
_EMOJI_TOKEN_RE = re.compile(r"\[[^\[\]]{1,12}\]")

_STOPWORDS = {
    "这个", "那个", "什么", "真的", "就是", "不是", "可以", "没有", "一个", "我们", "你们",
    "他们", "现在", "怎么", "还是", "但是", "因为", "所以", "然后", "感觉", "知道", "一下",
    "已经", "出来", "自己", "这样", "那样", "这种", "那种", "不会", "可能", "有点", "有点",
    "不是吧", "是不是", "有没有", "为什么", "哈哈哈", "哈哈", " Haha",
}


def _clean_text(text: str) -> str:
    value = _EMOJI_TOKEN_RE.sub("", text or "")
    value = re.sub(r"https?://\S+", "", value)
    return " ".join(value.split())


def _bucket_seconds(span: float) -> int:
    if span <= 180:
        return 5
    if span <= 900:
        return 15
    if span <= 3600:
        return 30
    if span <= 6 * 3600:
        return 60
    if span <= 24 * 3600:
        return 300
    return 900


def build_density(
    rows: Sequence[dict[str, Any]], bucket_seconds: int | None = None, max_buckets: int = 360
) -> dict[str, Any]:
    if not rows:
        return {"bucket_seconds": 60, "start": 0.0, "end": 0.0, "buckets": []}
    times = [float(row.get("captured_at") or 0) for row in rows]
    start, end = min(times), max(times)
    span = max(0.0, end - start)
    bucket = int(bucket_seconds or _bucket_seconds(span))
    while span / max(1, bucket) > max_buckets:
        bucket *= 2
    first_bucket = math.floor(start / bucket) * bucket
    last_bucket = math.floor(end / bucket) * bucket
    counts: dict[int, int] = defaultdict(int)
    for ts in times:
        counts[int(math.floor(ts / bucket) * bucket)] += 1
    buckets = []
    t = first_bucket
    while t <= last_bucket:
        buckets.append({"t": float(t), "count": int(counts.get(t, 0))})
        t += bucket
    return {"bucket_seconds": bucket, "start": float(start), "end": float(end), "buckets": buckets}


def build_highlights(
    rows: Sequence[dict[str, Any]], window_seconds: int | None = None, limit: int = 6
) -> list[dict[str, Any]]:
    """找出弹幕最密集的时间窗口，并附带样例弹幕。"""
    if not rows:
        return []
    times = [float(row.get("captured_at") or 0) for row in rows]
    span = max(times) - min(times)
    window = int(window_seconds or (10 if span <= 180 else (30 if span <= 1200 else 60)))
    groups: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        slot = int(math.floor(float(row.get("captured_at") or 0) / window) * window)
        groups[slot].append(row)
    ranked = sorted(groups.items(), key=lambda item: (-len(item[1]), item[0]))[: max(1, limit)]
    ranked.sort(key=lambda item: item[0])
    highlights: list[dict[str, Any]] = []
    for slot, group in ranked:
        counter: Counter[str] = Counter()
        for item in group:
            text = str(item.get("text") or "").strip()
            if text:
                counter[text] += 1
        samples = [text for text, _count in counter.most_common(8)]
        highlights.append(
            {
                "start": float(slot),
                "end": float(slot + window),
                "count": len(group),
                "window_seconds": window,
                "samples": samples,
            }
        )
    highlights.sort(key=lambda item: item["start"])
    return highlights


def build_top_senders(rows: Sequence[dict[str, Any]], limit: int = 12) -> list[dict[str, Any]]:
    counts: Counter[str] = Counter()
    names: dict[str, str] = {}
    last_text: dict[str, str] = {}
    for row in rows:
        uid = str(row.get("uid") or "")
        nickname = str(row.get("nickname") or "").strip()
        key = uid or nickname
        if not key:
            continue
        counts[key] += 1
        names.setdefault(key, nickname or f"UID {uid}")
        last_text[key] = str(row.get("text") or "")[:40]
    return [
        {"uid": key, "nickname": names.get(key, key), "count": count, "last_text": last_text.get(key, "")}
        for key, count in counts.most_common(max(1, limit))
    ]


def build_word_cloud(rows: Sequence[dict[str, Any]], limit: int = 36) -> list[dict[str, Any]]:
    """轻量中文词云：整句 + 2~4 字 n-gram 计数，去重与停用词过滤。"""
    messages: list[str] = []
    for row in rows:
        cleaned = _clean_text(str(row.get("text") or ""))
        if cleaned:
            messages.append(cleaned)
    if not messages:
        return []

    counts: Counter[str] = Counter()
    for message in messages:
        seen: set[str] = set()
        compact = message.replace(" ", "")
        if 2 <= len(compact) <= 10 and compact not in _STOPWORDS:
            seen.add(compact)
        for run in _CJK_RUN_RE.findall(message):
            run = run.strip()
            if len(run) < 2:
                continue
            max_n = min(4, len(run))
            for n in range(2, max_n + 1):
                for start in range(0, len(run) - n + 1):
                    gram = run[start : start + n]
                    if gram in _STOPWORDS:
                        continue
                    if gram.isalpha() and gram.isascii() and n < 3 and len(gram) <= 2:
                        continue
                    seen.add(gram)
        for gram in seen:
            counts[gram] += 1

    candidates = [(text, count) for text, count in counts.items() if count >= 1]
    # 优先保留更长的完整短语：短词被更长词以几乎相同次数覆盖时丢弃
    candidates.sort(key=lambda item: (-item[1], -len(item[0])))
    selected: list[tuple[str, int]] = []
    for text, count in candidates:
        if len(selected) >= limit * 3:
            break
        dominated = False
        for chosen_text, chosen_count in selected:
            if text != chosen_text and text in chosen_text and chosen_count >= count * 0.85:
                dominated = True
                break
        if not dominated:
            selected.append((text, count))
        if len(selected) >= limit:
            break

    selected.sort(key=lambda item: (-item[1], -len(item[0])))
    max_count = max((count for _, count in selected), default=1)
    words = []
    for text, count in selected[:limit]:
        weight = max(1, int(round(10 * math.sqrt(count / max_count))))
        words.append({"text": text, "count": int(count), "weight": weight})
    return words


def analyze_rows(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """把数据库里某个房间的弹幕处理成前端所需的全部分析数据。"""
    ordered = sorted(rows, key=lambda row: float(row.get("captured_at") or 0))
    total = len(ordered)
    if not total:
        return {
            "total": 0,
            "unique_users": 0,
            "first_at": None,
            "last_at": None,
            "peak_per_minute": 0,
            "density": build_density([]),
            "highlights": [],
            "top_senders": [],
            "words": [],
            "sample": [],
        }
    users = {str(row.get("uid") or "") or str(row.get("nickname") or "") for row in ordered}
    users.discard("")
    density = build_density(ordered)
    bucket = max(1, int(density.get("bucket_seconds") or 60))
    peak = max((item["count"] for item in density["buckets"]), default=0)
    peak_per_minute = round(peak * 60.0 / bucket, 1)
    last_rows = [
        {
            "uid": row.get("uid", ""),
            "nickname": row.get("nickname", ""),
            "text": row.get("text", ""),
            "timeline": row.get("timeline", ""),
            "captured_at": row.get("captured_at"),
        }
        for row in ordered[-40:][::-1]
    ]
    return {
        "total": total,
        "unique_users": len(users),
        "first_at": ordered[0].get("captured_at"),
        "last_at": ordered[-1].get("captured_at"),
        "peak_per_minute": peak_per_minute,
        "density": density,
        "highlights": build_highlights(ordered),
        "top_senders": build_top_senders(ordered),
        "words": build_word_cloud(ordered),
        "sample": last_rows,
    }


def build_csv(rows: Iterable[dict[str, Any]]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["时间", "时间戳", "UID", "昵称", "弹幕内容", "直播间时间轴"])
    for row in rows:
        ts = float(row.get("captured_at") or 0)
        writer.writerow(
            [
                datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S"),
                f"{ts:.3f}",
                row.get("uid", ""),
                row.get("nickname", ""),
                row.get("text", ""),
                row.get("timeline", ""),
            ]
        )
    return "\ufeff" + buffer.getvalue()


def _fmt_srt(seconds: float) -> str:
    milliseconds = max(0, int(round(seconds * 1000)))
    hours, remainder = divmod(milliseconds, 3600_000)
    minutes, rem = divmod(remainder, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def build_srt(rows: Sequence[dict[str, Any]]) -> str:
    """把弹幕按秒聚合导出为 SRT 字幕，便于回放或剪辑叠字。"""
    ordered = sorted(rows, key=lambda row: float(row.get("captured_at") or 0))
    if not ordered:
        return ""
    start = float(ordered[0].get("captured_at") or 0)
    grouped: dict[int, list[str]] = defaultdict(list)
    for row in ordered:
        offset = max(0.0, float(row.get("captured_at") or 0) - start)
        bucket = int(offset // 2) * 2
        text = str(row.get("text") or "").strip()
        if text and text not in grouped[bucket]:
            grouped[bucket].append(text)
    lines: list[str] = []
    for index, bucket in enumerate(sorted(grouped), 1):
        lines.append(str(index))
        lines.append(f"{_fmt_srt(bucket)} --> {_fmt_srt(bucket + 2)}")
        lines.extend(grouped[bucket][:8])
        lines.append("")
    return "\n".join(lines)


def format_bytes(value: float) -> str:
    size = float(value or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def now_text() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")
