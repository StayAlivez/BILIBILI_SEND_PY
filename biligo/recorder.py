"""直播录播与弹幕采集：开播监控、ffmpeg 分段录制、弹幕归档。

* RecorderManager 管理监控线程、活跃录制与弹幕采集器；
* 录制使用 FLV 直播流 + ffmpeg ``-c copy`` 分段为 MP4，停止时发送 q 优雅收尾；
* 录制期间自动把直播间弹幕写入 SQLite，供回放同步与弹幕工坊分析。
"""

from __future__ import annotations

import logging
import os
import shutil
import signal
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .client import BilibiliClient, BilibiliError, DEFAULT_USER_AGENT, HistoryDanmaku
from .config import RECORD_QN_LABELS
from .live_ws import LiveDanmakuStream, LiveWsError
from .workshop import build_highlights

log = logging.getLogger(__name__)

COLLECT_INTERVAL = 3.0
DEFAULT_SEGMENT_MINUTES = 30


@dataclass
class RecordSegment:
    name: str
    bytes: int = 0
    start_offset: float = 0.0
    duration: float = 0.0

    def to_public(self, rec_id: str) -> dict[str, Any]:
        return {
            "name": self.name,
            "bytes": self.bytes,
            "start_offset": round(self.start_offset, 2),
            "duration": round(self.duration, 2),
            "url": f"/media/records/{rec_id}/{self.name}",
        }


@dataclass
class RecordState:
    id: str
    task_id: str
    room_id: int
    title: str
    anchor: str
    quality: str
    qn: int
    status: str  # recording / stopping / done / error
    dir: str
    started_at: float
    ended_at: float | None = None
    total_bytes: int = 0
    duration: float = 0.0
    error: str = ""
    auto: bool = False
    files: list[dict[str, Any]] = field(default_factory=list)
    highlights: list[dict[str, Any]] = field(default_factory=list)
    stop_requested: bool = False
    last_error_text: str = ""

    def to_public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "task_id": self.task_id,
            "room_id": self.room_id,
            "title": self.title,
            "anchor": self.anchor,
            "quality": self.quality,
            "qn": self.qn,
            "status": self.status,
            "dir": self.dir,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "total_bytes": self.total_bytes,
            "duration": round(self.duration, 2),
            "error": self.error,
            "auto": self.auto,
            "files": self.files,
            "highlights": self.highlights,
        }


