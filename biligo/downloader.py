"""B 站原生视频下载器与合集追更订阅（不依赖 yt-dlp）。

只使用标准库 + 内置 ffmpeg：
* 解析 BV / av / b23.tv 短链 / 合集链接；
* 读取 DASH 视频 + 音频流并行/顺序下载，ffmpeg 合并 MP4 或转 MP3；
* 多 P 视频按页生成下载任务；合集订阅定期检查更新并自动入队。
"""

from __future__ import annotations

import logging
import queue
import re
import shutil
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .client import (
    AudioStream,
    BilibiliClient,
    BilibiliError,
    VideoInfo,
    VideoPage,
    VideoStream,
    DEFAULT_USER_AGENT,
)
from .config import DOWNLOAD_DIR, CACHE_DIR, resolve_path

log = logging.getLogger(__name__)

QUALITY_QN = {"best": 127, "1080p": 80, "720p": 64, "480p": 32}
QUALITY_LABELS = {
    "best": "最高画质",
    "1080p": "1080P",
    "720p": "720P",
    "480p": "480P",
    "audio": "仅音频 MP3",
}
# 从高到低的清晰度 id 排序
_QN_ORDER = [127, 126, 125, 120, 116, 112, 80, 74, 64, 32, 16]
_ILLEGAL_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


class DownloadCancelled(Exception):
    pass


def sanitize_filename(name: str, fallback: str = "video") -> str:
    text = _ILLEGAL_FILENAME_RE.sub(" ", name or "")
    text = " ".join(text.split()).strip(" .")
    if len(text) > 90:
        text = text[:90].rstrip(" .")
    return text or fallback


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    for index in range(2, 1000):
        candidate = path.with_name(f"{path.stem} ({index}){path.suffix}")
        if not candidate.exists():
            return candidate
    return path


def human_size(value: float) -> str:
    size = float(value or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def human_eta(seconds: float | None) -> str:
    if seconds is None or seconds < 0:
        return ""
    seconds = int(seconds)
    if seconds >= 3600:
        return f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def choose_video_stream(streams: list[VideoStream], quality: str) -> VideoStream | None:
    """按目标清晰度选流：不超过目标上限的最高档，同档优先 AVC。"""
    if not streams:
        return None
    target = QUALITY_QN.get(quality, 127)

    def rank_qn(qn: int) -> int:
        try:
            return _QN_ORDER.index(qn)
        except ValueError:
            return len(_QN_ORDER)

    def is_avc(item: VideoStream) -> bool:
        return str(item.codecs or "").lower().startswith("avc")

    limit_index = rank_qn(target)
    allowed = [item for item in streams if rank_qn(item.id) >= limit_index] or list(streams)
    # rank_qn 越小清晰度越高；allowed 中取排序最靠前（最清晰）的档位
    best_qn_index = min(rank_qn(item.id) for item in allowed)
    same_tier = [item for item in allowed if rank_qn(item.id) == best_qn_index]
    same_tier.sort(key=lambda item: (1 if is_avc(item) else 0, item.bandwidth), reverse=True)
    return same_tier[0]


def choose_audio_stream(streams: list[AudioStream]) -> AudioStream | None:
    if not streams:
        return None
    return max(streams, key=lambda item: item.bandwidth)


@dataclass
class DownloadJob:
    id: str
    url: str = ""
    quality: str = "best"
    out_dir: str = ""
    status: str = "queued"  # queued / running / done / error / cancelled / interrupted
    progress: float = 0.0
    speed: str = ""
    eta: str = ""
    title: str = ""
    filename: str = ""
    error: str = ""
    bvid: str = ""
    aid: int = 0
    cid: int = 0
    page: int = 0
    total_pages: int = 1
    duration: int = 0
    cover: str = ""
    owner: str = ""
    size: int = 0
    source: str = "manual"
    account_id: str = ""
    created_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    phase: str = ""
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)

    def to_public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "url": self.url,
            "quality": self.quality,
            "quality_label": QUALITY_LABELS.get(self.quality, self.quality),
            "out_dir": self.out_dir,
            "status": self.status,
            "progress": round(self.progress, 4),
            "speed": self.speed,
            "eta": self.eta,
            "title": self.title,
            "filename": self.filename,
            "error": self.error,
            "bvid": self.bvid,
            "cid": self.cid,
            "page": self.page,
            "total_pages": self.total_pages,
            "duration": self.duration,
            "cover": self.cover,
            "owner": self.owner,
            "size": self.size,
            "source": self.source,
            "created_at": self.created_at,
            "finished_at": self.finished_at,
            "phase": self.phase,
        }

    def to_db(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "bvid": self.bvid,
            "cid": self.cid,
            "page": self.page,
            "title": self.title,
            "quality": self.quality,
            "status": self.status,
            "filename": self.filename,
            "error": self.error,
            "size": self.size,
            "created_at": self.created_at,
            "finished_at": self.finished_at,
            "source": self.source,
        }


