"""BiliGo 配置模型：任务列表、全局设置与旧版本配置迁移。

设计原则：
* ``TaskConfig`` 是任务的唯一数据源，每个任务拥有独立 Cookie、房间、消息库和来源；
* 旧版 v2.x 配置里额外的顶层镜像字段只在加载时迁移一次，不再写回新配置；
* 支持源码运行与 PyInstaller 单文件运行（``sys.frozen`` 时数据放在 exe 同级目录）。
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import sys
import uuid
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

APP_NAME = "BiliGo"
CONFIG_VERSION = 4


def _writable_folder(folder: Path) -> bool:
    """判断目录是否可写（非管理员账户或安装在 Program Files 时可能不可写）。"""
    try:
        folder.mkdir(parents=True, exist_ok=True)
        probe = folder / f".biligo-write-test-{os.getpid()}.tmp"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def _resolve_app_dirs() -> tuple[Path, Path]:
    """返回 (数据目录, 只读资源目录)。

    便携模式优先把配置/日志/下载等数据放在 exe 同目录；
    如果 exe 目录不可写（例如放在 Program Files、只读盘，或以普通用户运行管理员解压的目录），
    自动回退到当前用户的 LOCALAPPDATA，避免“非管理员启动空白/写入失败”。
    """
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        resource_dir = Path(getattr(sys, "_MEIPASS", exe_dir))
    else:
        exe_dir = Path(__file__).resolve().parent.parent
        resource_dir = exe_dir
    if _writable_folder(exe_dir):
        return exe_dir, resource_dir
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
    if not base:
        home = Path.home()
        base = str(home / (".local" / "share" if os.name != "nt" else "AppData" / "Local"))
    return Path(base) / APP_NAME, resource_dir


# 项目根目录：源码运行是仓库根目录；冻结成 exe 后优先 exe 所在目录（便携数据），不可写时回退用户目录
APP_DIR, RESOURCE_DIR = _resolve_app_dirs()

CONFIG_PATH = Path(os.environ.get("BILIGO_CONFIG") or (APP_DIR / "config.json"))
CACHE_DIR = APP_DIR / "cache"
EXPORT_DIR = APP_DIR / "exports"
DOWNLOAD_DIR = APP_DIR / "downloads"
DATA_DIR = APP_DIR / "data"
RECORDINGS_DIR = APP_DIR / "recordings"
DB_PATH = DATA_DIR / "biligo.db"
DEFAULT_MESSAGES_FILE = "messages/weighted.json"

MODE_WEIGHTED = "weighted"
MODE_UNIFORM = "uniform"
MODES = (MODE_WEIGHTED, MODE_UNIFORM)
MODE_LABELS = {MODE_WEIGHTED: "按权重随机", MODE_UNIFORM: "完全随机"}

SOURCE_POOL = "pool"
SOURCE_NOVEL = "novel"
SOURCE_REPEAT = "repeat"
SOURCES = (SOURCE_POOL, SOURCE_NOVEL, SOURCE_REPEAT)
SOURCE_LABELS = {SOURCE_POOL: "弹幕池", SOURCE_NOVEL: "说书人", SOURCE_REPEAT: "复读机"}

MIN_INTERVAL_SECONDS = 1.0
MAX_INTERVAL_SECONDS = 3600.0
MIN_HISTORY_INTERVAL = 1.0
MAX_HISTORY_INTERVAL = 60.0
MIN_FONT_SIZE = 12
MAX_FONT_SIZE = 64
MAX_COLOR = 0xFFFFFF
MIN_NOVEL_CHUNK = 5
MAX_NOVEL_CHUNK = 30
DEFAULT_NOVEL_CHUNK = 20

# 录播清晰度（B 站直播 qn）
RECORD_QNS = (10000, 400, 250, 150, 80)
RECORD_QN_LABELS = {10000: "原画", 400: "蓝光", 250: "超清", 150: "高清", 80: "流畅"}
MIN_SEGMENT_MINUTES = 5
MAX_SEGMENT_MINUTES = 720
DEFAULT_SEGMENT_MINUTES = 30
MIN_MONITOR_INTERVAL = 10.0
MAX_MONITOR_INTERVAL = 600.0
DEFAULT_MONITOR_INTERVAL = 20.0
DEFAULT_ROOM_ID = 22676119
DEFAULT_COLOR = 5566168
DEFAULT_FONT_SIZE = 25


def resolve_path(value: str | Path) -> Path:
    """把配置里的相对路径解析到应用数据目录。"""
    path = Path(str(value)).expanduser()
    if not path.is_absolute():
        path = APP_DIR / path
    return path.resolve()


def store_path(path: Path) -> str:
    """把绝对路径尽量存成相对 APP_DIR 的 POSIX 路径，便于整个目录移动。"""
    resolved = Path(path).resolve()
    try:
        return resolved.relative_to(APP_DIR).as_posix()
    except ValueError:
        return str(resolved)


def new_task_id() -> str:
    return uuid.uuid4().hex[:10]


def cleanup_stale_runtime_dirs() -> None:
    """清理 PyInstaller 单文件模式上次退出时残留的空 _MEI 目录（仅 exe 同目录）。"""
    if not getattr(sys, "frozen", False):
        return
    current = Path(getattr(sys, "_MEIPASS", "")).resolve() if getattr(sys, "_MEIPASS", "") else None
    try:
        candidates = list(APP_DIR.glob("_MEI*"))
    except OSError:
        return
    for path in candidates:
        try:
            if not path.is_dir():
                continue
            if current is not None and path.resolve() == current:
                continue
            shutil.rmtree(path, ignore_errors=True)
        except OSError:
            continue


def ensure_runtime_dirs() -> None:
    """创建运行所需目录，并在首次运行时从打包资源补齐默认消息库。"""
    cleanup_stale_runtime_dirs()
    for folder in (APP_DIR / "messages", CACHE_DIR, EXPORT_DIR, DOWNLOAD_DIR, DATA_DIR, RECORDINGS_DIR, APP_DIR / "logs"):
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:  # pragma: no cover - 极端只读目录
            log.warning("创建目录失败 %s：%s", folder, exc)
    bundled = RESOURCE_DIR / "messages"
    target = APP_DIR / "messages"
    if bundled.exists() and bundled.resolve() != target.resolve():
        for source in bundled.glob("*.json"):
            dest = target / source.name
            if not dest.exists():
                try:
                    shutil.copy2(source, dest)
                except OSError as exc:
                    log.warning("复制默认消息库失败 %s：%s", source.name, exc)


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


@dataclass
class TaskConfig:
    """一个直播间的发送任务（多账号 / 多直播间）。"""

    id: str = ""
    name: str = ""
    room_id: int = DEFAULT_ROOM_ID
    cookie: str = ""
    interval_seconds: float = 30.0
    mode: str = MODE_WEIGHTED
    source: str = SOURCE_POOL
    messages_file: str = DEFAULT_MESSAGES_FILE
    novel_path: str = ""
    novel_index: int = 0
    novel_chunk_size: int = DEFAULT_NOVEL_CHUNK
    color: int = DEFAULT_COLOR
    fontsize: int = DEFAULT_FONT_SIZE
    danmaku_mode: int = 1
    avoid_repeat: bool = True
    # 直播间信息缓存（仅用于界面回显，避免每次切换都重复请求）
    room_title: str = ""
    anchor_name: str = ""
    room_area: str = ""
    room_live_status: int = 0
    room_online: int = 0
    # v4：账号库绑定、开播监控与自动录播
    account_id: str = ""
    monitor: bool = False
    auto_record: bool = False
    record_qn: int = 10000

    @property
    def display_name(self) -> str:
        return self.name or f"直播间 {self.room_id}"

    @property
    def messages_path(self) -> Path:
        return resolve_path(self.messages_file)

    @property
    def novel_file(self) -> Path | None:
        return resolve_path(self.novel_path) if self.novel_path else None

    def copy(self) -> "TaskConfig":
        return TaskConfig.from_dict(asdict(self))

    def storage_copy(self) -> "TaskConfig":
        cfg = self.copy()
        cfg.cookie = ""
        return cfg

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TaskConfig":
        cfg = cls()
        if not isinstance(data, dict):
            _normalize_task(cfg)
            return cfg
        for item in fields(cls):
            if item.name not in data:
                continue
            value = data[item.name]
            try:
                if item.name in _TASK_INT_FIELDS:
                    value = int(value)
                elif item.name in _TASK_FLOAT_FIELDS:
                    value = float(value)
                elif item.name in _TASK_BOOL_FIELDS:
                    value = bool(value)
                elif item.name in _TASK_STR_FIELDS:
                    value = "" if value is None else str(value)
            except (TypeError, ValueError):
                log.warning("任务配置项 %s=%r 无法解析，使用默认值", item.name, value)
                continue
            setattr(cfg, item.name, value)
        _normalize_task(cfg)
        return cfg

    @classmethod
    def from_legacy(cls, data: dict[str, Any], name: str = "") -> "TaskConfig":
        def pick(key: str, default: Any = None) -> Any:
            value = data.get(key, default)
            return default if value is None else value

        try:
            room_id = int(pick("room_id", DEFAULT_ROOM_ID))
        except (TypeError, ValueError):
            room_id = DEFAULT_ROOM_ID
        try:
            interval = float(pick("interval_seconds", 30.0))
        except (TypeError, ValueError):
            interval = 30.0
        try:
            color = int(pick("color", DEFAULT_COLOR))
        except (TypeError, ValueError):
            color = DEFAULT_COLOR
        try:
            fontsize = int(pick("fontsize", DEFAULT_FONT_SIZE))
        except (TypeError, ValueError):
            fontsize = DEFAULT_FONT_SIZE
        try:
            danmaku_mode = int(pick("danmaku_mode", 1))
        except (TypeError, ValueError):
            danmaku_mode = 1
        return cls(
            id=new_task_id(),
            name=name or f"直播间 {room_id}",
            room_id=room_id,
            cookie=str(pick("cookie", "")),
            interval_seconds=interval,
            mode=str(pick("mode", MODE_WEIGHTED)),
            messages_file=str(pick("messages_file", DEFAULT_MESSAGES_FILE)),
            color=color,
            fontsize=fontsize,
            danmaku_mode=danmaku_mode,
            avoid_repeat=bool(pick("avoid_repeat", True)),
            room_title=str(pick("room_title", "")),
            anchor_name=str(pick("anchor_name", "")),
        )


def _normalize_task(task: TaskConfig) -> None:
    task.id = task.id or new_task_id()
    task.room_id = task.room_id if task.room_id > 0 else DEFAULT_ROOM_ID
    task.name = task.name.strip() or f"直播间 {task.room_id}"
    task.mode = task.mode if task.mode in MODES else MODE_WEIGHTED
    task.source = task.source if task.source in SOURCES else SOURCE_POOL
    task.messages_file = (task.messages_file or DEFAULT_MESSAGES_FILE).strip() or DEFAULT_MESSAGES_FILE
    task.interval_seconds = float(_clamp(task.interval_seconds, MIN_INTERVAL_SECONDS, MAX_INTERVAL_SECONDS))
    task.fontsize = int(_clamp(task.fontsize, MIN_FONT_SIZE, MAX_FONT_SIZE))
    task.color = int(_clamp(task.color, 0, MAX_COLOR))
    task.novel_chunk_size = int(_clamp(task.novel_chunk_size, MIN_NOVEL_CHUNK, MAX_NOVEL_CHUNK))
    task.novel_index = max(0, int(task.novel_index))
    task.danmaku_mode = task.danmaku_mode if task.danmaku_mode in (1, 4, 5) else 1
    task.room_live_status = int(task.room_live_status or 0)
    task.room_online = max(0, int(task.room_online or 0))
    task.record_qn = task.record_qn if task.record_qn in RECORD_QNS else 10000
    task.account_id = str(task.account_id or "").strip()
    if task.auto_record:
        task.monitor = True


@dataclass
class AccountConfig:
    """保存的 B 站账号 Cookie（可在多个任务间复用）。"""

    id: str = ""
    name: str = ""
    cookie: str = ""
    uname: str = ""
    uid: str = ""

    @property
    def display_name(self) -> str:
        return self.name or self.uname or (f"UID {self.uid}" if self.uid else "未命名账号")

    def copy(self) -> "AccountConfig":
        return AccountConfig(self.id, self.name, self.cookie, self.uname, self.uid)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "cookie": self.cookie, "uname": self.uname, "uid": self.uid}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AccountConfig":
        data = data if isinstance(data, dict) else {}
        return cls(
            id=str(data.get("id") or new_task_id()),
            name=str(data.get("name") or ""),
            cookie=str(data.get("cookie") or ""),
            uname=str(data.get("uname") or ""),
            uid=str(data.get("uid") or ""),
        )


class AppConfig:
    """全局设置 + 任务列表 + 账号库（任务字段通过属性镜像到当前任务，兼容旧调用）。"""

    def __init__(
        self,
        save_cookie: bool = True,
        timeout_seconds: float = 5.0,
        history_interval_seconds: float = 2.0,
        tasks: list[TaskConfig] | None = None,
        active_task_id: str = "",
        accounts: list[AccountConfig] | None = None,
        monitor_interval_seconds: float = DEFAULT_MONITOR_INTERVAL,
        record_segment_minutes: int = DEFAULT_SEGMENT_MINUTES,
        recordings_dir: str = "recordings",
        **legacy: Any,
    ) -> None:
        self.save_cookie = bool(save_cookie)
        self.timeout_seconds = float(_clamp(timeout_seconds, 1.0, 30.0))
        self.history_interval_seconds = float(
            _clamp(history_interval_seconds, MIN_HISTORY_INTERVAL, MAX_HISTORY_INTERVAL)
        )
        self.monitor_interval_seconds = float(
            _clamp(monitor_interval_seconds, MIN_MONITOR_INTERVAL, MAX_MONITOR_INTERVAL)
        )
        self.record_segment_minutes = int(
            _clamp(record_segment_minutes, MIN_SEGMENT_MINUTES, MAX_SEGMENT_MINUTES)
        )
        self.recordings_dir = (recordings_dir or "recordings").strip() or "recordings"
        self.accounts: list[AccountConfig] = [acc.copy() for acc in (accounts or [])]
        self.tasks: list[TaskConfig] = [task.copy() for task in (tasks or [])]
        self.active_task_id = active_task_id
        if not self.tasks:
            self.tasks = [TaskConfig.from_legacy(legacy, "主直播间")]
            self.active_task_id = self.tasks[0].id
        for task in self.tasks:
            _normalize_task(task)
        ids = {task.id for task in self.tasks}
        if self.active_task_id not in ids:
            self.active_task_id = self.tasks[0].id

    # ------------------------------------------------------------------ 任务
    @property
    def active_task(self) -> TaskConfig:
        for task in self.tasks:
            if task.id == self.active_task_id:
                return task
        if not self.tasks:
            self.tasks = [TaskConfig(name="主直播间")]
        self.active_task_id = self.tasks[0].id
        return self.tasks[0]

    @active_task.setter
    def active_task(self, task: TaskConfig) -> None:
        self.active_task_id = task.id

    def task_by_id(self, task_id: str) -> TaskConfig | None:
        for task in self.tasks:
            if task.id == task_id:
                return task
        return None

    def account_by_id(self, account_id: str) -> AccountConfig | None:
        for account in self.accounts:
            if account.id == account_id:
                return account
        return None

    @property
    def recordings_path(self) -> Path:
        return resolve_path(self.recordings_dir)

    def add_task(self, task: TaskConfig | None = None) -> TaskConfig:
        task = task or TaskConfig(name=f"直播间 {self.active_task.room_id}")
        task.id = task.id or new_task_id()
        _normalize_task(task)
        self.tasks.append(task)
        self.active_task_id = task.id
        return task

    def remove_task(self, task_id: str) -> bool:
        if len(self.tasks) <= 1:
            return False
        for index, task in enumerate(self.tasks):
            if task.id == task_id:
                del self.tasks[index]
                if self.active_task_id == task_id:
                    self.active_task_id = self.tasks[max(0, index - 1)].id
                return True
        return False

    # -------------------------------------------- 兼容旧接口：顶层字段代理当前任务
    def _proxy(name: str):  # type: ignore[no-untyped-def]
        def getter(self: "AppConfig") -> Any:
            return getattr(self.active_task, name)

        def setter(self: "AppConfig", value: Any) -> None:
            setattr(self.active_task, name, value)

        return property(getter, setter)

    cookie = _proxy("cookie")
    room_id = _proxy("room_id")
    interval_seconds = _proxy("interval_seconds")
    mode = _proxy("mode")
    messages_file = _proxy("messages_file")
    avoid_repeat = _proxy("avoid_repeat")
    color = _proxy("color")
    fontsize = _proxy("fontsize")
    danmaku_mode = _proxy("danmaku_mode")
    room_title = _proxy("room_title")
    anchor_name = _proxy("anchor_name")

    @property
    def messages_path(self) -> Path:
        return self.active_task.messages_path

    def sync_from_active_task(self) -> None:
        """兼容旧调用：新模型没有顶层镜像字段，无需同步。"""
        _ = self.active_task

    # ------------------------------------------------------------------ 读写
    def copy(self) -> "AppConfig":
        """返回独立副本（包含 Cookie），避免后台线程读到界面后续修改。"""
        return AppConfig.from_dict(self._full_dict())

    def storage_copy(self) -> "AppConfig":
        """写盘用副本：关闭「保存 Cookie」时清空所有任务与账号库的 Cookie。"""
        cfg = self.copy()
        if not cfg.save_cookie:
            for task in cfg.tasks:
                task.cookie = ""
            for account in cfg.accounts:
                account.cookie = ""
        return cfg

    def _full_dict(self) -> dict[str, Any]:
        return {
            "version": CONFIG_VERSION,
            "save_cookie": self.save_cookie,
            "timeout_seconds": self.timeout_seconds,
            "history_interval_seconds": self.history_interval_seconds,
            "monitor_interval_seconds": self.monitor_interval_seconds,
            "record_segment_minutes": self.record_segment_minutes,
            "recordings_dir": self.recordings_dir,
            "active_task_id": self.active_task_id,
            "accounts": [account.to_dict() for account in self.accounts],
            "tasks": [task.to_dict() for task in self.tasks],
        }

    def to_dict(self) -> dict[str, Any]:
        """导出干净的新版配置（不包含旧版顶层镜像字段）。"""
        data = self._full_dict()
        if not self.save_cookie:
            for task in data["tasks"]:
                task["cookie"] = ""
            for account in data["accounts"]:
                account["cookie"] = ""
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AppConfig":
        if not isinstance(data, dict):
            return cls()
        save_cookie = bool(data.get("save_cookie", True))
        try:
            timeout = float(data.get("timeout_seconds", 5.0))
        except (TypeError, ValueError):
            timeout = 5.0
        try:
            history_interval = float(data.get("history_interval_seconds", 2.0))
        except (TypeError, ValueError):
            history_interval = 2.0

        tasks: list[TaskConfig] = []
        raw_tasks = data.get("tasks")
        if isinstance(raw_tasks, list) and raw_tasks:
            seen: set[str] = set()
            for item in raw_tasks:
                if not isinstance(item, dict):
                    continue
                task = TaskConfig.from_dict(item)
                if task.id in seen:
                    task.id = new_task_id()
                seen.add(task.id)
                tasks.append(task)
        else:
            # v1 / v2 单任务旧配置：顶层字段迁移成一个任务
            tasks = [TaskConfig.from_legacy(data, "主直播间")]

        try:
            monitor_interval = float(data.get("monitor_interval_seconds", DEFAULT_MONITOR_INTERVAL))
        except (TypeError, ValueError):
            monitor_interval = DEFAULT_MONITOR_INTERVAL
        try:
            segment_minutes = int(data.get("record_segment_minutes", DEFAULT_SEGMENT_MINUTES))
        except (TypeError, ValueError):
            segment_minutes = DEFAULT_SEGMENT_MINUTES
        recordings_dir = str(data.get("recordings_dir") or "recordings")
        accounts: list[AccountConfig] = []
        seen_accounts: set[str] = set()
        raw_accounts = data.get("accounts")
        if isinstance(raw_accounts, list):
            for item in raw_accounts:
                if not isinstance(item, dict):
                    continue
                account = AccountConfig.from_dict(item)
                if account.id in seen_accounts:
                    account.id = new_task_id()
                seen_accounts.add(account.id)
                accounts.append(account)

        active = str(data.get("active_task_id") or "")
        return cls(
            save_cookie=save_cookie,
            timeout_seconds=timeout,
            history_interval_seconds=history_interval,
            tasks=tasks,
            active_task_id=active,
            accounts=accounts,
            monitor_interval_seconds=monitor_interval,
            record_segment_minutes=segment_minutes,
            recordings_dir=recordings_dir,
        )


_TASK_INT_FIELDS = {
    "room_id", "color", "fontsize", "danmaku_mode", "novel_index", "novel_chunk_size",
    "room_live_status", "room_online", "record_qn",
}
_TASK_FLOAT_FIELDS = {"interval_seconds"}
_TASK_BOOL_FIELDS = {"avoid_repeat", "monitor", "auto_record"}
_TASK_STR_FIELDS = {
    "id", "name", "cookie", "mode", "source", "messages_file", "account_id",
    "novel_path", "room_title", "anchor_name", "room_area",
}


def load_config(path: Path = CONFIG_PATH) -> AppConfig:
    """读取配置；文件缺失或损坏时回退到默认值，不让程序启动失败。"""
    if not path.exists():
        log.info("未找到 %s，使用默认配置", path.name)
        return AppConfig()
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        log.warning("读取 %s 失败：%s，使用默认配置", path.name, exc)
        return AppConfig()
    except ValueError as exc:
        backup = path.with_suffix(path.suffix + ".bad")
        try:
            path.replace(backup)
            log.warning("配置文件不是合法 JSON（%s），已备份为 %s", exc, backup.name)
        except OSError:
            log.warning("配置文件不是合法 JSON（%s），使用默认配置", exc)
        return AppConfig()
    if not isinstance(raw, dict):
        log.warning("%s 的内容不是 JSON 对象，使用默认配置", path.name)
        return AppConfig()
    version = raw.get("version")
    if version != CONFIG_VERSION:
        log.info("检测到旧版配置（version=%s），已自动迁移到 v%s 数据模型", version, CONFIG_VERSION)
        backup = path.with_name(path.name + f".v{version or 1}.bak")
        if not backup.exists():
            try:
                shutil.copy2(path, backup)
                log.info("旧版配置已备份为 %s", backup.name)
            except OSError as exc:
                log.warning("备份旧版配置失败：%s", exc)
    return AppConfig.from_dict(raw)


def save_config(cfg: AppConfig, path: Path = CONFIG_PATH) -> None:
    """原子写入配置；关闭保存 Cookie 时自动剔除所有 Cookie。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    clean = cfg.storage_copy()
    text = json.dumps(clean.to_dict(), ensure_ascii=False, indent=2) + "\n"
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