class DanmakuCollector:
    """持续轮询某直播间最近弹幕并写入 SQLite。"""

    def __init__(self, manager: "RecorderManager", task_id: str, room_id: int, cookie: str) -> None:
        self.manager = manager
        self.db = manager.db
        self.task_id = task_id
        self.room_id = int(room_id)
        self.cookie = cookie
        self.reasons: set[str] = set()
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None
        self.running = False
        self.error = ""
        self.last_at: float | None = None
        self.captured = 0
        self.started_at: float | None = None
        self._seen: set[tuple[str, str, str]] = set()
        self._lock = threading.Lock()
        self._notify_at = 0.0

    def start(self) -> None:
        if self.running:
            return
        self.running = True
        self.stop.clear()
        self.error = ""
        self.started_at = time.time()
        self.captured = 0
        self._seen.clear()
        self.thread = threading.Thread(target=self._loop, name=f"collect-{self.task_id}", daemon=True)
        self.thread.start()
        self.manager._notify_collector(self.task_id)

    def stop_worker(self) -> None:
        self.stop.set()
        self.running = False
        self.manager._notify_collector(self.task_id)

    def _loop(self) -> None:
        client = BilibiliClient(self.cookie, timeout=10.0)
        try:
            room = client.resolve_room(self.room_id)
            real_room = room.room_id or self.room_id
        except BilibiliError as exc:
            self.error = f"解析直播间失败：{exc}"
            self.running = False
            self.manager._notify_collector(self.task_id)
            return

        def ingest(items: list[dict[str, Any]]) -> None:
            fresh: list[dict[str, Any]] = []
            for raw in items:
                key = (str(raw.get("uid") or ""), str(raw.get("text") or ""), str(raw.get("timeline") or ""))
                if not key[1] or key in self._seen:
                    continue
                self._seen.add(key)
                fresh.append(
                    {
                        "uid": key[0],
                        "nickname": str(raw.get("nickname") or ""),
                        "text": key[1],
                        "timeline": key[2],
                        "captured_at": time.time(),
                        "is_admin": bool(raw.get("is_admin")),
                    }
                )
            if len(self._seen) > 5000:
                self._seen = set(list(self._seen)[-3000:])
            if fresh:
                inserted = self.db.add_danmaku_bulk(real_room, fresh)
                self.captured += inserted
                self.last_at = time.time()
                self.error = ""
                self.manager._notify_collector(self.task_id, workshop=True)
            elif time.time() - self._notify_at > 2.0:
                self._notify_at = time.time()
                self.manager._notify_collector(self.task_id)

        # 1) WebSocket 实时弹幕
        ws_ok = False
        failures = 0
        while not self.stop.is_set():
            try:
                stream = LiveDanmakuStream(self.cookie, real_room, timeout=10.0)

                def on_connected() -> None:
                    self.error = ""
                    self.manager._notify_collector(self.task_id)
                    self.manager._notify_collector(self.task_id, workshop=True)

                for raw in stream.iter_items(self.stop, on_connected=on_connected):
                    ws_ok = True
                    failures = 0
                    ingest([raw])
                if self.stop.is_set():
                    break
                failures += 1
            except LiveWsError as exc:
                failures += 1
                self.error = str(exc)
                self.manager._notify_collector(self.task_id)
            except Exception as exc:  # noqa: BLE001
                failures += 1
                self.error = f"采集异常：{exc}"
                log.exception("采集弹幕 WebSocket 异常")
            if (failures >= 2 and not ws_ok) or failures >= 5:
                break
            if self.stop.wait(2.0):
                break

        # 2) 兜底：轮询历史弹幕接口
        if not self.stop.is_set():
            log.info("弹幕采集回退轮询 gethistory 接口")
            while not self.stop.is_set():
                try:
                    items = client.get_room_history(real_room, 60)
                    ingest(
                        [
                            {
                                "uid": item.uid,
                                "nickname": item.nickname,
                                "text": item.text,
                                "timeline": item.timeline,
                                "is_admin": item.is_admin,
                            }
                            for item in items
                        ]
                    )
                    self.error = ""
                except BilibiliError as exc:
                    self.error = str(exc)
                    self.manager._notify_collector(self.task_id)
                    if self.stop.wait(6.0):
                        break
                    continue
                except Exception as exc:  # noqa: BLE001
                    self.error = f"采集异常：{exc}"
                    log.exception("采集弹幕异常")
                    self.manager._notify_collector(self.task_id)
                    if self.stop.wait(6.0):
                        break
                    continue
                if self.stop.wait(COLLECT_INTERVAL):
                    break
        self.running = False
        self.manager._notify_collector(self.task_id)

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "task_id": self.task_id,
                "room_id": self.room_id,
                "running": self.running,
                "reasons": sorted(self.reasons),
                "manual": "manual" in self.reasons,
                "error": self.error,
                "last_at": self.last_at,
                "captured": self.captured,
                "started_at": self.started_at,
                "total_archived": self.db.danmaku_count(self.room_id),
            }


