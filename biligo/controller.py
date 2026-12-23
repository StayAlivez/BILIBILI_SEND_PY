"""BiliGo 应用控制器：任务、Cookie、消息库、发送、直播互动、下载。

界面层只依赖此控制器，不直接读写 config.json 或后台线程：
* 任务字段即时更新 -> 校验 -> 通知界面 -> 防抖写盘；
* Cookie 使用真实状态机，粘贴/切换/启动时异步验证；
* 所有后台结果带任务代次，切换或重启后旧结果自动丢弃。
"""

from __future__ import annotations

import logging
import queue
import shutil
import tempfile
import threading
import time
import uuid
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .auth import (
    STATE_CHECKING,
    STATE_EMPTY,
    STATE_EXPIRED,
    STATE_MALFORMED,
    STATE_NETWORK_ERROR,
    STATE_UNVERIFIED,
    STATE_VALID,
    CookieState,
    cookie_fingerprint,
    local_cookie_state,
    verify_cookie,
)
from .client import (
    BilibiliClient,
    BilibiliError,
    DanmakuConfig,
    DanmakuOption,
    Emoticon,
    EmoticonPackage,
    HistoryDanmaku,
    LoginStatus,
    RoomInfo,
    parse_cookie,
)
from .config import (
    APP_DIR,
    CONFIG_PATH,
    DOWNLOAD_DIR,
    EXPORT_DIR,
    MAX_COLOR,
    MAX_FONT_SIZE,
    MAX_HISTORY_INTERVAL,
    MAX_INTERVAL_SECONDS,
    MAX_NOVEL_CHUNK,
    MIN_FONT_SIZE,
    MIN_HISTORY_INTERVAL,
    MIN_INTERVAL_SECONDS,
    MIN_NOVEL_CHUNK,
    MODES,
    RESOURCE_DIR,
    SOURCES,
    SOURCE_NOVEL,
    SOURCE_POOL,
    SOURCE_REPEAT,
    AppConfig,
    TaskConfig,
    ensure_runtime_dirs,
    load_config,
    new_task_id,
    resolve_path,
    save_config,
    store_path,
)
from .emoticons import EmoticonCache
from .logbus import success
from .messages import MAX_DANMAKU_LENGTH, MessageFileError, MessageItem, MessagePool, load_messages, save_messages
from .novel import NovelBook, NovelError, load_book
from .runner import DanmakuRunner
from .sources import MessageSource, NovelSource, PoolSource, RepeatSource

log = logging.getLogger(__name__)


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


class TaggedQueue:
    """给 Runner 事件打上运行代次，切换/重启后自动丢弃旧事件。"""

    def __init__(self, target: "queue.Queue[dict[str, Any]]", token: int) -> None:
        self._target = target
        self._token = token

    def put(self, item: dict[str, Any], block: bool = True, timeout: float | None = None) -> None:
        data = dict(item)
        data["_token"] = self._token
        self._target.put(data, block, timeout)


@dataclass
class RuntimeInfo:
    runner: DanmakuRunner
    source: MessageSource
    token: int
    status: str = "starting"
    total: int = 0
    ok: int = 0
    failed: int = 0
    progress: str = ""
    next_at: float | None = None
    error: str = ""
    completed: bool = False


@dataclass
class LibraryState:
    path: Path | None = None
    items: list[MessageItem] = field(default_factory=list)
    error: str = ""
    dirty: bool = False


@dataclass
class EmoticonState:
    task_id: str = ""
    packages: list[EmoticonPackage] = field(default_factory=list)
    images: dict[str, Path] = field(default_factory=dict)
    room_id: int = 0
    status: str = "尚未拉取表情，点击「拉取表情」即可加载当前直播间的专属表情。"
    loading: bool = False
    loaded: bool = False


@dataclass
class DownloadState:
    id: str
    url: str
    quality: str
    out_dir: str
    status: str = "queued"
    progress: float = 0.0
    speed: str = ""
    eta: str = ""
    title: str = ""
    filename: str = ""
    error: str = ""
    created_at: float = field(default_factory=time.time)


class DownloadCancelled(Exception):
    pass


@dataclass
class SingleResult:
    task_id: str
    ok: bool
    text: str
    message: str
    target: str = "single"
    emote_unique: str = ""