class DownloadManager:
    def __init__(self, controller: Any, workers: int = 2) -> None:
        self.controller = controller
        self.jobs: dict[str, DownloadJob] = {}
        self._queue: "queue.Queue[str]" = queue.Queue()
        self._lock = threading.RLock()
        self._closed = False
        self._subs_stop = threading.Event()
        self._subs_thread: threading.Thread | None = None
        try:
            for row in controller.db.list_downloads(80):
                job = DownloadJob(
                    id=row["id"],
                    quality=row.get("quality") or "best",
                    status=row.get("status") or "done",
                    title=row.get("title") or "",
                    filename=row.get("filename") or "",
                    error=row.get("error") or "",
                    bvid=row.get("bvid") or "",
                    cid=int(row.get("cid") or 0),
                    page=int(row.get("page") or 0),
                    size=int(row.get("size") or 0),
                    source=row.get("source") or "manual",
                    created_at=float(row.get("created_at") or time.time()),
                    finished_at=row.get("finished_at"),
                )
                self.jobs[job.id] = job
        except Exception:  # noqa: BLE001
            log.exception("加载下载历史失败")
        self._workers = [
            threading.Thread(target=self._worker_loop, name=f"download-{idx}", daemon=True)
            for idx in range(max(1, int(workers)))
        ]
        for thread in self._workers:
            thread.start()

    # ------------------------------------------------------------------ 队列
    def _enqueue(self, job: DownloadJob) -> DownloadJob:
        with self._lock:
            self.jobs[job.id] = job
        try:
            self.controller.db.upsert_download(job.to_db())
        except Exception:  # noqa: BLE001
            log.exception("写入下载历史失败")
        self._queue.put(job.id)
        self.controller.notify("downloads_changed")
        return job

    def cancel(self, download_id: str) -> None:
        job = self.jobs.get(download_id)
        if not job:
            return
        job.cancel_event.set()
        if job.status == "queued":
            job.status = "cancelled"
            job.eta = ""
            self.controller.notify("download_changed", download_id=download_id)
            self.controller.notify("downloads_changed")

    def remove(self, download_id: str) -> bool:
        job = self.jobs.get(download_id)
        if job is None:
            return False
        if job.status in ("queued", "running"):
            return False
        with self._lock:
            self.jobs.pop(download_id, None)
        try:
            self.controller.db.delete_download(download_id)
        except Exception:  # noqa: BLE001
            pass
        self.controller.notify("downloads_changed")
        return True

    def public_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            jobs = list(self.jobs.values())
        jobs.sort(key=lambda item: item.created_at, reverse=True)
        return [job.to_public() for job in jobs[:80]]

    # ------------------------------------------------------------------ 解析
    def parse_video(self, url: str) -> dict[str, Any]:
        client = self._client_for()
        parsed = client.parse_video_url(url)
        if parsed.get("kind") == "season":
            mid, season_id = int(parsed["mid"]), int(parsed["season_id"])
            season = client.get_season_archives(mid, season_id, page_num=1, page_size=30)
            if not season.title and not season.archives:
                raise BilibiliError(season.message or "合集不存在或无法访问")
            return {
                "kind": "season",
                "season": {
                    "mid": mid,
                    "season_id": season_id,
                    "title": season.title or f"合集 {season_id}",
                    "cover": season.cover,
                    "total": season.total or len(season.archives),
                },
                "archives": [
                    {
                        "bvid": item.bvid,
                        "title": item.title,
                        "cover": item.cover,
                        "duration": item.duration,
                        "pubdate": item.pubdate,
                    }
                    for item in season.archives[:12]
                ],
            }
        info = client.get_video_info(bvid=parsed.get("bvid"), aid=parsed.get("aid"))
        pages = info.pages or ([VideoPage(index=1, cid=info.cid, title=info.title, duration=info.duration)] if info.cid else [])
        return {
            "kind": "video",
            "video": {
                "bvid": info.bvid,
                "aid": info.aid,
                "cid": info.cid,
                "title": info.title,
                "cover": info.cover,
                "duration": info.duration,
                "desc": info.desc,
                "owner_mid": info.owner_mid,
                "owner_name": info.owner_name,
            },
            "pages": [
                {"index": page.index, "cid": page.cid, "title": page.title, "duration": page.duration}
                for page in pages
            ],
            "season": (
                {
                    "season_id": info.season.season_id,
                    "mid": info.season.mid,
                    "title": info.season.title,
                    "cover": info.season.cover,
                    "ep_count": info.season.ep_count,
                }
                if info.season
                else None
            ),
        }

    def enqueue_from_parse(
        self,
        payload: dict[str, Any],
        quality: str = "best",
        pages: Iterable[int] | None = None,
        out_dir: str | Path | None = None,
        account_id: str = "",
        source: str = "manual",
        cookie: str = "",
    ) -> list[DownloadJob]:
        """根据解析结果把指定分 P 加入下载队列。"""
        quality = quality if quality in QUALITY_LABELS else "best"
        video = payload.get("video") if isinstance(payload, dict) else None
        if not video:
            raise ValueError("缺少视频信息，请先解析链接")
        page_list = payload.get("pages") or []
        total_pages = len(page_list) or 1
        wanted = set(int(x) for x in pages) if pages else None
        selected = [p for p in page_list if wanted is None or int(p.get("index", 0)) in wanted]
        if not selected:
            selected = page_list[:1]
        target = self._resolve_out_dir(out_dir)
        resolved_cookie = cookie or self._cookie_for(account_id)
        bvid = str(video.get("bvid") or "")
        jobs: list[DownloadJob] = []
        for page in selected:
            index = int(page.get("index") or 1)
            part_title = str(page.get("title") or "")
            if total_pages > 1:
                title = (
                    f"{video.get('title')} - P{index} {part_title}".strip()
                    if part_title and part_title != video.get("title")
                    else f"{video.get('title')} - P{index}"
                )
            else:
                title = str(video.get("title") or bvid)
            job = DownloadJob(
                id=uuid.uuid4().hex[:10],
                url=f"https://www.bilibili.com/video/{bvid}" + (f"?p={index}" if total_pages > 1 else ""),
                quality=quality,
                out_dir=str(target),
                title=title,
                bvid=bvid,
                aid=int(video.get("aid") or 0),
                cid=int(page.get("cid") or 0),
                page=index,
                total_pages=total_pages,
                duration=int(page.get("duration") or video.get("duration") or 0),
                cover=str(video.get("cover") or ""),
                owner=str(video.get("owner_name") or ""),
                source=source,
                account_id=account_id,
            )
            job._cookie = resolved_cookie  # type: ignore[attr-defined]
            self._enqueue(job)
            jobs.append(job)
        log.info("已加入下载队列：%s（%d 个任务）", video.get("title") or bvid, len(jobs))
        return jobs

    def start_video_download(self, url: str, quality: str = "best", out_dir: str | Path | None = None) -> str:
        """兼容旧接口：解析链接后加入下载队列，返回第一个任务 id。"""
        url = (url or "").strip()
        if not url:
            raise ValueError("请先输入视频链接")
        if not (url.startswith("http://") or url.startswith("https://") or re.fullmatch(r"BV[0-9A-Za-z]{10}", url) or re.fullmatch(r"av\d+", url, re.IGNORECASE)):
            raise ValueError("请输入 B 站视频链接、BV 号或合集链接")
        payload = self.parse_video(url)
        if payload.get("kind") == "season":
            raise ValueError("这是合集链接，请使用「订阅合集追更」或通过批量下载功能下载")
        jobs = self.enqueue_from_parse(payload, quality=quality, out_dir=out_dir)
        return jobs[0].id

    # ------------------------------------------------------------------ 工具
    def _client_for(self, account_id: str = "", cookie: str = "") -> BilibiliClient:
        raw = cookie or self._cookie_for(account_id)
        return BilibiliClient(raw, timeout=max(8.0, float(self.controller.cfg.timeout_seconds) + 3.0))

    def _cookie_for(self, account_id: str = "") -> str:
        if account_id:
            account = self.controller.cfg.account_by_id(account_id)
            if account and account.cookie:
                return account.cookie
        task = self.controller.active_task()
        return task.cookie if task is not None else ""

    def _resolve_out_dir(self, out_dir: str | Path | None) -> Path:
        target = Path(out_dir).expanduser() if out_dir else DOWNLOAD_DIR
        if not target.is_absolute():
            target = resolve_path(target)
        target = target.resolve()
        target.mkdir(parents=True, exist_ok=True)
        return target

    def _update(self, job: DownloadJob, **fields: Any) -> None:
        for key, value in fields.items():
            setattr(job, key, value)
        self.controller.notify("download_changed", download_id=job.id)

    # ------------------------------------------------------------------ 工作线程
    def _worker_loop(self) -> None:
        while not self._closed:
            try:
                job_id = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            job = self.jobs.get(job_id)
            if job is None:
                continue
            if job.status == "cancelled" or job.cancel_event.is_set():
                continue
            self._run_job(job)

    def _run_job(self, job: DownloadJob) -> None:
        started = time.monotonic()
        self._update(job, status="running", progress=0.0, error="", phase="解析视频流…", speed="", eta="")
        try:
            self.controller.db.upsert_download(job.to_db())
        except Exception:  # noqa: BLE001
            pass
        download_dir = Path(job.out_dir)
        download_dir.mkdir(parents=True, exist_ok=True)
        temp_dir = CACHE_DIR / "download_tmp" / job.id
        temp_dir.mkdir(parents=True, exist_ok=True)
        ffmpeg_dir = self.controller.ffmpeg_dir()
        ffmpeg = str(Path(ffmpeg_dir) / "ffmpeg.exe") if ffmpeg_dir else ""
        if not ffmpeg or not Path(ffmpeg).exists():
            alt = shutil.which("ffmpeg")
            if alt:
                ffmpeg = alt
            else:
                raise RuntimeError("找不到内置 ffmpeg，无法合并或转码")
        cookie = getattr(job, "_cookie", "") or self._cookie_for(job.account_id)
        client = BilibiliClient(cookie, timeout=max(10.0, float(self.controller.cfg.timeout_seconds) + 5.0))
        try:
            streams = client.get_video_streams(
                bvid=job.bvid or None, aid=job.aid or None, cid=job.cid, qn=QUALITY_QN.get(job.quality, 127)
            )
            if job.quality == "audio":
                audio = choose_audio_stream(streams.audios)
                if audio is None:
                    raise RuntimeError("该视频没有可用的音频流")
                self._update(job, phase="下载音频…", eta="")
                audio_path = temp_dir / "audio.m4s"
                self._download_stream(
                    [audio.url, *audio.backup_urls],
                    audio_path,
                    job,
                    progress_start=0.0,
                    progress_span=0.95,
                    expect_total=0,
                    referer=f"https://www.bilibili.com/video/{job.bvid}/",
                )
                self._check_cancel(job)
                self._update(job, phase="转码 MP3…", speed="", eta="", progress=0.97)
                output = unique_path(download_dir / f"{sanitize_filename(job.title)} [{job.bvid}].mp3")
                result = self._run_ffmpeg(
                    [
                        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                        "-i", str(audio_path), "-vn", "-c:a", "libmp3lame", "-b:a", "192k", str(output),
                    ],
                    600,
                )
                if result != 0 or not output.exists():
                    raise RuntimeError(f"ffmpeg 转码失败（exit={result}）")
                size = output.stat().st_size
                self._update(
                    job,
                    status="done",
                    progress=1.0,
                    filename=str(output),
                    size=size,
                    phase="",
                    speed="",
                    eta="",
                    finished_at=time.time(),
                )
            else:
                video = choose_video_stream(streams.videos, job.quality)
                if video is None and streams.durls:
                    durl = streams.durls[0]
                    self._update(job, phase="下载视频…", eta="")
                    merged = temp_dir / "direct.bin"
                    self._download_stream(
                        [durl.url, *durl.backup_urls],
                        merged,
                        job,
                        progress_start=0.0,
                        progress_span=0.95,
                        expect_total=durl.size,
                        referer=f"https://www.bilibili.com/video/{job.bvid}/",
                    )
                    self._check_cancel(job)
                    output = unique_path(self._output_filename(download_dir, job, ".mp4"))
                    shutil.copyfile(merged, output)
                else:
                    if video is None:
                        raise RuntimeError("该视频没有可用的视频流")
                    audio = choose_audio_stream(streams.audios)
                    if audio is None:
                        raise RuntimeError("该视频没有可用的音频流")
                    video_path = temp_dir / "video.m4s"
                    audio_path = temp_dir / "audio.m4s"
                    self._update(job, phase="下载视频…", eta="")
                    video_size = self._download_stream(
                        [video.url, *video.backup_urls],
                        video_path,
                        job,
                        progress_start=0.0,
                        progress_span=0.82,
                        expect_total=int(video.bandwidth * job.duration / 8) if job.duration else 0,
                        referer=f"https://www.bilibili.com/video/{job.bvid}/",
                    )
                    self._check_cancel(job)
                    self._update(job, phase="下载音频…", eta="")
                    audio_size = self._download_stream(
                        [audio.url, *audio.backup_urls],
                        audio_path,
                        job,
                        progress_start=0.82,
                        progress_span=0.13,
                        expect_total=int(audio.bandwidth * job.duration / 8) if job.duration else 0,
                        referer=f"https://www.bilibili.com/video/{job.bvid}/",
                    )
                    self._check_cancel(job)
                    self._update(job, phase="合并 MP4…", speed="", eta="", progress=0.96)
                    output = unique_path(self._output_filename(download_dir, job, ".mp4"))
                    result = self._run_ffmpeg(
                        [
                            ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                            "-i", str(video_path), "-i", str(audio_path),
                            "-c", "copy", "-movflags", "+faststart", str(output),
                        ],
                        1800,
                    )
                    if result != 0 or not output.exists():
                        raise RuntimeError(f"ffmpeg 合并失败（exit={result}）")
                size = output.stat().st_size
                self._update(
                    job,
                    status="done",
                    progress=1.0,
                    filename=str(output),
                    size=size,
                    phase="",
                    speed="",
                    eta="",
                    finished_at=time.time(),
                )
            elapsed = max(0.1, time.monotonic() - started)
            log.info(
                "下载完成：%s（%s，耗时 %.0f 秒）",
                job.title,
                human_size(job.size),
                elapsed,
            )
            self.controller.notify("toast", level="success", message=f"下载完成：{job.title}")
        except DownloadCancelled:
            self._update(job, status="cancelled", phase="", speed="", eta="", finished_at=time.time())
            log.info("下载已取消：%s", job.title)
        except Exception as exc:  # noqa: BLE001
            message = str(exc).strip().splitlines()[-1] if str(exc).strip() else exc.__class__.__name__
            self._update(job, status="error", error=message, phase="", speed="", eta="", finished_at=time.time())
            log.warning("下载失败：%s：%s", job.title, exc)
            self.controller.notify("toast", level="error", message=f"下载失败：{message}")
        finally:
            try:
                self.controller.db.upsert_download(job.to_db())
            except Exception:  # noqa: BLE001
                pass
            self.controller.notify("downloads_changed")
            try:
                if temp_dir.exists():
                    shutil.rmtree(temp_dir, ignore_errors=True)
            except OSError:
                pass

    def _output_filename(self, out_dir: Path, job: DownloadJob, suffix: str) -> Path:
        base = sanitize_filename(job.title)
        suffix_tag = f" [{job.bvid}]"
        if job.total_pages > 1:
            suffix_tag = f" P{job.page}{suffix_tag}"
        return out_dir / f"{base}{suffix_tag}{suffix}"

    def _check_cancel(self, job: DownloadJob) -> None:
        if job.cancel_event.is_set():
            raise DownloadCancelled()

    def _run_ffmpeg(self, cmd: list[str], timeout: float) -> int:
        import subprocess

        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("ffmpeg 处理超时") from exc
        if proc.returncode != 0:
            err = (proc.stderr or b"").decode("utf-8", "replace").strip()
            if err:
                log.warning("ffmpeg 输出：%s", err[-300:])
        return int(proc.returncode)

    def _download_stream(
        self,
        urls: Iterable[str],
        dest: Path,
        job: DownloadJob,
        progress_start: float,
        progress_span: float,
        expect_total: int,
        referer: str,
    ) -> int:
        import urllib.error
        import urllib.request

        last_error: Exception | None = None
        for url in [u for u in urls if u]:
            self._check_cancel(job)
            try:
                request = urllib.request.Request(
                    url,
                    headers={
                        "User-Agent": DEFAULT_USER_AGENT,
                        "Referer": referer,
                        "Origin": "https://www.bilibili.com",
                        "Accept": "*/*",
                    },
                )
                with urllib.request.urlopen(request, timeout=25) as response, open(dest, "wb") as handle:
                    header_total = int(response.headers.get("Content-Length") or 0)
                    total = header_total or int(expect_total or 0)
                    downloaded = 0
                    last_emit = 0.0
                    speed_samples: list[tuple[float, int]] = []
                    while True:
                        self._check_cancel(job)
                        chunk = response.read(256 * 1024)
                        if not chunk:
                            break
                        handle.write(chunk)
                        downloaded += len(chunk)
                        now = time.monotonic()
                        speed_samples.append((now, downloaded))
                        if now - last_emit >= 0.25 or downloaded == total:
                            last_emit = now
                            while len(speed_samples) > 2 and now - speed_samples[0][0] > 3.0:
                                speed_samples.pop(0)
                            if len(speed_samples) >= 2:
                                dt = max(0.001, speed_samples[-1][0] - speed_samples[0][0])
                                speed = (speed_samples[-1][1] - speed_samples[0][1]) / dt
                            else:
                                speed = 0.0
                            ratio = (downloaded / total) if total > 0 else 0.0
                            progress = progress_start + progress_span * min(1.0, ratio)
                            eta = human_eta((total - downloaded) / speed) if speed > 0 and total > downloaded else ""
                            self._update(job, progress=progress, speed=f"{human_size(speed)}/s" if speed else "", eta=eta)
                    if downloaded <= 0:
                        raise RuntimeError("下载内容为空")
                    return downloaded
            except DownloadCancelled:
                raise
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                log.warning("下载流失败，尝试备用地址：%s", exc)
                continue
        raise RuntimeError(f"下载失败：{last_error or '没有可用地址'}")

    # ------------------------------------------------------------------ 订阅追更
    def add_subscription(self, payload: dict[str, Any]) -> dict[str, Any]:
        quality = str(payload.get("quality") or "best")
        if quality not in QUALITY_LABELS:
            quality = "best"
        client = self._client_for(cookie=str(payload.get("cookie") or ""), account_id=str(payload.get("account_id") or ""))
        kind = str(payload.get("kind") or "season")
        sub_id = uuid.uuid4().hex[:10]
        now = time.time()
        if kind == "season":
            mid = int(payload.get("mid") or 0)
            season_id = int(payload.get("season_id") or 0)
            if mid <= 0 or season_id <= 0:
                raise ValueError("缺少合集 mid / season_id")
            season = client.get_season_archives(mid, season_id, page_num=1, page_size=30)
            if not season.title and not season.archives:
                raise BilibiliError(season.message or "无法获取合集信息")
            title = season.title or f"合集 {season_id}"
            cover = season.cover
            sub = {
                "id": sub_id,
                "kind": "season",
                "mid": str(mid),
                "season_id": str(season_id),
                "bvid": "",
                "title": title,
                "cover": cover,
                "quality": quality,
                "account_id": str(payload.get("account_id") or ""),
                "enabled": True,
                "created_at": now,
                "last_check": None,
                "last_new_at": None,
                "last_error": "",
                "meta": {"total": season.total},
            }
            initial_keys = [item.bvid for item in season.archives if item.bvid]
            self.controller.db.add_subscription(sub)
            self.controller.db.mark_subscription_seen(sub_id, initial_keys)
            self.controller.db.update_subscription(sub_id, last_check=now)
            if payload.get("download_latest") and season.archives:
                latest = season.archives[0]
                self._download_archive(client, latest.bvid, quality, payload, sub_id)
        else:
            bvid = str(payload.get("bvid") or "").strip()
            if not bvid:
                # 允许传入视频链接
                parsed = client.parse_video_url(str(payload.get("url") or ""))
                if parsed.get("kind") != "video":
                    raise ValueError("订阅多 P 视频需要视频链接或 BV 号")
                bvid = str(parsed.get("bvid") or "")
                if not bvid and parsed.get("aid"):
                    bvid = client.get_video_info(aid=parsed["aid"]).bvid
            info = client.get_video_info(bvid=bvid)
            sub = {
                "id": sub_id,
                "kind": "multi",
                "mid": str(info.owner_mid),
                "season_id": "",
                "bvid": info.bvid,
                "title": info.title,
                "cover": info.cover,
                "quality": quality,
                "account_id": str(payload.get("account_id") or ""),
                "enabled": True,
                "created_at": now,
                "last_check": now,
                "last_new_at": None,
                "last_error": "",
                "meta": {"page_count": len(info.pages)},
            }
            self.controller.db.add_subscription(sub)
            self.controller.db.mark_subscription_seen(
                sub_id, [f"{info.bvid}:{page.cid}" for page in info.pages]
            )
        log.info("已订阅追更：%s", sub["title"])
        self.controller.notify("subscriptions_changed")
        return self.controller.db.get_subscription(sub_id) or sub

    def _download_archive(
        self,
        client: BilibiliClient,
        bvid: str,
        quality: str,
        payload: dict[str, Any],
        source: str,
    ) -> list[DownloadJob]:
        info = client.get_video_info(bvid=bvid)
        page = info.pages[0] if info.pages else VideoPage(index=1, cid=info.cid, title=info.title, duration=info.duration)
        job = DownloadJob(
            id=uuid.uuid4().hex[:10],
            url=f"https://www.bilibili.com/video/{info.bvid}",
            quality=quality,
            out_dir=str(self._resolve_out_dir(payload.get("out_dir"))),
            title=info.title,
            bvid=info.bvid,
            aid=info.aid,
            cid=page.cid,
            page=page.index,
            total_pages=1,
            duration=page.duration or info.duration,
            cover=info.cover,
            owner=info.owner_name,
            source=source,
            account_id=str(payload.get("account_id") or ""),
        )
        job._cookie = str(payload.get("cookie") or "") or self._cookie_for(job.account_id)  # type: ignore[attr-defined]
        self._enqueue(job)
        return [job]

    def check_subscription(self, sub_id: str) -> dict[str, Any]:
        sub = self.controller.db.get_subscription(sub_id)
        if sub is None:
            return {"ok": False, "new": 0, "message": "订阅不存在"}
        now = time.time()
        try:
            client = self._client_for(account_id=str(sub.get("account_id") or ""))
            new_items: list[str] = []
            if sub["kind"] == "season":
                season = client.get_season_archives(int(sub["mid"]), int(sub["season_id"]), page_num=1, page_size=30)
                if season.message and not season.archives:
                    raise BilibiliError(season.message)
                seen = self.controller.db.subscription_seen(sub_id)
                if not seen:
                    # 防止首次检查把全部历史视频当新视频下载
                    self.controller.db.mark_subscription_seen(sub_id, [item.bvid for item in season.archives])
                    self.controller.db.update_subscription(
                        sub_id, last_check=now, last_error="", meta={"total": season.total}
                    )
                    self.controller.notify("subscriptions_changed")
                    return {"ok": True, "new": 0, "message": "已初始化订阅记录"}
                fresh = [item for item in season.archives if item.bvid not in seen]
                # 按发布时间从旧到新入队
                fresh.sort(key=lambda item: item.pubdate)
                for item in fresh:
                    self._download_archive(
                        client,
                        item.bvid,
                        str(sub.get("quality") or "best"),
                        {"account_id": sub.get("account_id") or "", "out_dir": None},
                        "subscription",
                    )
                    new_items.append(item.title or item.bvid)
                self.controller.db.mark_subscription_seen(sub_id, [item.bvid for item in fresh])
                self.controller.db.update_subscription(
                    sub_id,
                    last_check=now,
                    last_new_at=now if fresh else sub.get("last_new_at"),
                    last_error="",
                    title=season.title or sub.get("title") or "",
                    cover=season.cover or sub.get("cover") or "",
                    meta={"total": season.total},
                )
            else:
                info = client.get_video_info(bvid=sub["bvid"])
                seen = self.controller.db.subscription_seen(sub_id)
                if not seen:
                    self.controller.db.mark_subscription_seen(
                        sub_id, [f"{info.bvid}:{page.cid}" for page in info.pages]
                    )
                    self.controller.db.update_subscription(sub_id, last_check=now, last_error="")
                    self.controller.notify("subscriptions_changed")
                    return {"ok": True, "new": 0, "message": "已初始化订阅记录"}
                fresh_pages = [page for page in info.pages if f"{info.bvid}:{page.cid}" not in seen]
                if fresh_pages:
                    payload = {
                        "video": {
                            "bvid": info.bvid,
                            "aid": info.aid,
                            "cid": info.cid,
                            "title": info.title,
                            "cover": info.cover,
                            "duration": info.duration,
                            "owner_name": info.owner_name,
                        },
                        "pages": [
                            {"index": p.index, "cid": p.cid, "title": p.title, "duration": p.duration}
                            for p in info.pages
                        ],
                    }
                    self.enqueue_from_parse(
                        payload,
                        quality=str(sub.get("quality") or "best"),
                        pages=[p.index for p in fresh_pages],
                        account_id=str(sub.get("account_id") or ""),
                        source="subscription",
                    )
                    new_items = [f"P{p.index} {p.title}" for p in fresh_pages]
                    self.controller.db.mark_subscription_seen(
                        sub_id, [f"{info.bvid}:{p.cid}" for p in fresh_pages]
                    )
                self.controller.db.update_subscription(
                    sub_id,
                    last_check=now,
                    last_new_at=now if fresh_pages else sub.get("last_new_at"),
                    last_error="",
                    meta={"page_count": len(info.pages)},
                )
            if new_items:
                log.info("订阅「%s」发现更新：%s", sub.get("title") or sub_id, "、".join(new_items[:3]))
                self.controller.notify("toast", level="info", message=f"追更发现新视频：{new_items[0]}")
            self.controller.notify("subscriptions_changed")
            return {"ok": True, "new": len(new_items), "message": f"发现 {len(new_items)} 个更新" if new_items else "暂无更新"}
        except Exception as exc:  # noqa: BLE001
            self.controller.db.update_subscription(sub_id, last_check=now, last_error=str(exc))
            self.controller.notify("subscriptions_changed")
            log.warning("检查订阅失败：%s", exc)
            return {"ok": False, "new": 0, "message": str(exc)}

    def check_all_subscriptions(self, force: bool = False) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for sub in self.controller.db.list_subscriptions():
            if not sub.get("enabled"):
                continue
            last = float(sub.get("last_check") or 0)
            if not force and last and time.time() - last < 60:
                continue
            results.append({"id": sub["id"], "title": sub.get("title", ""), **self.check_subscription(sub["id"])})
        return results

    def remove_subscription(self, sub_id: str) -> bool:
        self.controller.db.delete_subscription(sub_id)
        self.controller.notify("subscriptions_changed")
        return True

    def set_subscription_enabled(self, sub_id: str, enabled: bool) -> None:
        self.controller.db.update_subscription(sub_id, enabled=bool(enabled))
        self.controller.notify("subscriptions_changed")

    def start_scheduler(self) -> None:
        if self._subs_thread is not None and self._subs_thread.is_alive():
            return

        def loop() -> None:
            if self._subs_stop.wait(25.0):
                return
            while not self._subs_stop.is_set():
                try:
                    if self.controller.db.list_subscriptions():
                        self.check_all_subscriptions()
                except Exception:  # noqa: BLE001
                    log.exception("定时检查订阅失败")
                if self._subs_stop.wait(600.0):
                    return

        self._subs_thread = threading.Thread(target=loop, name="subs-scheduler", daemon=True)
        self._subs_thread.start()

    def shutdown(self) -> None:
        self._closed = True
        self._subs_stop.set()
        for job in list(self.jobs.values()):
            if job.status in ("queued", "running"):
                job.cancel_event.set()
