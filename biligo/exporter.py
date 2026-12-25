"""把录播分段 + 已归档弹幕导出为内嵌弹幕（ASS 烧录）的 MP4 视频。

只依赖标准库与内置 ffmpeg：
* 按录制的全局时间轴生成 libass 的 ASS 字幕（白色描边、等速从右向左滚动、自动分轨防重叠）；
* 单分段直接输入；多分段用 concat demuxer 顺序拼接作为输入；
* ffmpeg 重编码视频（libx264 veryfast）并烧录弹幕，音频转 AAC；输出到 exports/；
* 后台线程执行，支持进度查询与取消，关闭程序时自动结束 ffmpeg 子进程。
"""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from .config import EXPORT_DIR

log = logging.getLogger(__name__)

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
DANMAKU_DURATION = 8.0
MAX_EXPORT_DANMAKU = 12000


def _ass_time(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    total_cs = int(round(seconds * 100))
    hours, rem = divmod(total_cs, 360000)
    minutes, rem = divmod(rem, 6000)
    secs, cs = divmod(rem, 100)
    return f"{hours}:{minutes:02d}:{secs:02d}.{cs:02d}"


def _clean_text(text: Any, limit: int = 90) -> str:
    value = re.sub(r"\s+", " ", str(text or "")).strip()
    value = value.replace("\\", "/").replace("{", "(").replace("}", ")")
    value = "".join(ch for ch in value if ch >= " " and ch != "\x7f")
    return value[:limit]


def _text_width(text: str, font_size: float) -> float:
    width = 0.0
    for ch in text:
        code = ord(ch)
        if code >= 0x2E80 or 0xAC00 <= code <= 0xD7AF or 0x1F000 <= code <= 0x1FAFF:
            width += 1.0
        elif ch in "ilI.,:;'|! ":
            width += 0.32
        elif ch.isupper() or ch.isdigit():
            width += 0.62
        else:
            width += 0.52
    return width * font_size


def build_ass(danmaku: list[dict[str, Any]], width: int = 1920, height: int = 1080) -> str:
    """生成与视频分辨率匹配的 ASS 弹幕字幕（白色描边、自右向左等速滚动、分轨避让）。"""
    width = max(320, int(width))
    height = max(240, int(height))
    font_size = max(20.0, round(height * 0.047))
    line_height = round(font_size * 1.42)
    top_pad = round(height * 0.035)
    usable = max(line_height, height * 0.86 - top_pad)
    lanes = max(1, int(usable // line_height))
    speed = max(80.0, width / DANMAKU_DURATION)
    gap = max(18.0, font_size * 0.6)

    # 每个轨道记录上一行弹幕的 {start, width, speed}
    tail: list[dict[str, float] | None] = [None] * lanes
    events: list[str] = []
    count = 0
    items = sorted(
        (d for d in (danmaku or []) if _clean_text(d.get("text"))),
        key=lambda d: float(d.get("offset") or 0.0),
    )
    for item in items:
        if count >= MAX_EXPORT_DANMAKU:
            break
        start = max(0.0, float(item.get("offset") or 0.0))
        text = _clean_text(item.get("text"))
        text_width = _text_width(text, font_size)
        duration = (width + text_width) / speed
        chosen = -1
        for lane in range(lanes):
            prev = tail[lane]
            if prev is None:
                chosen = lane
                break
            # 上一条弹幕的右边缘是否已经完整进入画面并留出间隔
            moved = (start - prev["start"]) * prev["speed"]
            if moved >= prev["width"] + gap:
                chosen = lane
                break
        if chosen < 0:
            # 当前瞬间所有轨道都还没腾出空间：跳过这一条，避免重叠成一团
            continue
        tail[chosen] = {"start": start, "width": text_width, "speed": speed}
        y = int(top_pad + chosen * line_height + font_size)
        x1 = width + 12
        x2 = -int(text_width) - 12
        end = start + duration
        events.append(
            f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},Danmaku,,0,0,0,,"
            f"{{\\move({x1},{y},{x2},{y})}}{text}"
        )
        count += 1

    header = f"""[Script Info]
Title: BiliGo Danmaku
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 2
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Danmaku,Microsoft YaHei,{int(round(font_size))},&H00FFFFFF,&H00FFFFFF,&H00101010,&H80000000,-1,0,0,0,100,100,0,0,1,{max(2.0, font_size * 0.065):.2f},1,7,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    return header + "\n".join(events) + "\n"


def _probe_resolution(ffmpeg: str, video: Path) -> tuple[int, int]:
    try:
        result = subprocess.run(
            [ffmpeg, "-hide_banner", "-i", str(video)],
            capture_output=True,
            timeout=20,
            creationflags=CREATE_NO_WINDOW,
        )
        text = result.stderr.decode("utf-8", "replace")
        matches = re.findall(r"(?<!\d)(\d{3,5})x(\d{3,5})(?!\d)", text)
        for w, h in matches:
            width, height = int(w), int(h)
            if 240 <= width <= 7680 and 180 <= height <= 4320:
                return width, height
    except Exception:  # noqa: BLE001
        pass
    return 1920, 1080


def _safe_filename(title: str, started_at: float, suffix: str = "弹幕版") -> str:
    stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime(started_at or time.time()))
    name = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", str(title or "直播录制")).strip(" ._") or "直播录制"
    name = re.sub(r"\s+", " ", name)[:56]
    return f"{name}_{stamp}_{suffix}.mp4"


def _remove_tree(path: Path) -> None:
    for _ in range(15):
        shutil.rmtree(path, ignore_errors=True)
        if not path.exists():
            return
        time.sleep(0.12)


def _concat_escape(path: Path) -> str:
    text = path.resolve().as_posix().replace("'", "'\\''")
    return f"file '{text}'"


class RecordExporter:
    """管理录播“带弹幕视频”导出任务（后台线程 + 进度 + 取消）。"""

    def __init__(self, controller: Any) -> None:
        self.controller = controller
        self.jobs: dict[str, dict[str, Any]] = {}
        self._procs: dict[str, subprocess.Popen[Any]] = {}
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ 对外接口
    def status(self, rec_id: str) -> dict[str, Any] | None:
        with self._lock:
            job = self.jobs.get(rec_id)
            return dict(job) if job else None

    def start(self, rec_id: str) -> dict[str, Any]:
        detail = self.controller.record_detail(rec_id)
        if not detail:
            raise ValueError("录制不存在")
        status = str(detail.get("status") or "")
        if status in ("recording", "stopping"):
            raise ValueError("录制尚未结束，请停止录制后再导出弹幕版")
        if not detail.get("danmaku"):
            raise ValueError("这条录制没有采集到弹幕，无法导出弹幕版")
        files = detail.get("files") or []
        if not files:
            raise ValueError("这条录制没有可用的视频分段")
        with self._lock:
            existing = self.jobs.get(rec_id)
            if existing and existing.get("status") in ("queued", "running"):
                raise ValueError("该录制正在导出弹幕版，请稍候")
            job = {
                "rec_id": rec_id,
                "status": "queued",
                "progress": 0.0,
                "message": "准备导出…",
                "output": "",
                "output_name": "",
                "error": "",
                "created_at": time.time(),
                "started_at": None,
                "finished_at": None,
            }
            self.jobs[rec_id] = job
            public = dict(job)
        thread = threading.Thread(target=self._run, args=(rec_id,), name=f"export-{rec_id}", daemon=True)
        thread.start()
        return public

    def cancel(self, rec_id: str) -> bool:
        with self._lock:
            job = self.jobs.get(rec_id)
            if not job or job.get("status") not in ("queued", "running"):
                return False
            job["cancel"] = True
            proc = self._procs.get(rec_id)
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:  # noqa: BLE001
                pass
        return True

    def shutdown(self) -> None:
        with self._lock:
            rec_ids = list(self._procs)
        for rec_id in rec_ids:
            self.cancel(rec_id)
        deadline = time.time() + 4.0
        while time.time() < deadline:
            with self._lock:
                alive = [p for p in self._procs.values() if p.poll() is None]
            if not alive:
                break
            time.sleep(0.1)

    # ------------------------------------------------------------------ 后台执行
    def _update(self, rec_id: str, **fields: Any) -> None:
        with self._lock:
            job = self.jobs.get(rec_id)
            if job is not None:
                job.update(fields)

    def _run(self, rec_id: str) -> None:
        temp_dir: Path | None = None
        output_path: Path | None = None
        try:
            with self._lock:
                job = self.jobs.get(rec_id)
                if job is None:
                    return
                if job.get("cancel"):
                    job.update(status="cancelled", message="已取消", finished_at=time.time())
                    return
            detail = self.controller.record_detail(rec_id)
            if not detail:
                raise RuntimeError("录制不存在")
            ffmpeg = self.controller.ffmpeg_exe()
            if not ffmpeg:
                raise RuntimeError("找不到内置 ffmpeg，无法导出")
            files = sorted(detail.get("files") or [], key=lambda f: float(f.get("start_offset") or 0.0))
            base_dir = Path(str(detail.get("dir") or ""))
            sources: list[Path] = []
            for item in files:
                candidate = base_dir / str(item.get("name") or "")
                if not candidate.is_file():
                    raise RuntimeError(f"找不到录制文件：{item.get('name') or candidate}")
                sources.append(candidate)
            if not sources:
                raise RuntimeError("没有可用的视频分段")

            self._update(rec_id, status="running", started_at=time.time(), message="准备弹幕字幕…", progress=1.0)
            width, height = _probe_resolution(ffmpeg, sources[0])
            ass_text = build_ass(detail.get("danmaku") or [], width, height)

            EXPORT_DIR.mkdir(parents=True, exist_ok=True)
            base_name = _safe_filename(str(detail.get("title") or ""), float(detail.get("started_at") or 0.0))
            output_path = EXPORT_DIR / base_name
            index = 2
            while output_path.exists():
                output_path = EXPORT_DIR / base_name.replace(".mp4", f"_{index}.mp4")
                index += 1

            temp_dir = EXPORT_DIR / f".export_{rec_id}_{int(time.time() * 1000)}"
            temp_dir.mkdir(parents=True, exist_ok=True)
            (temp_dir / "danmaku.ass").write_text(ass_text, encoding="utf-8-sig")

            durations = [float(f.get("duration") or 0.0) for f in files]
            total = sum(durations) if sum(durations) > 0.5 else float(detail.get("duration") or 0.0)
            if total <= 0.5:
                total = max(1.0, float(detail.get("ended_at") or 0) - float(detail.get("started_at") or 0))

            cmd: list[str] = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
            if len(sources) == 1:
                cmd += ["-i", str(sources[0])]
            else:
                concat_file = temp_dir / "segments.txt"
                concat_file.write_text("\n".join(_concat_escape(p) for p in sources) + "\n", encoding="utf-8")
                cmd += ["-f", "concat", "-safe", "0", "-i", "segments.txt"]
            cmd += [
                "-vf", "ass=danmaku.ass",
                "-c:v", "libx264",
                "-preset", "veryfast",
                "-crf", "23",
                "-pix_fmt", "yuv420p",
                "-c:a", "aac",
                "-b:a", "160k",
                "-movflags", "+faststart",
                "-progress", "pipe:1",
                "-nostats",
                str(output_path),
            ]
            log.info("开始导出弹幕版视频：%s（%d 段，%d 条弹幕）", output_path.name, len(sources), len(detail.get("danmaku") or []))
            self._update(rec_id, message="正在烧录弹幕并转码…", progress=2.0)
            stderr_path = temp_dir / "ffmpeg.err"
            with open(stderr_path, "wb") as err_file:
                proc = subprocess.Popen(
                    cmd,
                    cwd=str(temp_dir),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=err_file,
                    creationflags=CREATE_NO_WINDOW,
                )
                with self._lock:
                    self._procs[rec_id] = proc
                    cancelled = bool((self.jobs.get(rec_id) or {}).get("cancel"))
                if cancelled and proc.poll() is None:
                    proc.terminate()
                try:
                    if proc.stdout is not None:
                        for raw_line in proc.stdout:
                            line = raw_line.decode("utf-8", "replace").strip()
                            if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                                try:
                                    sec = float(line.split("=", 1)[1]) / 1_000_000.0
                                except ValueError:
                                    continue
                                pct = max(2.0, min(99.0, sec / total * 100.0))
                                self._update(rec_id, progress=round(pct, 1))
                    returncode = proc.wait(timeout=1800)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    raise RuntimeError("导出超时")
                finally:
                    if proc.stdout is not None:
                        try:
                            proc.stdout.close()
                        except Exception:  # noqa: BLE001
                            pass
                    with self._lock:
                        self._procs.pop(rec_id, None)
            with self._lock:
                cancelled = bool((self.jobs.get(rec_id) or {}).get("cancel"))
            if cancelled:
                self._cleanup_partial(output_path)
                self._update(rec_id, status="cancelled", message="已取消导出", finished_at=time.time())
                return
            if returncode != 0:
                err_text = ""
                try:
                    err_text = stderr_path.read_text(encoding="utf-8", errors="replace").strip()
                except OSError:
                    pass
                tail = " / ".join(line for line in err_text.splitlines() if line.strip())[-360:]
                raise RuntimeError(f"ffmpeg 导出失败（exit={returncode}）{('：' + tail) if tail else ''}")
            if not output_path.is_file() or output_path.stat().st_size <= 0:
                raise RuntimeError("ffmpeg 未生成输出文件")
            if temp_dir is not None:
                _remove_tree(temp_dir)
                temp_dir = None
            self._update(
                rec_id,
                status="done",
                progress=100.0,
                message="导出完成",
                output=str(output_path),
                output_name=output_path.name,
                finished_at=time.time(),
            )
            log.info("弹幕版视频导出完成：%s（%.1f MB）", output_path.name, output_path.stat().st_size / 1024 / 1024)
        except Exception as exc:  # noqa: BLE001
            log.exception("导出弹幕版视频失败")
            self._cleanup_partial(output_path)
            self._update(
                rec_id,
                status="error",
                message="导出失败",
                error=str(exc),
                finished_at=time.time(),
            )
        finally:
            if temp_dir is not None:
                _remove_tree(temp_dir)

    @staticmethod
    def _cleanup_partial(path: Path | None) -> None:
        if path is None:
            return
        try:
            if path.exists():
                path.unlink()
        except OSError:
            pass