class AppController:
    """不依赖 Qt 的应用核心，便于单元测试与 CLI 复用。"""

    def __init__(
        self,
        config: AppConfig | None = None,
        config_path: Path | None = None,
        notify: Callable[[str, dict[str, Any]], None] | None = None,
        save_delay: float = 0.35,
    ) -> None:
        ensure_runtime_dirs()
        self.config_path = Path(config_path) if config_path else CONFIG_PATH
        self.cfg: AppConfig = config if config is not None else load_config(self.config_path)
        self._notify = notify or (lambda _event, _payload: None)
        self._lock = threading.RLock()
        self._events: "queue.Queue[dict[str, Any]]" = queue.Queue()
        self._save_delay = max(0.0, float(save_delay))
        self._save_timer: threading.Timer | None = None
        self._closing = False

        self._tokens: dict[str, int] = defaultdict(int)
        self.runtimes: dict[str, RuntimeInfo] = {}
        self.runtime_history_tokens: set[int] = set()

        self.cookie_states: dict[str, CookieState] = {}
        self._cookie_jobs: dict[str, int] = defaultdict(int)

        self._dm_cache: dict[tuple[str, int, str], DanmakuConfig] = {}
        self._detect_jobs: dict[str, int] = defaultdict(int)

        self._libraries: dict[str, LibraryState] = {}
        self._library_timers: dict[str, threading.Timer] = {}

        self._emoticons: dict[str, EmoticonState] = {}
        self._emoticon_jobs: dict[str, int] = defaultdict(int)

        self._single_pending: set[str] = set()
        self.single_results: list[SingleResult] = []

        # 直播间实时弹幕
        self.history_task_id = ""
        self.history_items: list[HistoryDanmaku] = []
        self.history_status = "打开此页会自动开始实时滚动。"
        self.history_live = False
        self._history_token = 0
        self._history_stop: threading.Event | None = None
        self._history_thread: threading.Thread | None = None
        self._history_keys: set[tuple[str, str, str]] = set()

        # 视频下载
        self.downloads: dict[str, DownloadState] = {}
        self._download_cancel: dict[str, threading.Event] = {}

        for task in self.cfg.tasks:
            self.cookie_states[task.id] = local_cookie_state(task.cookie)

    # ------------------------------------------------------------------ 基础通知
    def notify(self, event: str, **payload: Any) -> None:
        try:
            self._notify(event, payload)
        except Exception:  # noqa: BLE001 - 界面回调异常不影响核心逻辑
            log.exception("通知界面失败：%s", event)

    # ------------------------------------------------------------------ 任务读取
    def tasks(self) -> list[TaskConfig]:
        return list(self.cfg.tasks)

    def task(self, task_id: str) -> TaskConfig | None:
        return self.cfg.task_by_id(task_id)

    def active_task(self) -> TaskConfig:
        return self.cfg.active_task

    def active_task_id(self) -> str:
        return self.cfg.active_task_id

    def set_active_task(self, task_id: str) -> bool:
        if self.cfg.task_by_id(task_id) is None:
            return False
        if self.cfg.active_task_id == task_id:
            return True
        self.cfg.active_task_id = task_id
        self.schedule_save()
        self.notify("task_selected", task_id=task_id)
        return True

    # ------------------------------------------------------------------ 任务编辑
    def _validate_field(self, task: TaskConfig, key: str, value: Any) -> tuple[Any, str]:
        """返回 (规范化值, 错误信息)。字段合法时错误信息为空字符串。"""
        if key == "name":
            text = str(value).strip()
            if len(text) > 40:
                return None, "任务名最多 40 个字符"
            return text, ""
        if key == "room_id":
            try:
                room = int(str(value).strip())
            except (TypeError, ValueError):
                return None, "房间号必须是正整数"
            if room <= 0:
                return None, "房间号必须是正整数"
            return room, ""
        if key == "interval_seconds":
            try:
                val = float(value)
            except (TypeError, ValueError):
                return None, "发送间隔必须是数字"
            if not MIN_INTERVAL_SECONDS <= val <= MAX_INTERVAL_SECONDS:
                return None, f"发送间隔需要在 {MIN_INTERVAL_SECONDS:g}–{MAX_INTERVAL_SECONDS:g} 秒之间"
            return val, ""
        if key == "mode":
            return (str(value), "") if value in MODES else (None, "不支持的抽取方式")
        if key == "source":
            return (str(value), "") if value in SOURCES else (None, "不支持的内容来源")
        if key == "messages_file":
            text = str(value).strip()
            if not text:
                return None, "消息文件路径不能为空"
            return store_path(resolve_path(text)), ""
        if key == "novel_path":
            text = str(value).strip()
            return (store_path(resolve_path(text)) if text else ""), ""
        if key == "novel_index":
            try:
                idx = int(value)
            except (TypeError, ValueError):
                return None, "说书人进度必须是整数"
            if idx < 0:
                return None, "说书人进度不能小于 0"
            return idx, ""
        if key == "novel_chunk_size":
            try:
                size = int(value)
            except (TypeError, ValueError):
                return None, "每段字数必须是整数"
            if not MIN_NOVEL_CHUNK <= size <= MAX_NOVEL_CHUNK:
                return None, f"每段字数需要在 {MIN_NOVEL_CHUNK}–{MAX_NOVEL_CHUNK} 之间"
            return size, ""
        if key == "color":
            try:
                color = int(value)
            except (TypeError, ValueError):
                return None, "弹幕颜色必须是 0–16777215 的整数"
            if not 0 <= color <= MAX_COLOR:
                return None, "弹幕颜色必须在 0–16777215 之间"
            return color, ""
        if key == "fontsize":
            try:
                size = int(value)
            except (TypeError, ValueError):
                return None, "字号必须是整数"
            if not MIN_FONT_SIZE <= size <= MAX_FONT_SIZE:
                return None, f"字号需要在 {MIN_FONT_SIZE}–{MAX_FONT_SIZE} 之间"
            return size, ""
        if key == "danmaku_mode":
            try:
                mode = int(value)
            except (TypeError, ValueError):
                return None, "不支持的弹幕位置"
            if mode not in (1, 4, 5):
                return None, "不支持的弹幕位置"
            return mode, ""
        if key == "avoid_repeat":
            return bool(value), ""
        if key in ("room_title", "anchor_name", "room_area"):
            return str(value), ""
        if key == "room_live_status":
            return int(value), ""
        if key == "room_online":
            return max(0, int(value)), ""
        return value, ""

    def update_task(self, task_id: str, patch: dict[str, Any], save: bool = True) -> tuple[bool, dict[str, str]]:
        """即时应用任务字段变更；返回 (是否全部成功, {字段: 错误信息})。"""
        task = self.cfg.task_by_id(task_id)
        if task is None:
            return False, {"_": "任务不存在"}
        errors: dict[str, str] = {}
        applied: list[str] = []
        old_room = task.room_id
        for key, raw in patch.items():
            value, error = self._validate_field(task, key, raw)
            if error:
                errors[key] = error
                continue
            setattr(task, key, value)
            applied.append(key)
            if key == "room_id" and value != old_room:
                task.room_title = ""
                task.anchor_name = ""
                task.room_area = ""
                task.room_live_status = 0
                task.room_online = 0
            if key == "messages_file":
                self._libraries.pop(task_id, None)
        if applied:
            if "room_id" in applied or "cookie" in applied:
                self._dm_cache = {
                    k: v for k, v in self._dm_cache.items() if k[0] != task_id
                }
            self.notify("task_changed", task_id=task_id, fields=applied)
            if save:
                self.schedule_save()
            if "messages_file" in applied:
                self.load_library(task_id, force=True)
                self.notify("library_changed", task_id=task_id)
        for field_name, message in errors.items():
            self.notify("validation_error", task_id=task_id, field=field_name, message=message)
        return not errors, errors

    def set_active_cookie(self, task_id: str, raw: str, verify: bool = True) -> None:
        self.set_cookie(task_id, raw, verify=verify)

    def set_cookie(self, task_id: str, raw: str, verify: bool = True) -> None:
        task = self.cfg.task_by_id(task_id)
        if task is None:
            return
        cookie = (raw or "").strip()
        task.cookie = cookie
        self._cookie_jobs[task_id] += 1  # 取消旧验证结果
        state = local_cookie_state(cookie)
        self.cookie_states[task_id] = state
        self.notify("task_changed", task_id=task_id, fields=["cookie"])
        self.notify("cookie_changed", task_id=task_id)
        if verify and state.state not in (STATE_EMPTY, STATE_MALFORMED):
            self.verify_cookie_async(task_id)
        self.schedule_save()

    def cookie_state(self, task_id: str) -> CookieState:
        return self.cookie_states.get(task_id, CookieState())

    def verify_cookie_async(self, task_id: str, force: bool = True) -> None:
        task = self.cfg.task_by_id(task_id)
        if task is None:
            return
        raw = task.cookie
        base = local_cookie_state(raw)
        if base.state in (STATE_EMPTY, STATE_MALFORMED):
            self.cookie_states[task_id] = base
            self.notify("cookie_changed", task_id=task_id)
            return
        current = self.cookie_states.get(task_id)
        if (
            not force
            and current is not None
            and current.fingerprint == base.fingerprint
            and current.state in (STATE_VALID, STATE_EXPIRED)
            and current.checked_at
            and time.time() - current.checked_at < 300
        ):
            return
        if current is not None and current.state == STATE_CHECKING and current.fingerprint == base.fingerprint:
            return
        self._cookie_jobs[task_id] += 1
        generation = self._cookie_jobs[task_id]
        self.cookie_states[task_id] = CookieState(
            state=STATE_CHECKING,
            message="正在验证登录状态…",
            uid=base.uid,
            fingerprint=base.fingerprint,
        )
        self.notify("cookie_changed", task_id=task_id)
        timeout = max(self.cfg.timeout_seconds, 4.0)

        def worker() -> None:
            result = verify_cookie(raw, timeout=timeout)
            self._events.put(
                {
                    "kind": "_cookie_verified",
                    "task_id": task_id,
                    "generation": generation,
                    "state": result,
                }
            )

        threading.Thread(target=worker, name=f"cookie-{task_id}", daemon=True).start()

    def verify_all_cookies(self) -> None:
        for task in self.cfg.tasks:
            state = self.cookie_states.get(task.id) or local_cookie_state(task.cookie)
            if state.state in (STATE_UNVERIFIED, STATE_CHECKING):
                self.verify_cookie_async(task.id, force=True)

    def set_save_cookie(self, enabled: bool) -> None:
        self.cfg.save_cookie = bool(enabled)
        if not enabled:
            for task in self.cfg.tasks:
                task.cookie = ""
                self._cookie_jobs[task.id] += 1
                self.cookie_states[task.id] = local_cookie_state("")
            self.notify("tasks_changed")
            for task in self.cfg.tasks:
                self.notify("cookie_changed", task_id=task.id)
        self.schedule_save()
        self.save_now()

    # ------------------------------------------------------------------ 任务增删
    def add_task(self, duplicate_id: str | None = None) -> TaskConfig:
        source = self.cfg.task_by_id(duplicate_id) if duplicate_id else None
        if source is not None:
            task = source.copy()
            task.id = new_task_id()
            task.name = f"{source.display_name} 副本"
            task.room_title = ""
            task.anchor_name = ""
            task.room_area = ""
            task.room_live_status = 0
            task.room_online = 0
        else:
            current = self.active_task()
            task = TaskConfig(
                id=new_task_id(),
                name=f"直播间 {current.room_id}",
                room_id=current.room_id,
                cookie=current.cookie,
                interval_seconds=current.interval_seconds,
                color=current.color,
                fontsize=current.fontsize,
                danmaku_mode=1,
                source=SOURCE_POOL,
                messages_file=current.messages_file,
            )
        self.cfg.tasks.append(task)
        self.cfg.active_task_id = task.id
        if source is not None and source.cookie == task.cookie and source.id in self.cookie_states:
            source_state = self.cookie_states[source.id]
            self.cookie_states[task.id] = CookieState(
                state=source_state.state,
                message=source_state.message,
                uid=source_state.uid,
                uname=source_state.uname,
                checked_at=source_state.checked_at,
                warnings=list(source_state.warnings),
                fingerprint=source_state.fingerprint,
            )
        else:
            self.cookie_states[task.id] = local_cookie_state(task.cookie)
        self.notify("tasks_changed")
        self.notify("task_selected", task_id=task.id)
        self.schedule_save()
        self.save_now()
        log.info("新建任务：%s", task.display_name)
        return task

    def copy_task(self, task_id: str) -> TaskConfig | None:
        if self.cfg.task_by_id(task_id) is None:
            return None
        return self.add_task(duplicate_id=task_id)

    def delete_task(self, task_id: str) -> bool:
        task = self.cfg.task_by_id(task_id)
        if task is None:
            return False
        if len(self.cfg.tasks) <= 1:
            self.notify("toast", level="warning", message="至少要保留一个任务")
            return False
        self.stop_task(task_id)
        if self.history_task_id == task_id:
            self.stop_history(quiet=True)
        self._libraries.pop(task_id, None)
        timer = self._library_timers.pop(task_id, None)
        if timer is not None:
            timer.cancel()
        self._emoticons.pop(task_id, None)
        self.cookie_states.pop(task_id, None)
        self.runtimes.pop(task_id, None)
        self.cfg.remove_task(task_id)
        if self.history_task_id == task_id:
            self.history_task_id = ""
            self.history_items = []
            self._history_keys = set()
            self.history_status = "打开此页会自动开始实时滚动。"
        self.notify("tasks_changed")
        self.notify("task_selected", task_id=self.cfg.active_task_id)
        self.save_now()
        log.info("已删除任务：%s", task.display_name)
        return True

    # ------------------------------------------------------------------ 持久化
    def schedule_save(self) -> None:
        if self._closing:
            return
        with self._lock:
            if self._save_timer is not None:
                self._save_timer.cancel()
            if self._save_delay <= 0:
                timer = None
            else:
                timer = threading.Timer(self._save_delay, self._save_from_timer)
                timer.daemon = True
                self._save_timer = timer
                timer.start()
        if timer is None:
            self.save_now()

    def _save_from_timer(self) -> None:
        self.save_now()

    def save_now(self) -> bool:
        with self._lock:
            if self._save_timer is not None:
                self._save_timer.cancel()
                self._save_timer = None
            snapshot = self.cfg.copy()
            path = self.config_path
        try:
            save_config(snapshot, path)
            return True
        except OSError as exc:
            log.warning("保存配置失败：%s", exc)
            self.notify("toast", level="error", message=f"保存配置失败：{exc}")
            return False

    # ------------------------------------------------------------------ 消息库
    def _library_path(self, task_id: str) -> Path:
        task = self.cfg.task_by_id(task_id)
        if task is None:
            return resolve_path("messages/weighted.json")
        return task.messages_path

    def load_library(self, task_id: str, force: bool = False) -> LibraryState:
        task = self.cfg.task_by_id(task_id)
        if task is None:
            return LibraryState(error="任务不存在")
        path = task.messages_path
        cached = self._libraries.get(task_id)
        if cached is not None and cached.path == path and not force:
            return cached
        state = LibraryState(path=path)
        try:
            state.items = load_messages(path)
        except MessageFileError as exc:
            state.items = []
            state.error = str(exc)
            log.warning("消息文件加载失败：%s", exc)
        self._libraries[task_id] = state
        return state

    def library_state(self, task_id: str) -> LibraryState:
        if task_id not in self._libraries:
            self.load_library(task_id)
        return self._libraries[task_id]

    def set_library_items(self, task_id: str, items: list[MessageItem]) -> None:
        state = self.library_state(task_id)
        state.items = list(items)
        state.error = ""
        state.dirty = True
        state.path = self._library_path(task_id)
        self.notify("library_changed", task_id=task_id)
        self._schedule_library_save(task_id)

    def reload_library(self, task_id: str) -> LibraryState:
        state = self.load_library(task_id, force=True)
        self.notify("library_changed", task_id=task_id)
        return state

    def _schedule_library_save(self, task_id: str) -> None:
        old = self._library_timers.pop(task_id, None)
        if old is not None:
            old.cancel()
        if self._closing:
            return

        def fire() -> None:
            self._events.put({"kind": "_library_save_due", "task_id": task_id})

        timer = threading.Timer(0.45, fire)
        timer.daemon = True
        self._library_timers[task_id] = timer
        timer.start()

    def save_library_now(self, task_id: str) -> bool:
        task = self.cfg.task_by_id(task_id)
        state = self._libraries.get(task_id)
        if task is None or state is None:
            return False
        path = task.messages_path
        try:
            save_messages(path, state.items)
        except OSError as exc:
            log.warning("保存消息库失败：%s", exc)
            self.notify("toast", level="error", message=f"保存消息库失败：{exc}")
            return False
        state.path = path
        state.dirty = False
        state.error = ""
        self.notify("library_saved", task_id=task_id, path=str(path))
        return True

    def flush_libraries(self) -> None:
        for task_id, state in list(self._libraries.items()):
            if state.dirty:
                self.save_library_now(task_id)

    # ------------------------------------------------------------------ 来源构建
    def _build_source(
        self,
        task: TaskConfig,
        restart_novel: bool = False,
        reload_messages: bool = True,
    ) -> tuple[MessageSource | None, str]:
        if task.source == SOURCE_REPEAT:
            return RepeatSource(task.interval_seconds), ""
        if task.source == SOURCE_NOVEL:
            if not task.novel_path:
                return None, "说书人模式需要先选择小说文件"
            try:
                book = load_book(resolve_path(task.novel_path), task.novel_chunk_size)
            except NovelError as exc:
                return None, str(exc)
            if len(book) == 0:
                return None, "小说里没有可发送的文字"
            index = min(max(0, task.novel_index), len(book))
            if index >= len(book):
                if not restart_novel:
                    return None, f"《{book.title}》已经播完（{len(book)} 段），请重置进度或从头开始"
                index = 0
            return NovelSource(book, index), ""
        try:
            if reload_messages:
                items = load_messages(task.messages_path)
                self._libraries[task.id] = LibraryState(path=task.messages_path, items=items)
                self.notify("library_changed", task_id=task.id)
            else:
                state = self.library_state(task.id)
                if state.error:
                    return None, state.error
                items = state.items
            pool = MessagePool(items, mode=task.mode, avoid_repeat=task.avoid_repeat)
        except (MessageFileError, ValueError) as exc:
            return None, str(exc)
        return PoolSource(pool), ""

    def novel_needs_restart(self, task_id: str) -> bool:
        task = self.cfg.task_by_id(task_id)
        if task is None or task.source != SOURCE_NOVEL or not task.novel_path:
            return False
        try:
            book = load_book(resolve_path(task.novel_path), task.novel_chunk_size)
        except NovelError:
            return False
        return task.novel_index >= len(book)

    # ------------------------------------------------------------------ 发送控制
    def runtime(self, task_id: str) -> RuntimeInfo | None:
        return self.runtimes.get(task_id)

    def is_running(self, task_id: str) -> bool:
        runtime = self.runtimes.get(task_id)
        return bool(runtime and runtime.runner.running)

    def any_running(self) -> bool:
        return any(self.is_running(task_id) for task_id in list(self.runtimes))

    def start_task(self, task_id: str, restart_novel: bool = False) -> tuple[bool, str]:
        task = self.cfg.task_by_id(task_id)
        if task is None:
            return False, "任务不存在"
        if self.is_running(task_id):
            return True, ""
        task_copy = task.copy()
        if task_copy.room_id <= 0:
            return False, "房间号无效"
        cookie_state = self.cookie_state(task_id)
        if not task_copy.cookie:
            return False, "请先填写 Cookie，或使用扫码登录"
        if cookie_state.state == STATE_MALFORMED:
            return False, f"Cookie 格式不完整：{cookie_state.message}"
        if cookie_state.state == STATE_EXPIRED:
            return False, "Cookie 已失效，请重新登录或更新 Cookie"
        source, error = self._build_source(task_copy, restart_novel=restart_novel)
        if source is None:
            return False, error
        if isinstance(source, NovelSource) and restart_novel and task_copy.novel_index != source.index:
            task.novel_index = source.index
            self.schedule_save()
        token = self._next_token(f"runner:{task_id}")
        tagged = TaggedQueue(self._events, token)
        client = BilibiliClient(task_copy.cookie, timeout=self.cfg.timeout_seconds)
        runner = DanmakuRunner(task_copy, source, tagged, client)  # type: ignore[arg-type]
        runtime = RuntimeInfo(runner=runner, source=source, token=token)
        self.runtimes[task_id] = runtime
        self.runtime_history_tokens.add(token)
        runner.start()
        self.notify("runtime_changed", task_id=task_id)
        self.notify("task_changed", task_id=task_id, fields=["status"])
        log.info("任务「%s」已启动", task_copy.display_name)
        return True, ""

    def stop_task(self, task_id: str) -> None:
        runtime = self.runtimes.get(task_id)
        if runtime and runtime.runner.running:
            runtime.runner.stop()
            log.info("任务「%s」正在停止…", runtime.runner.task.display_name)
            self.notify("runtime_changed", task_id=task_id)

    def start_all(self) -> tuple[int, int]:
        started = 0
        errors: list[str] = []
        for task in list(self.cfg.tasks):
            if self.is_running(task.id):
                continue
            ok, message = self.start_task(task.id)
            if ok:
                started += 1
            elif message:
                errors.append(f"{task.display_name}：{message}")
        if errors:
            self.notify("toast", level="warning", message="；".join(errors[:3]))
        self.notify("tasks_changed")
        return started, len(self.cfg.tasks)

    def stop_all(self) -> None:
        for task in list(self.cfg.tasks):
            self.stop_task(task.id)

    def _next_token(self, key: str) -> int:
        self._tokens[key] += 1
        return self._tokens[key]

    # ------------------------------------------------------------------ 检测直播间
    def detect_room(self, task_id: str) -> bool:
        task = self.cfg.task_by_id(task_id)
        if task is None:
            return False
        if not task.cookie:
            self.notify("toast", level="warning", message="检测直播间需要先填写 Cookie")
            return False
        task_copy = task.copy()
        generation = self._next_token(f"detect:{task_id}")
        self._detect_jobs[task_id] = generation
        self.notify("detect_state", task_id=task_id, state="checking")
        timeout = max(self.cfg.timeout_seconds + 3.0, 6.0)

        def worker() -> None:
            client = BilibiliClient(task_copy.cookie, timeout=timeout)
            try:
                room = client.resolve_room(task_copy.room_id)
                login = client.check_login()
                if login.known and login.logged_in:
                    dm = client.get_danmaku_config(room.room_id)
                else:
                    dm = DanmakuConfig(
                        fetched=False,
                        message=login.message or "Cookie 未登录或已失效",
                    )
                self._events.put(
                    {
                        "kind": "_detect_result",
                        "task_id": task_id,
                        "generation": generation,
                        "room": room,
                        "login": login,
                        "dm": dm,
                        "cookie": task_copy.cookie,
                    }
                )
            except BilibiliError as exc:
                self._events.put(
                    {"kind": "_detect_error", "task_id": task_id, "generation": generation, "message": str(exc)}
                )
            except Exception as exc:  # noqa: BLE001
                log.exception("检测直播间异常")
                self._events.put(
                    {"kind": "_detect_error", "task_id": task_id, "generation": generation, "message": str(exc)}
                )

        threading.Thread(target=worker, name=f"detect-{task_id}", daemon=True).start()
        return True

    def permissions_for(self, task_id: str) -> DanmakuConfig | None:
        task = self.cfg.task_by_id(task_id)
        if task is None:
            return None
        return self._dm_cache.get(self._dm_key(task))

    def _dm_key(self, task: TaskConfig) -> tuple[str, int, str]:
        return (task.id, task.room_id, task.cookie)

    # ------------------------------------------------------------------ 单条发送
    def single_pending(self, task_id: str) -> bool:
        return task_id in self._single_pending

    def send_single(
        self,
        task_id: str,
        text: str,
        emo: Emoticon | None = None,
        target: str = "single",
        display: str = "",
    ) -> bool:
        task = self.cfg.task_by_id(task_id)
        if task is None:
            return False
        if not task.cookie:
            self.notify("toast", level="warning", message="当前任务还没有 Cookie")
            return False
        if task.cookie and local_cookie_state(task.cookie).state == STATE_MALFORMED:
            self.notify("toast", level="warning", message="Cookie 格式不完整，缺少 SESSDATA 或 bili_jct")
            return False
        if emo and not emo.combinable and text:
            self.notify("toast", level="warning", message=f"表情「{emo.name}」只能单独发送，不能拼接文字")
            return False
        if len(text) > MAX_DANMAKU_LENGTH:
            self.notify("toast", level="warning", message=f"弹幕超过 {MAX_DANMAKU_LENGTH} 字上限")
            return False
        if not text and not emo:
            self.notify("toast", level="warning", message="请输入弹幕内容或选择表情")
            return False
        task_copy = task.copy()
        if target in ("single", "library") and task_id in self._single_pending:
            return False
        self._single_pending.add(task_id)
        self.notify("single_pending", task_id=task_id, pending=True)
        generation = self._next_token(f"single:{task_id}")
        display_text = display or (text if text else f"表情 {emo.name if emo else ''}")

        def worker() -> None:
            client = BilibiliClient(task_copy.cookie, timeout=max(self.cfg.timeout_seconds, 6.0))
            emote_unique = emo.unique if emo else ""
            result = SingleResult(
                task_id=task_id,
                ok=False,
                text=display_text,
                message="",
                target=target,
                emote_unique=emote_unique,
            )
            try:
                room = client.resolve_room(task_copy.room_id)
                status = client.check_login()
                if status.known and not status.logged_in:
                    result.message = status.message or "Cookie 已失效或未登录"
                    self._events.put({"kind": "_single_result", "generation": generation, "result": result})
                    return
                dm = client.get_danmaku_config(room.room_id)
                color, mode = _pick_color_mode(task_copy, dm)
                sent = client.send_danmaku(
                    text,
                    room.room_id,
                    color=color,
                    fontsize=task_copy.fontsize,
                    mode=mode,
                    emoticon_unique=emote_unique,
                    emoticon_text=emo.name if emo else "",
                    emoticon_combinable=bool(emo and emo.combinable),
                )
                result.ok = sent.ok
                result.message = sent.detail
            except BilibiliError as exc:
                result.message = str(exc)
            except Exception as exc:  # noqa: BLE001
                log.exception("单条发送异常")
                result.message = str(exc)
            self._events.put({"kind": "_single_result", "generation": generation, "result": result})

        threading.Thread(target=worker, name=f"single-{task_id}", daemon=True).start()
        return True

    # ------------------------------------------------------------------ 直播间实时弹幕
    def _ensure_history_state(self, task_id: str) -> None:
        if self.history_task_id != task_id:
            self.history_task_id = task_id
            self.history_items = []
            self._history_keys = set()

    def start_history(self, task_id: str | None = None, interval: float | None = None) -> bool:
        task = self.cfg.task_by_id(task_id or self.cfg.active_task_id)
        if task is None:
            return False
        if not task.cookie:
            self.history_status = "实时弹幕需要当前任务的 Cookie，请先填写或扫码登录"
            self.notify("history_changed")
            return False
        self._stop_history_worker(quiet=True)
        if self.history_task_id != task.id:
            self._ensure_history_state(task.id)
        if interval is not None:
            self.cfg.history_interval_seconds = float(
                _clamp(interval, MIN_HISTORY_INTERVAL, MAX_HISTORY_INTERVAL)
            )
        interval = self.cfg.history_interval_seconds
        token = self._next_token("history")
        self._history_token = token
        stop = threading.Event()
        self._history_stop = stop
        self.history_live = True
        self.history_status = f"正在连接直播间弹幕…（每 {interval:g} 秒）"
        self.notify("history_changed")
        task_copy = task.copy()

        def worker() -> None:
            client = BilibiliClient(task_copy.cookie, timeout=10.0)
            try:
                room = client.resolve_room(task_copy.room_id)
                while not stop.is_set():
                    try:
                        items = client.get_room_history(room.room_id, 60)
                    except BilibiliError as exc:
                        self._events.put(
                            {
                                "kind": "_history_error",
                                "token": token,
                                "task_id": task_copy.id,
                                "message": str(exc),
                            }
                        )
                        return
                    self._events.put(
                        {
                            "kind": "_history_items",
                            "token": token,
                            "task_id": task_copy.id,
                            "items": items,
                            "interval": interval,
                        }
                    )
                    if stop.wait(interval):
                        return
            except BilibiliError as exc:
                self._events.put(
                    {"kind": "_history_error", "token": token, "task_id": task_copy.id, "message": str(exc)}
                )
            except Exception as exc:  # noqa: BLE001
                log.exception("实时弹幕异常")
                self._events.put(
                    {"kind": "_history_error", "token": token, "task_id": task_copy.id, "message": str(exc)}
                )

        thread = threading.Thread(target=worker, name="history-live", daemon=True)
        self._history_thread = thread
        thread.start()
        return True

    def switch_history_task(self, task_id: str) -> None:
        """切换任务时停止旧实时并清空旧任务的弹幕缓存。"""
        if self.history_task_id == task_id and not self.history_live:
            return
        self._stop_history_worker(quiet=True)
        self.history_task_id = task_id
        self.history_items = []
        self._history_keys = set()
        self.history_status = "打开此页会自动开始实时滚动。"
        self.notify("history_changed")

    def _stop_history_worker(self, quiet: bool = False) -> None:
        was_live = self.history_live
        self.history_live = False
        if self._history_stop is not None:
            self._history_stop.set()
            self._history_stop = None
        self._history_thread = None
        if not quiet and was_live:
            self.history_status = "实时已停止"

    def stop_history(self, quiet: bool = False) -> None:
        was_live = self.history_live
        self._stop_history_worker(quiet=quiet)
        if was_live:
            self.notify("history_changed")

    def set_history_interval(self, value: float) -> float:
        try:
            interval = float(value)
        except (TypeError, ValueError):
            interval = self.cfg.history_interval_seconds
        interval = float(_clamp(interval, MIN_HISTORY_INTERVAL, MAX_HISTORY_INTERVAL))
        changed = abs(interval - self.cfg.history_interval_seconds) > 1e-6
        self.cfg.history_interval_seconds = interval
        if changed:
            self.schedule_save()
            if self.history_live:
                active = self.history_task_id or self.cfg.active_task_id
                self.start_history(active, interval=interval)
        return interval

    def clear_history(self) -> None:
        self.stop_history(quiet=True)
        self._ensure_history_state(self.history_task_id or self.cfg.active_task_id)
        self.history_items = []
        self._history_keys = set()
        self.history_status = "已清空，点「开始实时」重新连接"
        self.notify("history_changed")

    def repeat_history(self, item: HistoryDanmaku) -> bool:
        if item.dm_type == 1:
            self.notify("toast", level="info", message="历史接口不带表情标识，暂不支持复读表情弹幕")
            return False
        if not item.text.strip():
            return False
        task_id = self.history_task_id or self.cfg.active_task_id
        return self.send_single(
            task_id,
            item.text,
            target="history",
            display=f"复读 {item.nickname or item.uid}：{item.text}",
        )

    # ------------------------------------------------------------------ 表情
    def emoticon_state(self, task_id: str) -> EmoticonState:
        state = self._emoticons.get(task_id)
        if state is None:
            state = EmoticonState(task_id=task_id)
            self._emoticons[task_id] = state
        return state

    def fetch_emoticons(self, task_id: str, force: bool = False) -> bool:
        task = self.cfg.task_by_id(task_id)
        if task is None:
            return False
        if not task.cookie:
            self.notify("toast", level="warning", message="拉取直播间表情需要当前任务的 Cookie")
            return False
        task_copy = task.copy()
        state = self.emoticon_state(task_id)
        if state.loading:
            return False
        generation = self._next_token(f"emoticon:{task_id}")
        self._emoticon_jobs[task_id] = generation
        state.loading = True
        state.status = "正在拉取表情列表…"
        self.notify("emoticon_progress", task_id=task_id, message=state.status)
        timeout = max(self.cfg.timeout_seconds + 3.0, 6.0)

        def worker() -> None:
            client = BilibiliClient(task_copy.cookie, timeout=timeout)
            try:
                room = client.resolve_room(task_copy.room_id)
                status = client.check_login()
                if status.known and not status.logged_in:
                    self._events.put(
                        {
                            "kind": "_emoticon_error",
                            "task_id": task_id,
                            "generation": generation,
                            "message": status.message or "Cookie 已失效或未登录",
                        }
                    )
                    return
                cache = EmoticonCache(room.room_id, client.uid)
                packages = cache.fetch(client, force=force)
                total = sum(len(pkg.emoticons) for pkg in packages)
                self._events.put(
                    {
                        "kind": "_emoticon_progress",
                        "task_id": task_id,
                        "generation": generation,
                        "message": f"共 {total} 个表情，正在缓存图片…",
                    }
                )
                images: dict[str, Path] = {}
                all_emos = [emo for pkg in packages for emo in pkg.emoticons]

                def download(emo: Emoticon) -> tuple[str, Path | None]:
                    return emo.unique, cache.ensure_image(client, emo)

                with ThreadPoolExecutor(max_workers=4) as pool:
                    for index, (unique, path) in enumerate(pool.map(download, all_emos), 1):
                        if path:
                            images[unique] = path
                        if index % 12 == 0:
                            self._events.put(
                                {
                                    "kind": "_emoticon_progress",
                                    "task_id": task_id,
                                    "generation": generation,
                                    "message": f"正在缓存表情 {index}/{total}…",
                                }
                            )
                self._events.put(
                    {
                        "kind": "_emoticons_result",
                        "task_id": task_id,
                        "generation": generation,
                        "room_id": room.room_id,
                        "packages": packages,
                        "images": images,
                    }
                )
            except BilibiliError as exc:
                self._events.put(
                    {
                        "kind": "_emoticon_error",
                        "task_id": task_id,
                        "generation": generation,
                        "message": str(exc),
                    }
                )
            except Exception as exc:  # noqa: BLE001
                log.exception("拉取表情异常")
                self._events.put(
                    {
                        "kind": "_emoticon_error",
                        "task_id": task_id,
                        "generation": generation,
                        "message": str(exc),
                    }
                )

        threading.Thread(target=worker, name=f"emoticon-{task_id}", daemon=True).start()
        return True

    def add_emoticon_to_library(self, task_id: str, emo: Emoticon) -> tuple[bool, str]:
        if not emo.perm:
            return False, f"「{emo.name}」不可用：{emo.unlock_text or '未解锁'}"
        state = self.library_state(task_id)
        for item in state.items:
            if item.emoticon_unique == emo.unique:
                return False, f"「{emo.name}」已经在当前消息库里了"
        items = list(state.items) + [
            MessageItem(
                text="",
                weight=1,
                emoticon_unique=emo.unique,
                emoticon_url=emo.url,
                emoticon_name=emo.name,
                emoticon_combinable=emo.combinable,
            )
        ]
        self.set_library_items(task_id, items)
        success(log, "已将表情「%s」加入消息库", emo.name)
        return True, f"已加入消息库：{emo.name}"

    def save_emoticon_package(self, task_id: str, pkg: EmoticonPackage) -> tuple[bool, str, Path | None]:
        state = self.emoticon_state(task_id)
        room = state.room_id or (self.cfg.task_by_id(task_id).room_id if self.cfg.task_by_id(task_id) else 0)
        safe = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in (pkg.name or "package")).strip("._")
        folder = EXPORT_DIR / "emoticons" / f"{room}_{safe or 'emoticon'}"
        folder.mkdir(parents=True, exist_ok=True)
        saved = 0
        meta: list[dict[str, Any]] = []
        for emo in pkg.emoticons:
            path = state.images.get(emo.unique)
            if not path or not path.exists():
                continue
            base = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in (emo.name or emo.unique))
            target = folder / (base[:40] + path.suffix)
            counter = 2
            while target.exists():
                target = folder / f"{base[:40]}_{counter}{path.suffix}"
                counter += 1
            try:
                shutil.copy2(path, target)
            except OSError as exc:
                log.warning("保存表情图片失败 %s：%s", emo.name, exc)
                continue
            meta.append(
                {
                    "name": emo.name,
                    "unique": emo.unique,
                    "perm": emo.perm,
                    "unlock": emo.unlock_text,
                    "file": target.name,
                }
            )
            saved += 1
        if not saved:
            return False, "没有可保存的表情图片，请先拉取表情", None
        import json

        (folder / "emoticons.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        return True, f"已保存 {saved} 个表情到 {folder}", folder

    # ------------------------------------------------------------------ 扫码登录
    def qr_generate(self) -> tuple[str, str]:
        client = BilibiliClient("", timeout=max(self.cfg.timeout_seconds + 3.0, 6.0))
        return client.qr_login_generate()

    def qr_poll(self, qrcode_key: str):
        client = BilibiliClient("", timeout=max(self.cfg.timeout_seconds + 3.0, 6.0))
        return client.qr_login_poll(qrcode_key)

    # ------------------------------------------------------------------ 视频下载
    @staticmethod
    def ffmpeg_dir() -> str | None:
        candidates = [
            RESOURCE_DIR / "ffmpeg.exe",
            RESOURCE_DIR / "bin" / "ffmpeg.exe",
            APP_DIR / "runtime" / "ffmpeg.exe",
            APP_DIR / "tools" / "bin" / "ffmpeg.exe",
        ]
        for path in candidates:
            if path.exists():
                return str(path.parent)
        found = shutil.which("ffmpeg")
        return str(Path(found).parent) if found else None

    _QUALITY_FORMATS = {
        "best": "bv*+ba/b",
        "1080p": "bv*[height<=1080]+ba/b[height<=1080]/b",
        "720p": "bv*[height<=720]+ba/b[height<=720]/b",
        "480p": "bv*[height<=480]+ba/b[height<=480]/b",
        "audio": "ba/b",
    }

    def start_video_download(self, url: str, quality: str = "best", out_dir: str | Path | None = None) -> str:
        url = (url or "").strip()
        if not url:
            raise ValueError("请先输入视频链接")
        if not (url.startswith("http://") or url.startswith("https://")):
            raise ValueError("视频链接需要以 http:// 或 https:// 开头")
        if quality not in self._QUALITY_FORMATS:
            quality = "best"
        target = Path(out_dir).expanduser() if out_dir else DOWNLOAD_DIR
        if not target.is_absolute():
            target = APP_DIR / target
        target = target.resolve()
        target.mkdir(parents=True, exist_ok=True)
        download_id = uuid.uuid4().hex[:10]
        state = DownloadState(id=download_id, url=url, quality=quality, out_dir=str(target), title="等待开始…")
        self.downloads[download_id] = state
        cancel = threading.Event()
        self._download_cancel[download_id] = cancel
        self.notify("download_changed", download_id=download_id)
        cookie = self.active_task().cookie
        threading.Thread(
            target=self._download_worker,
            args=(download_id, url, quality, target, cookie, cancel),
            name=f"download-{download_id}",
            daemon=True,
        ).start()
        return download_id

    def cancel_video_download(self, download_id: str) -> None:
        event = self._download_cancel.get(download_id)
        if event:
            event.set()

    def remove_video_download(self, download_id: str) -> None:
        state = self.downloads.get(download_id)
        if state and state.status in ("queued", "running"):
            return
        self.downloads.pop(download_id, None)
        self._download_cancel.pop(download_id, None)
        self.notify("downloads_changed")

    @staticmethod
    def _human_size(value: float) -> str:
        for unit in ("B", "KB", "MB", "GB"):
            if value < 1024 or unit == "GB":
                return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
            value /= 1024
        return f"{value:.1f} GB"

    @staticmethod
    def _human_eta(seconds: float | None) -> str:
        if seconds is None or seconds < 0:
            return ""
        seconds = int(seconds)
        if seconds >= 3600:
            return f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"
        return f"{seconds // 60:02d}:{seconds % 60:02d}"

    def _download_worker(
        self, download_id: str, url: str, quality: str, out_dir: Path, cookie: str, cancel: threading.Event
    ) -> None:
        cookie_path: str | None = None
        try:
            import yt_dlp

            if cancel.is_set():
                raise DownloadCancelled()
            opts: dict[str, Any] = {
                "outtmpl": {"default": str(out_dir / "%(title).80s [%(id)s].%(ext)s")},
                "format": self._QUALITY_FORMATS.get(quality, "bv*+ba/b"),
                "merge_output_format": "mp4",
                "noplaylist": True,
                "quiet": True,
                "no_warnings": True,
                "noprogress": True,
                "windowsfilenames": True,
                "retries": 3,
                "fragment_retries": 3,
                "http_headers": {
                    "Referer": "https://www.bilibili.com/",
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
                    ),
                },
            }
            ffmpeg = self.ffmpeg_dir()
            if ffmpeg:
                opts["ffmpeg_location"] = ffmpeg
            if quality == "audio":
                opts["postprocessors"] = [
                    {
                        "key": "FFmpegExtractAudio",
                        "preferredcodec": "mp3",
                        "preferredquality": "192",
                    }
                ]
            if cookie:
                parsed = parse_cookie(cookie)
                if parsed:
                    tmp = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8")
                    cookie_path = tmp.name
                    tmp.write("# Netscape HTTP Cookie File\n")
                    for name, value in parsed.items():
                        tmp.write(f".bilibili.com\tTRUE\t/\tTRUE\t0\t{name}\t{value}\n")
                    tmp.close()
                    opts["cookiefile"] = cookie_path

            last_emit = [0.0]

            def emit(status: str, **extra: Any) -> None:
                payload = {"kind": "_download_update", "download_id": download_id, "status": status, **extra}
                self._events.put(payload)

            def hook(data: dict[str, Any]) -> None:
                if cancel.is_set():
                    raise DownloadCancelled()
                if data.get("status") == "downloading":
                    now = time.monotonic()
                    if now - last_emit[0] < 0.25:
                        return
                    last_emit[0] = now
                    total = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
                    downloaded = data.get("downloaded_bytes") or 0
                    progress = (downloaded / total) if total else 0.0
                    speed = data.get("speed") or 0
                    eta = self._human_eta(data.get("eta"))
                    emit(
                        "running",
                        progress=max(0.0, min(1.0, progress)),
                        speed=f"{self._human_size(speed)}/s" if speed else "",
                        eta=eta,
                    )
                elif data.get("status") == "finished":
                    emit("running", progress=1.0, speed="", eta="正在合并/转码…")

            opts["progress_hooks"] = [hook]
            emit("running", progress=0.0, speed="", eta="正在解析视频信息…")
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)
                if cancel.is_set():
                    raise DownloadCancelled()
                filename = ""
                try:
                    requested = info.get("requested_downloads") or []
                    if requested and requested[0].get("filepath"):
                        filename = str(requested[0]["filepath"])
                    else:
                        filename = str(Path(ydl.prepare_filename(info)))
                except Exception:  # noqa: BLE001
                    filename = ""
                candidate = Path(filename) if filename else None
                if candidate and not candidate.exists():
                    for ext in (".mp4", ".mkv", ".webm", ".mp3", ".m4a", ".aac", ".flac"):
                        alt = candidate.with_suffix(ext)
                        if alt.exists():
                            candidate = alt
                            break
                final_name = str(candidate) if candidate and candidate.exists() else filename
                emit(
                    "done",
                    progress=1.0,
                    title=str(info.get("title") or ""),
                    filename=final_name,
                    speed="",
                    eta="",
                )
                log.info("视频下载完成：%s", final_name or info.get("title") or url)
        except DownloadCancelled:
            emit("cancelled", speed="", eta="")
            log.info("视频下载已取消：%s", url)
        except Exception as exc:  # noqa: BLE001
            message = str(exc).strip().splitlines()[-1] if str(exc).strip() else exc.__class__.__name__
            emit("error", error=message, speed="", eta="")
            log.warning("视频下载失败：%s", exc)
        finally:
            if cookie_path:
                try:
                    Path(cookie_path).unlink(missing_ok=True)
                except OSError:
                    pass

    # ------------------------------------------------------------------ 事件泵
    def poll_events(self, budget_ms: int = 60) -> int:
        """在界面线程调用，处理后台线程投递的所有事件。"""
        processed = 0
        deadline = time.monotonic() + budget_ms / 1000.0
        while True:
            try:
                event = self._events.get_nowait()
            except queue.Empty:
                break
            self._handle_event(event)
            processed += 1
            if processed % 30 == 0 and time.monotonic() > deadline:
                break
        return processed

    def _handle_event(self, event: dict[str, Any]) -> None:
        kind = str(event.get("kind") or "")
        if kind == "_cookie_verified":
            self._on_cookie_verified(event)
        elif kind == "_detect_result":
            self._on_detect_result(event)
        elif kind == "_detect_error":
            task_id = str(event.get("task_id") or "")
            if event.get("generation") != self._detect_jobs.get(task_id):
                return
            self.notify("detect_state", task_id=task_id, state="error", message=event.get("message", ""))
            log.warning("检测直播间失败：%s", event.get("message"))
        elif kind == "_library_save_due":
            task_id = str(event.get("task_id") or "")
            state = self._libraries.get(task_id)
            if state is not None and state.dirty:
                self.save_library_now(task_id)
        elif kind == "_single_result":
            self._on_single_result(event)
        elif kind == "_history_items":
            self._on_history_items(event)
        elif kind == "_history_error":
            self._on_history_error(event)
        elif kind in ("_emoticon_progress", "_emoticons_result", "_emoticon_error"):
            self._on_emoticon_event(event)
        elif kind == "_download_update":
            self._on_download_update(event)
        elif kind == "_runner_error":
            self.notify(
                "runner_error",
                task_id=event.get("task_id", ""),
                message=event.get("message", ""),
            )
        else:
            self._on_runner_event(event)

    def _on_cookie_verified(self, event: dict[str, Any]) -> None:
        task_id = str(event.get("task_id") or "")
        if event.get("generation") != self._cookie_jobs.get(task_id):
            return
        task = self.cfg.task_by_id(task_id)
        if task is None:
            return
        state: CookieState = event["state"]
        if state.fingerprint != cookie_fingerprint(task.cookie):
            return
        self.cookie_states[task_id] = state
        if state.state == STATE_VALID:
            log.info("任务「%s」Cookie 验证通过：%s", task.display_name, state.detail)
        elif state.state == STATE_EXPIRED:
            log.warning("任务「%s」Cookie 已失效：%s", task.display_name, state.message)
        self.notify("cookie_changed", task_id=task_id)
        self.notify("task_changed", task_id=task_id, fields=["account"])

    def _state_from_login(self, cookie: str, login: LoginStatus, base: CookieState) -> CookieState:
        now = time.time()
        fp = cookie_fingerprint(cookie)
        if not login.known:
            return CookieState(
                state=STATE_NETWORK_ERROR,
                message=login.message or "无法连接 B 站验证登录状态",
                uid=base.uid,
                fingerprint=fp,
                checked_at=now,
            )
        if not login.logged_in:
            return CookieState(
                state=STATE_EXPIRED,
                message=login.message or "Cookie 已失效或未登录",
                uid=base.uid,
                fingerprint=fp,
                checked_at=now,
            )
        return CookieState(
            state=STATE_VALID,
            message="登录状态有效",
            uid=login.uid or base.uid,
            uname=login.uname,
            fingerprint=fp,
            checked_at=now,
        )

    def _on_detect_result(self, event: dict[str, Any]) -> None:
        task_id = str(event.get("task_id") or "")
        if event.get("generation") != self._detect_jobs.get(task_id):
            return
        task = self.cfg.task_by_id(task_id)
        if task is None:
            return
        room: RoomInfo = event["room"]
        login: LoginStatus = event["login"]
        dm: DanmakuConfig = event["dm"]
        cookie = str(event.get("cookie") or task.cookie)
        base = local_cookie_state(cookie)
        state = self._state_from_login(cookie, login, base)
        if cookie_fingerprint(cookie) == cookie_fingerprint(task.cookie):
            self.cookie_states[task_id] = state
        task.room_title = room.title
        task.anchor_name = room.anchor
        task.room_area = room.area
        task.room_live_status = room.live_status
        task.room_online = room.online
        self._dm_cache[self._dm_key(task)] = dm
        self.schedule_save()
        self.notify("cookie_changed", task_id=task_id)
        self.notify("detect_state", task_id=task_id, state="done")
        self.notify("detected", task_id=task_id, room=room, login=login, dm=dm)
        self.notify("task_changed", task_id=task_id, fields=["room_title", "anchor_name", "room_live_status"])
        log.info(
            "检测完成：%s（%s）｜%s｜可用模式 %d 种｜可用颜色 %d 种",
            room.room_id,
            room.title or "标题未知",
            dm.guard_text if dm.fetched else "权限未知",
            len(dm.enabled_modes),
            len(dm.enabled_colors),
        )

    def _on_single_result(self, event: dict[str, Any]) -> None:
        result: SingleResult = event["result"]
        self._single_pending.discard(result.task_id)
        self.single_results.append(result)
        self.single_results = self.single_results[-50:]
        self.notify("single_pending", task_id=result.task_id, pending=False)
        if result.ok:
            success(log, "单条弹幕发送成功：%s", result.text, extra={"emote_unique": result.emote_unique})
        else:
            log.error("单条弹幕发送失败：%s（%s）", result.text, result.message)
        self.notify(
            "single_result",
            task_id=result.task_id,
            ok=result.ok,
            text=result.text,
            message=result.message,
            target=result.target,
            emote_unique=result.emote_unique,
        )

    def _on_history_items(self, event: dict[str, Any]) -> None:
        if event.get("token") != self._history_token or not self.history_live:
            return
        task_id = str(event.get("task_id") or "")
        if task_id != self.history_task_id:
            return
        added = 0
        for item in event.get("items") or []:
            key = (item.uid, item.text, item.timeline)
            if key in self._history_keys:
                continue
            self._history_keys.add(key)
            self.history_items.append(item)
            added += 1
        if len(self.history_items) > 500:
            self.history_items = self.history_items[-500:]
            self._history_keys = {(i.uid, i.text, i.timeline) for i in self.history_items}
        interval = event.get("interval") or self.cfg.history_interval_seconds
        was_connecting = self.history_status.startswith("正在连接")
        self.history_status = f"实时滚动中 · 每 {interval:g} 秒 · 共 {len(self.history_items)} 条"
        if added or was_connecting:
            self.notify("history_changed")

    def _on_history_error(self, event: dict[str, Any]) -> None:
        if event.get("token") != self._history_token:
            return
        self._stop_history_worker(quiet=True)
        self.history_status = f"实时已停止：{event.get('message', '')}"
        log.warning("实时弹幕停止：%s", event.get("message", ""))
        self.notify("history_changed")

    def _on_emoticon_event(self, event: dict[str, Any]) -> None:
        kind = str(event.get("kind") or "")
        task_id = str(event.get("task_id") or "")
        if event.get("generation") != self._emoticon_jobs.get(task_id):
            return
        state = self.emoticon_state(task_id)
        if kind == "_emoticon_progress":
            state.status = str(event.get("message") or "")
            self.notify("emoticon_progress", task_id=task_id, message=state.status)
        elif kind == "_emoticons_result":
            state.packages = list(event.get("packages") or [])
            state.images = dict(event.get("images") or {})
            state.room_id = int(event.get("room_id") or 0)
            state.loading = False
            state.loaded = True
            total = sum(len(pkg.emoticons) for pkg in state.packages)
            state.status = f"已加载 {len(state.packages)} 个表情包 / {total} 个表情（图片 {len(state.images)} 个）"
            self.notify("emoticons_changed", task_id=task_id)
            self.notify("emoticon_progress", task_id=task_id, message=state.status)
        elif kind == "_emoticon_error":
            state.loading = False
            state.status = f"拉取失败：{event.get('message', '')}"
            self.notify("emoticons_changed", task_id=task_id)
            self.notify("emoticon_progress", task_id=task_id, message=state.status)

    def _on_download_update(self, event: dict[str, Any]) -> None:
        download_id = str(event.get("download_id") or "")
        state = self.downloads.get(download_id)
        if state is None:
            return
        status = str(event.get("status") or state.status)
        state.status = status
        if "progress" in event:
            state.progress = float(event.get("progress") or 0.0)
        if "speed" in event:
            state.speed = str(event.get("speed") or "")
        if "eta" in event:
            state.eta = str(event.get("eta") or "")
        if "title" in event and event.get("title"):
            state.title = str(event.get("title"))
        if "filename" in event:
            state.filename = str(event.get("filename") or "")
        if "error" in event:
            state.error = str(event.get("error") or "")
        if status == "done":
            self.notify("downloads_changed")
            self.notify("toast", level="success", message=f"视频下载完成：{state.title or state.url}")
        elif status == "error":
            self.notify("downloads_changed")
            self.notify("toast", level="error", message=f"视频下载失败：{state.error}")
        self.notify("download_changed", download_id=download_id)

    def _on_runner_event(self, event: dict[str, Any]) -> None:
        kind = str(event.get("kind") or "")
        task_id = str(event.get("task_id") or "")
        token = event.get("_token")
        runtime = self.runtimes.get(task_id)
        if runtime is None or token != runtime.token:
            return
        if kind == "status":
            state = event.get("state")
            runtime.status = state if state in ("starting", "running", "stopped") else runtime.status
            runtime.total = int(event.get("total", runtime.total))
            runtime.ok = int(event.get("ok", runtime.ok))
            runtime.failed = int(event.get("failed", runtime.failed))
            if event.get("source"):
                runtime.progress = str(event.get("source"))
            if state == "stopped":
                runtime.next_at = None
                runtime.error = str(event.get("message") or "")
                runtime.completed = bool(event.get("completed"))
                if runtime.error:
                    self.notify("runner_error", task_id=task_id, message=runtime.error)
                else:
                    log.info(
                        "任务「%s」已停止：共 %d 条，成功 %d 条，失败 %d 条",
                        runtime.runner.task.display_name,
                        runtime.total,
                        runtime.ok,
                        runtime.failed,
                    )
            self.notify("runtime_changed", task_id=task_id)
            self.notify("task_changed", task_id=task_id, fields=["status"])
        elif kind == "progress":
            runtime.total = int(event.get("total", runtime.total))
            runtime.ok = int(event.get("ok", runtime.ok))
            runtime.failed = int(event.get("failed", runtime.failed))
            if event.get("source"):
                runtime.progress = str(event.get("source"))
            task = self.cfg.task_by_id(task_id)
            if task is not None and task.source == SOURCE_NOVEL and isinstance(runtime.source, NovelSource):
                if task.novel_index != runtime.source.index:
                    task.novel_index = runtime.source.index
                    self.schedule_save()
                    self.notify("novel_progress", task_id=task_id, index=task.novel_index)
            self.notify("runtime_changed", task_id=task_id)
        elif kind == "schedule":
            runtime.next_at = event.get("next_at")
        elif kind == "permissions":
            config: DanmakuConfig = event["config"]
            task = self.cfg.task_by_id(task_id)
            if task is not None:
                self._dm_cache[self._dm_key(task)] = config
            self.notify("permissions", task_id=task_id, config=config)
        elif kind == "room":
            room: RoomInfo = event["room"]
            task = self.cfg.task_by_id(task_id)
            if task is not None:
                task.room_title = room.title
                task.anchor_name = room.anchor
                task.room_area = room.area
                task.room_live_status = room.live_status
                task.room_online = room.online
                self.schedule_save()
                self.notify("task_changed", task_id=task_id, fields=["room_title", "anchor_name"])
                self.notify("room_changed", task_id=task_id, room=room)

    # ------------------------------------------------------------------ 关闭
    def shutdown(self) -> None:
        self._closing = True
        self.stop_all()
        for runtime in list(self.runtimes.values()):
            runtime.runner.join(timeout=1.5)
        self.stop_history(quiet=True)
        for event in self._download_cancel.values():
            event.set()
        for timer in list(self._library_timers.values()):
            timer.cancel()
        self._library_timers.clear()
        self.flush_libraries()
        with self._lock:
            if self._save_timer is not None:
                self._save_timer.cancel()
                self._save_timer = None
        self.save_now()


def _pick_color_mode(task: TaskConfig, config: DanmakuConfig) -> tuple[int, int]:
    """按接口能力挑一个可用颜色和模式，发送前兜底。"""
    color = task.color
    mode = task.danmaku_mode
    if config.fetched:
        colors = {item.value for item in config.enabled_colors}
        modes = {item.value for item in config.enabled_modes}
        if color not in colors:
            color = 16777215 if 16777215 in colors else next(iter(colors), 16777215)
        if mode not in modes:
            mode = 1 if 1 in modes else next(iter(modes), 1)
    return color, mode