class RecorderManager:
    def __init__(self, controller: Any) -> None:
        self.controller = controller
        self.cfg = controller.cfg
        self.db = controller.db
        self.active: dict[str, RecordState] = {}
        self._procs: dict[str, subprocess.Popen[bytes]] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._monitor_stop = threading.Event()
        self._monitor_thread: threading.Thread | None = None
        self._monitor_busy: set[str] = set()
        self._next_check: dict[str, float] = {}
        self._cooldown_until: dict[str, float] = {}
        self.collectors: dict[str, DanmakuCollector] = {}
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ 生命周期
    def start(self) -> None:
        if self._monitor_thread is not None and self._monitor_thread.is_alive():
            return
        self._monitor_thread = threading.Thread(target=self._monitor_loop, name="room-monitor", daemon=True)
        self._monitor_thread.start()

    def shutdown(self) -> None:
        self._monitor_stop.set()
        for rec_id in list(self.active):
            self.stop_recording(rec_id)
        deadline = time.time() + 6.0
        while self.active and time.time() < deadline:
            time.sleep(0.1)
        for rec_id, proc in list(self._procs.items()):
            try:
                if proc.poll() is None:
                    proc.kill()
            except Exception:  # noqa: BLE001
                pass
        for task_id in list(self.collectors):
            self.release_collector(task_id, "manual")
            self.release_collector(task_id, "record")

    def cleanup_task(self, task_id: str) -> None:
        rec = self.active_for_task(task_id)
        if rec is not None:
            self.stop_recording(rec.id)
        self.release_collector(task_id, "manual")
        self.release_collector(task_id, "record")
        self.collectors.pop(task_id, None)

    # ------------------------------------------------------------------ 监控
    def _monitor_loop(self) -> None:
        while not self._monitor_stop.is_set():
            try:
                tasks = [task for task in self.controller.tasks() if task.monitor or task.auto_record]
                if tasks:
                    interval = max(10.0, float(self.cfg.monitor_interval_seconds))
                    now = time.time()
                    for task in tasks:
                        if task.id in self._monitor_busy:
                            continue
                        due = self._next_check.get(task.id, 0.0)
                        if now < due:
                            continue
                        self._next_check[task.id] = now + interval
                        self._monitor_busy.add(task.id)
                        threading.Thread(
                            target=self._monitor_task, args=(task.id,), name=f"monitor-{task.id}", daemon=True
                        ).start()
            except Exception:  # noqa: BLE001
                log.exception("开播监控循环异常")
            if self._monitor_stop.wait(1.5):
                break

    def _monitor_task(self, task_id: str) -> None:
        try:
            task = self.controller.task(task_id)
            if task is None:
                return
            snapshot = task.copy()
            timeout = max(6.0, float(self.cfg.timeout_seconds) + 3.0)
            client = BilibiliClient(snapshot.cookie, timeout=timeout)
            room = client.resolve_room(snapshot.room_id)
            task = self.controller.task(task_id)
            if task is None:
                return
            was_live = task.room_live_status == 1
            task.room_title = room.title or task.room_title
            task.anchor_name = room.anchor or task.anchor_name
            task.room_area = room.area or task.room_area
            task.room_live_status = room.live_status
            task.room_online = room.online
            self.controller.schedule_save()
            self.controller.notify(
                "task_changed",
                task_id=task_id,
                fields=["room_title", "anchor_name", "room_live_status", "room_online"],
            )
            self.controller.notify("monitor_changed", task_id=task_id)
            is_live = room.live_status == 1
            if is_live and not was_live:
                log.info("开播提醒：「%s」开播了%s", task.display_name, f"：{room.title}" if room.title else "")
                self.controller.notify(
                    "toast", level="info", message=f"「{task.display_name}」开播了：{room.title or room.anchor}"
                )
            elif was_live and not is_live:
                log.info("下播提醒：「%s」已下播", task.display_name)
            active_rec = self.active_for_task(task_id)
            if is_live and task.auto_record:
                if active_rec is None and time.time() >= self._cooldown_until.get(task_id, 0.0):
                    try:
                        self.start_recording(task_id, auto=True)
                    except Exception as exc:  # noqa: BLE001
                        self._cooldown_until[task_id] = time.time() + 30.0
                        log.warning("自动录播启动失败：「%s」%s", task.display_name, exc)
            elif not is_live and active_rec is not None and active_rec.auto and not active_rec.stop_requested:
                self.stop_recording(active_rec.id)
                log.info("主播已下播，自动停止录制：「%s」", active_rec.title or task.display_name)
        except BilibiliError as exc:
            log.warning("开播监控失败：%s", exc)
        except Exception:  # noqa: BLE001
            log.exception("开播监控异常")
        finally:
            self._monitor_busy.discard(task_id)

    # ------------------------------------------------------------------ 弹幕采集
    def ensure_collector(self, task_id: str, reason: str, cookie: str, room_id: int) -> DanmakuCollector:
        with self._lock:
            collector = self.collectors.get(task_id)
            if collector is None or collector.room_id != int(room_id):
                if collector is not None:
                    collector.reasons.discard(reason)
                    if not collector.reasons:
                        collector.stop_worker()
                collector = DanmakuCollector(self, task_id, int(room_id), cookie)
                self.collectors[task_id] = collector
            collector.cookie = cookie
            collector.reasons.add(reason)
            if not collector.running:
                collector.start()
            return collector

    def release_collector(self, task_id: str, reason: str) -> None:
        with self._lock:
            collector = self.collectors.get(task_id)
            if collector is None:
                return
            collector.reasons.discard(reason)
            if not collector.reasons:
                collector.stop_worker()

    def manual_collect_start(self, task_id: str) -> dict[str, Any]:
        task = self.controller.task(task_id)
        if task is None:
            raise ValueError("任务不存在")
        if not task.cookie:
            raise ValueError("采集弹幕需要当前任务的 Cookie，请先填写或扫码登录")
        collector = self.ensure_collector(task_id, "manual", task.cookie, task.room_id)
        log.info("开始采集弹幕：「%s」房间 %s", task.display_name, task.room_id)
        return collector.status()

    def manual_collect_stop(self, task_id: str) -> dict[str, Any]:
        self.release_collector(task_id, "manual")
        collector = self.collectors.get(task_id)
        return collector.status() if collector else {"task_id": task_id, "running": False, "reasons": []}

    def collector_status(self, task_id: str) -> dict[str, Any]:
        collector = self.collectors.get(task_id)
        if collector is None:
            task = self.controller.task(task_id)
            return {
                "task_id": task_id,
                "room_id": task.room_id if task else 0,
                "running": False,
                "reasons": [],
                "manual": False,
                "error": "",
                "last_at": None,
                "captured": 0,
                "started_at": None,
                "total_archived": self.db.danmaku_count(task.room_id) if task else 0,
            }
        return collector.status()

    def _notify_collector(self, task_id: str, workshop: bool = False) -> None:
        self.controller.notify("collector_changed", task_id=task_id)
        if workshop:
            self.controller.notify("workshop_changed", task_id=task_id)

    # ------------------------------------------------------------------ 录制
    def active_for_task(self, task_id: str) -> RecordState | None:
        for state in self.active.values():
            if state.task_id == task_id and state.status in ("recording", "stopping"):
                return state
        return None

    def get_active(self, rec_id: str) -> RecordState | None:
        return self.active.get(rec_id)

    def start_recording(self, task_id: str, auto: bool = False) -> RecordState:
        task = self.controller.task(task_id)
        if task is None:
            raise ValueError("任务不存在")
        if self.active_for_task(task_id) is not None:
            raise RuntimeError("当前任务已经在录制中")
        ffmpeg = self.controller.ffmpeg_exe()
        if not ffmpeg:
            raise RuntimeError("找不到内置 ffmpeg，无法录制")
        snapshot = task.copy()
        timeout = max(8.0, float(self.cfg.timeout_seconds) + 4.0)
        client = BilibiliClient(snapshot.cookie, timeout=timeout)
        room = client.resolve_room(snapshot.room_id)
        if room.live_status != 1:
            raise RuntimeError("主播当前未开播，无法录制")
        stream = client.get_live_record_info(room.room_id, qn=snapshot.record_qn)
        if not stream.available or not stream.url:
            raise RuntimeError(stream.message or "获取直播流失败")
        rec_id = uuid.uuid4().hex[:8]
        started_at = time.time()
        root = self.cfg.recordings_path
        session_dir = root / f"{time.strftime('%Y%m%d_%H%M%S', time.localtime(started_at))}_{room.room_id}_{rec_id}"
        session_dir.mkdir(parents=True, exist_ok=True)
        segment_seconds = max(60, int(self.cfg.record_segment_minutes) * 60)
        template = str(session_dir / "%Y%m%d_%H%M%S.mp4")
        cmd = [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-tls_verify",
            "0",
            "-user_agent",
            DEFAULT_USER_AGENT,
            "-headers",
            f"Referer: https://live.bilibili.com/{room.room_id}\r\n",
            "-i",
            stream.url,
            "-c",
            "copy",
            "-f",
            "segment",
            "-segment_time",
            str(segment_seconds),
            "-segment_format",
            "mp4",
            "-reset_timestamps",
            "1",
            "-strftime",
            "1",
            "-movflags",
            "+faststart",
            template,
            "-progress",
            "pipe:1",
            "-nostats",
        ]
        creationflags = 0
        if os.name == "nt":
            creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=creationflags,
        )
        title = room.title or snapshot.room_title or snapshot.display_name
        anchor = room.anchor or snapshot.anchor_name
        quality_label = RECORD_QN_LABELS.get(snapshot.record_qn, "原画")
        state = RecordState(
            id=rec_id,
            task_id=task_id,
            room_id=room.room_id,
            title=title,
            anchor=anchor,
            quality=quality_label,
            qn=snapshot.record_qn,
            status="recording",
            dir=str(session_dir),
            started_at=started_at,
            auto=auto,
        )
        self._locks[rec_id] = threading.Lock()
        with self._lock:
            self.active[rec_id] = state
            self._procs[rec_id] = proc
        self.db.create_recording(
            rec_id, task_id, room.room_id, title, anchor, quality_label, str(session_dir), started_at, auto
        )
        task.room_title = title
        task.anchor_name = anchor
        task.room_live_status = 1
        try:
            self.ensure_collector(task_id, "record", snapshot.cookie, room.room_id)
        except Exception:  # noqa: BLE001
            log.exception("启动录播弹幕采集失败")
        threading.Thread(target=self._read_output, args=(rec_id, proc), name=f"record-{rec_id}", daemon=True).start()
        log.info("开始录制：「%s」%s 房间 %s，%s，分段 %d 分钟", snapshot.display_name, title, room.room_id, quality_label, self.cfg.record_segment_minutes)
        self.controller.notify("recording_changed", rec_id=rec_id)
        self.controller.notify("records_changed")
        return state

    def stop_recording(self, rec_id: str) -> bool:
        state = self.active.get(rec_id)
        proc = self._procs.get(rec_id)
        if state is None or proc is None:
            return False
        if state.stop_requested:
            return True
        state.stop_requested = True
        if state.status != "stopping":
            state.status = "stopping"
            self.controller.notify("recording_changed", rec_id=rec_id)
        threading.Thread(target=self._graceful_stop, args=(rec_id, proc), name=f"stop-rec-{rec_id}", daemon=True).start()
        return True

    def _graceful_stop(self, rec_id: str, proc: subprocess.Popen[bytes]) -> None:
        try:
            if proc.poll() is None and proc.stdin is not None:
                try:
                    proc.stdin.write(b"q\n")
                    proc.stdin.flush()
                except OSError:
                    pass
        except Exception:  # noqa: BLE001
            pass
        for _ in range(15):
            if proc.poll() is not None:
                return
            time.sleep(0.2)
        if proc.poll() is None:
            try:
                if os.name == "nt":
                    proc.send_signal(signal.CTRL_BREAK_EVENT)
            except Exception:  # noqa: BLE001
                pass
            for _ in range(15):
                if proc.poll() is not None:
                    return
                time.sleep(0.2)
        if proc.poll() is None:
            try:
                proc.terminate()
            except Exception:  # noqa: BLE001
                pass

    def _read_output(self, rec_id: str, proc: subprocess.Popen[bytes]) -> None:
        state = self.active.get(rec_id)
        if state is None:
            return
        stderr_lines: list[str] = []

        def read_stderr() -> None:
            try:
                assert proc.stderr is not None
                for raw in proc.stderr:
                    text = raw.decode("utf-8", "replace").strip()
                    if text:
                        stderr_lines.append(text)
                        if len(stderr_lines) > 30:
                            del stderr_lines[:10]
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=read_stderr, name=f"rec-err-{rec_id}", daemon=True).start()
        block: dict[str, str] = {}
        last_ui = 0.0
        last_scan = 0.0
        last_db = 0.0
        try:
            assert proc.stdout is not None
            for raw in proc.stdout:
                line = raw.decode("utf-8", "replace").strip()
                if "=" not in line:
                    continue
                key, value = line.split("=", 1)
                block[key.strip()] = value.strip()
                if key.strip() != "progress":
                    continue
                try:
                    out_time = float(block.get("out_time_us") or block.get("out_time_ms") or 0) / 1_000_000.0
                except ValueError:
                    out_time = 0.0
                try:
                    total_size = int(float(block.get("total_size") or 0))
                except ValueError:
                    total_size = 0
                now = time.time()
                state.duration = max(state.duration, out_time, now - state.started_at if state.status == "recording" else 0.0)
                if total_size > 0:
                    state.total_bytes = max(state.total_bytes, total_size)
                if now - last_scan >= 2.0:
                    last_scan = now
                    files = self._scan_segments(rec_id, state, now_based=True)
                    state.files = files
                    state.total_bytes = max(state.total_bytes, sum(item["bytes"] for item in files))
                if now - last_ui >= 0.8:
                    last_ui = now
                    self.controller.notify("recording_changed", rec_id=rec_id)
                if now - last_db >= 5.0:
                    last_db = now
                    try:
                        self.db.update_recording(
                            rec_id, duration=state.duration, total_bytes=state.total_bytes
                        )
                    except Exception:  # noqa: BLE001
                        pass
                block = {}
        except Exception:  # noqa: BLE001
            log.exception("读取录制输出异常")
        returncode = proc.wait()
        self._finalize_recording(rec_id, state, returncode, stderr_lines)

    def _scan_segments(self, rec_id: str, state: RecordState, now_based: bool = False) -> list[dict[str, Any]]:
        directory = Path(state.dir)
        try:
            paths = sorted(p for p in directory.glob("*.mp4") if p.is_file())
        except OSError:
            return state.files
        now = time.time()
        raw: list[tuple[Path, int, float]] = []
        for path in paths:
            try:
                st = path.stat()
                created = getattr(st, "st_ctime", st.st_mtime)
                raw.append((path, st.st_size, max(0.0, created - state.started_at)))
            except OSError:
                continue
        files: list[dict[str, Any]] = []
        for index, (path, size, offset) in enumerate(raw):
            if index + 1 < len(raw):
                next_offset = raw[index + 1][2]
                duration = max(0.0, next_offset - offset)
            else:
                duration = max(0.0, (state.ended_at or now) - state.started_at - offset)
            files.append(
                RecordSegment(path.name, size, offset, duration).to_public(rec_id)
            )
        return files

    def _finalize_recording(self, rec_id: str, state: RecordState, returncode: int, stderr_lines: list[str]) -> None:
        ended_at = time.time()
        state.ended_at = ended_at
        state.duration = max(state.duration, ended_at - state.started_at)
        state.status = "done" if (state.stop_requested or returncode == 0) else "error"
        if state.status == "error":
            tail = " / ".join(stderr_lines[-3:]) if stderr_lines else f"ffmpeg 退出码 {returncode}"
            state.error = tail[:300]
        files = self._scan_segments(rec_id, state, now_based=False)
        files = [item for item in files if item["bytes"] > 0]
        state.files = files
        state.total_bytes = sum(item["bytes"] for item in files)
        highlights: list[dict[str, Any]] = []
        try:
            rows = self.db.danmaku_rows(state.room_id, since=state.started_at, until=ended_at, limit=20000)
            highlights = build_highlights(rows, limit=8)
        except Exception:  # noqa: BLE001
            log.exception("计算录播高能片段失败")
        state.highlights = highlights
        if not files and state.status == "done":
            state.status = "error"
            state.error = state.error or "没有生成有效视频分段（直播流可能中断）"
        try:
            self.db.update_recording(
                rec_id,
                status=state.status,
                ended_at=ended_at,
                duration=state.duration,
                total_bytes=state.total_bytes,
                error=state.error,
                segments=files,
                highlights=highlights,
            )
        except Exception:  # noqa: BLE001
            log.exception("保存录制记录失败")
        with self._lock:
            self.active.pop(rec_id, None)
            self._procs.pop(rec_id, None)
            self._locks.pop(rec_id, None)
        self.release_collector(state.task_id, "record")
        if state.status == "error":
            log.error("录制结束（异常）：「%s」%s", state.title, state.error)
        else:
            log.info(
                "录制完成：「%s」时长 %s，%d 个分段，共 %.1f MB",
                state.title,
                _format_duration(state.duration),
                len(files),
                state.total_bytes / 1024 / 1024,
            )
        self.controller.notify("records_changed")
        self.controller.notify("recording_changed", rec_id=rec_id)

    # ------------------------------------------------------------------ 查询
    def public_records(self, limit: int = 80) -> list[dict[str, Any]]:
        records: dict[str, dict[str, Any]] = {}
        try:
            for row in self.db.list_recordings(limit=limit):
                item = dict(row)
                item["files"] = item.get("segments") or []
                records[item["id"]] = item
        except Exception:  # noqa: BLE001
            log.exception("读取录制列表失败")
        for rec_id, state in list(self.active.items()):
            item = state.to_public()
            item["segments"] = item["files"]
            if not item["files"]:
                item["files"] = self._scan_segments(rec_id, state, now_based=True)
                item["segments"] = item["files"]
            item["duration"] = max(item["duration"], time.time() - state.started_at if state.status == "recording" else 0.0)
            item["total_bytes"] = max(item["total_bytes"], sum(f["bytes"] for f in item["files"]))
            records[rec_id] = item
        merged = list(records.values())
        merged.sort(key=lambda item: float(item.get("started_at") or 0), reverse=True)
        return merged[:limit]

    def record_detail(self, rec_id: str) -> dict[str, Any] | None:
        state = self.active.get(rec_id)
        if state is not None:
            item = state.to_public()
            item["files"] = self._scan_segments(rec_id, state, now_based=True)
            item["segments"] = item["files"]
            started = state.started_at
            ended = time.time()
            room_id = state.room_id
        else:
            row = self.db.get_recording(rec_id)
            if row is None:
                return None
            item = dict(row)
            item["files"] = item.get("segments") or []
            started = float(row.get("started_at") or 0)
            ended = float(row.get("ended_at") or time.time())
            room_id = int(row.get("room_id") or 0)
        rows = self.db.danmaku_rows(room_id, since=started, until=ended, limit=20000)
        danmaku = [
            {
                "uid": row.get("uid", ""),
                "nickname": row.get("nickname", ""),
                "text": row.get("text", ""),
                "offset": round(float(row.get("captured_at") or 0) - started, 2),
            }
            for row in rows
        ]
        if not item.get("highlights"):
            item["highlights"] = build_highlights(rows, limit=8)
        item["danmaku"] = danmaku
        item["room_id"] = room_id
        return item


def _format_duration(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"
