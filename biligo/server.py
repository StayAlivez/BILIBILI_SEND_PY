"""本地 Web 服务：静态前端、JSON API、SSE 事件流、直播 HLS 代理与录播媒体服务。

技术基线（最小依赖）：
* 仅标准库 ``http.server``，后端不依赖 Qt / Web 框架；
* 前端由系统自带 Edge 以 ``--app`` 应用窗口方式打开；
* 仅监听 127.0.0.1，所有数据保存在应用目录。
"""

from __future__ import annotations

import json
import logging
import mimetypes
import os
import string
import subprocess
import sys
import time as _time_mod
import queue
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import parse_qs, quote, unquote, urlparse

from . import __version__
from .client import BilibiliClient, BilibiliError, DEFAULT_USER_AGENT, Emoticon, HistoryDanmaku
from .config import APP_DIR, DATA_DIR, DOWNLOAD_DIR, EXPORT_DIR, RECORD_QN_LABELS, SOURCE_LABELS, MODE_LABELS
from .launcher import is_low_integrity
from .messages import parse_message_dicts
from .workshop import analyze_rows

log = logging.getLogger(__name__)


def open_path_with_system(path: Path) -> None:
    """用系统文件管理器打开目录，或在资源管理器中定位文件。

    注意：Windows 上 ``os.startfile(dir)`` 在普通用户/部分系统策略下会抛
    ``[WinError 5] 拒绝访问``；改用 ``explorer.exe <dir>`` 可稳定打开。
    """
    if os.name == "nt":
        if is_low_integrity():
            # 低完整性进程启动 explorer.exe 会触发 0xc0000142（DLL 初始化失败），
            # 改为明确提示并返回路径，由前端复制给用户手动打开。
            raise PermissionError(
                "当前程序运行在系统受限目录（低完整性），Windows 不允许它启动资源管理器；"
                "请把 BiliGo 解压到桌面或任意普通文件夹后再运行。要打开的路径：" + str(path)
            )
        if path.is_dir():
            subprocess.Popen(["explorer.exe", str(path)])
        else:
            subprocess.Popen(["explorer.exe", "/select,", str(path)])
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


WEB_DIR = Path(__file__).resolve().parent / "web"
MAX_BODY_BYTES = 20 * 1024 * 1024
ALLOWED_MEDIA_SUFFIXES = (
    "bilivideo.com",
    "bilivideo.cn",
    "hdslb.com",
    "akamaized.net",
    "szbdyd.com",
    "mountaintoys.cn",
    "bilibili.com",
    "biliapi.net",
    "biliapi.com",
    "biliimg.com",
)


def _media_host_allowed(host: str) -> bool:
    host = (host or "").lower().strip(".")
    if not host:
        return False
    for suffix in ALLOWED_MEDIA_SUFFIXES:
        if host == suffix or host.endswith("." + suffix):
            return True
    return False


def _media_request(url: str, referer: str, timeout: float = 15.0) -> tuple[bytes, str]:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": DEFAULT_USER_AGENT,
            "Referer": referer,
            "Origin": "https://live.bilibili.com",
            "Accept": "*/*",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read(), str(response.headers.get("Content-Type") or "")


def _rewrite_m3u8(text: str, base_url: str, task_id: str) -> str:
    lines: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            def repl(match: re.Match[str]) -> str:
                absolute = urllib.parse.urljoin(base_url, match.group(1))
                return f'URI="/api/hls/fetch?task_id={quote(task_id)}&u={quote(absolute, safe="")}"'

            lines.append(re.sub(r'URI="([^"]+)"', repl, line))
        else:
            absolute = urllib.parse.urljoin(base_url, line)
            lines.append(f"/api/hls/fetch?task_id={quote(task_id)}&u={quote(absolute, safe='')}")
    return "\n".join(lines) + "\n"


class BroadcastLogHandler(logging.Handler):
    """把日志格式化后放进 SSE 广播与环形缓冲。"""

    def __init__(self, app: "AppServer") -> None:
        super().__init__(level=logging.INFO)
        self.app = app

    def emit(self, record: logging.LogRecord) -> None:
        try:
            payload = {
                "level": record.levelname.lower(),
                "message": record.getMessage(),
                "at": record.created,
                "clock": time.strftime("%H:%M:%S", time.localtime(record.created)),
            }
            self.app.add_log(payload)
        except Exception:  # noqa: BLE001
            self.handleError(record)


class _SilentRequestHandler(BaseHTTPRequestHandler):
    app: "AppServer"

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        log.debug("HTTP " + fmt, *args)


class AppRequestHandler(_SilentRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "BiliGo/4.0"

    # ---------------------------------------------------------------- 基础
    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_HEAD(self) -> None:  # noqa: N802
        self._dispatch("HEAD")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    def do_PATCH(self) -> None:  # noqa: N802
        self._dispatch("PATCH")

    def do_DELETE(self) -> None:  # noqa: N802
        self._dispatch("DELETE")

    def _read_body(self) -> bytes:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return b""
        if length > MAX_BODY_BYTES:
            raise ValueError("请求体过大")
        return self.rfile.read(length)

    def _send(self, status: int, body: bytes, content_type: str, headers: dict[str, str] | None = None, head: bool = False) -> None:
        extra = dict(headers or {})
        cache = extra.pop("Cache-Control", "no-store")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in extra.items():
            self.send_header(key, value)
        self.end_headers()
        if not head and body:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _json(self, payload: Any, status: int = 200, head: bool = False) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8", head=head)

    # ---------------------------------------------------------------- 分发
    def _dispatch(self, method: str) -> None:
        app: AppServer = self.server.app  # type: ignore[attr-defined]
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        query = parse_qs(parsed.query)

        # 不需要 API 锁/JSON 的路径
        if path == "/api/health":
            self._json(
                {"ok": True, "app": "BiliGo", "version": __version__, "pid": os.getpid(), "port": app.port},
                head=(method == "HEAD"),
            )
            return
        if path == "/api/events":
            self._handle_events(app, head=(method == "HEAD"))
            return
        if path == "/api/ping":
            # 心跳不参与全局 API 锁：即使其它接口正在做慢操作，本地服务也必须能立刻确认页面存活。
            # 注意先读完 POST 请求体，否则 keep-alive 连接上的下一个请求会被残留的 "{}" 污染。
            if method == "POST":
                try:
                    self._read_body()
                except ValueError:
                    pass
            self._handle_ping(app, query, head=(method == "HEAD"))
            return
        if path.startswith("/api/hls/"):
            self._handle_hls(app, path, query)
            return
        if path.startswith("/media/records/"):
            self._handle_media(app, path, method == "HEAD")
            return
        if path == "/overlay":
            self._handle_static(app, "/overlay.html", head=(method == "HEAD"))
            return
        if path == "/" or path == "/index.html":
            self._handle_static(app, "/index.html", head=(method == "HEAD"))
            return
        if path.startswith("/static/"):
            self._handle_static(app, path[len("/static"):], head=(method == "HEAD"))
            return
        if path == "/favicon.ico":
            self._handle_static(app, "/favicon.ico", head=(method == "HEAD"))
            return

        # 读取 JSON 请求体
        body: dict[str, Any] = {}
        if method in ("POST", "PATCH", "DELETE"):
            try:
                raw = self._read_body()
                if raw:
                    parsed_body = json.loads(raw.decode("utf-8"))
                    if isinstance(parsed_body, dict):
                        body = parsed_body
                    else:
                        raise ValueError("JSON 请求体必须是对象")
            except ValueError as exc:
                self._json({"ok": False, "error": f"请求格式错误：{exc}"}, 400)
                return

        try:
            with app.api_lock:
                result = app.dispatch_api(method, path, query, body)
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, (ValueError, BilibiliError)):
                self._json({"ok": False, "error": str(exc)}, 400)
                return
            log.exception("API 处理异常：%s %s", method, path)
            self._json({"ok": False, "error": f"服务器内部错误：{exc}"}, 500)
            return

        if result is None:
            self._json({"ok": False, "error": "接口不存在"}, 404)
            return
        status, kind, payload = result
        if kind == "json":
            self._json(payload, status=status, head=(method == "HEAD"))
        elif kind == "bytes":
            data, content_type, headers = payload
            self._send(status, data, content_type, headers=headers, head=(method == "HEAD"))
        elif kind == "download":
            path_obj, filename = payload
            self._send_download(path_obj, filename, head=(method == "HEAD"))
        else:
            self._json({"ok": False, "error": "未知响应类型"}, 500)

    def _handle_ping(self, app: "AppServer", query: dict[str, list[str]], head: bool = False) -> None:
        was_connected = app._had_client
        app._had_client = True
        app._last_heartbeat = time.time()
        if (query.get("mini") or [""])[0] == "1":
            app._mini_beats += 1
            token = ((query.get("w") or [""])[0]).strip()[:32]
            if token:
                app._mini_tokens.add(token)
        if not was_connected:
            log.info("前端页面已连接（心跳）")
        self._json({"ok": True, "now": time.time()}, head=head)

    # ---------------------------------------------------------------- 静态
    def _handle_static(self, app: "AppServer", relative: str, head: bool = False) -> None:
        relative = relative.lstrip("/")
        root = app.web_dir.resolve()
        candidate = (root / relative).resolve()
        try:
            candidate.relative_to(root)
        except ValueError:
            self._send(403, b"Forbidden", "text/plain; charset=utf-8", head=head)
            return
        if not candidate.is_file():
            self._json({"ok": False, "error": "页面不存在"}, 404, head=head)
            return
        ctype = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
        if candidate.suffix == ".js":
            ctype = "application/javascript; charset=utf-8"
        elif candidate.suffix == ".css":
            ctype = "text/css; charset=utf-8"
        elif candidate.suffix == ".html":
            ctype = "text/html; charset=utf-8"
        elif candidate.suffix == ".svg":
            ctype = "image/svg+xml"
        try:
            data = candidate.read_bytes()
        except OSError as exc:
            self._json({"ok": False, "error": str(exc)}, 500, head=head)
            return
        cache = "public, max-age=86400" if relative.startswith("vendor/") else "no-cache"
        self._send(
            200,
            data,
            ctype,
            headers={"Cache-Control": cache},
            head=head,
        )

    def _send_download(self, path: Path, filename: str, head: bool = False) -> None:
        try:
            size = path.stat().st_size
        except OSError:
            self._json({"ok": False, "error": "导出文件已不存在"}, 404)
            return
        ascii_name = re.sub(r"[^A-Za-z0-9._-]+", "_", filename).strip("_") or "danmaku-video.mp4"
        if not ascii_name.lower().endswith(".mp4"):
            ascii_name += ".mp4"
        encoded = quote(filename)
        self.send_response(200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Length", str(size))
        self.send_header("Content-Disposition", f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{encoded}')
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if head:
            return
        try:
            with open(path, "rb") as handle:
                while True:
                    chunk = handle.read(512 * 1024)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    # ---------------------------------------------------------------- SSE
    def _handle_events(self, app: "AppServer", head: bool = False) -> None:
        if head:
            self._send(200, b"", "text/event-stream", head=True)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = True
        client_queue: "queue.Queue[tuple[str, dict[str, Any]]]" = queue.Queue(maxsize=300)
        app.register_sse(client_queue)
        try:
            self.wfile.write(b"event: hello\ndata: {}\n\n")
            self.wfile.flush()
            while not app.stop_requested:
                try:
                    event, payload = client_queue.get(timeout=4.0)
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                data = json.dumps(payload, ensure_ascii=False)
                chunk = f"event: {event}\ndata: {data}\n\n".encode("utf-8")
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError, ValueError):
            pass
        finally:
            app.unregister_sse(client_queue)

    # ---------------------------------------------------------------- HLS
    def _handle_hls(self, app: "AppServer", path: str, query: dict[str, list[str]]) -> None:
        try:
            if path == "/api/hls/master":
                task_id = (query.get("task_id") or [""])[0]
                with app.api_lock:
                    task = app.controller.task(task_id)
                    snapshot = task.copy() if task is not None else None
                if snapshot is None:
                    self._send(404, b"task not found", "text/plain; charset=utf-8")
                    return
                client = BilibiliClient(snapshot.cookie, timeout=max(8.0, float(app.controller.cfg.timeout_seconds) + 3.0))
                streams = client.get_live_streams(snapshot.room_id)
                if not streams.available:
                    self._send(503, streams.message.encode("utf-8"), "text/plain; charset=utf-8")
                    return
                url = streams.play_url
                data, _ctype = _media_request(url, f"https://live.bilibili.com/{snapshot.room_id}")
                text = data.decode("utf-8", "replace")
                if "#EXTM3U" not in text:
                    self._send(502, b"invalid playlist", "text/plain; charset=utf-8")
                    return
                rewritten = _rewrite_m3u8(text, url, task_id).encode("utf-8")
                self._send(200, rewritten, "application/vnd.apple.mpegurl", headers={"Cache-Control": "no-store"})
                return
            if path == "/api/hls/fetch":
                task_id = (query.get("task_id") or [""])[0]
                target = (query.get("u") or [""])[0]
                parsed_target = urlparse(target)
                if parsed_target.scheme not in ("http", "https") or not _media_host_allowed(parsed_target.hostname or ""):
                    self._send(403, b"forbidden host", "text/plain; charset=utf-8")
                    return
                with app.api_lock:
                    task = app.controller.task(task_id)
                    room_id = task.room_id if task is not None else 0
                data, ctype = _media_request(target, f"https://live.bilibili.com/{room_id}")
                if data[:7] == b"#EXTM3U":
                    text = data.decode("utf-8", "replace")
                    out = _rewrite_m3u8(text, target, task_id).encode("utf-8")
                    self._send(200, out, "application/vnd.apple.mpegurl", headers={"Cache-Control": "no-store"})
                    return
                if not ctype or "octet-stream" in ctype:
                    ctype = "video/mp2t"
                self._send(200, data, ctype, headers={"Cache-Control": "no-store"})
                return
            self._send(404, b"not found", "text/plain; charset=utf-8")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            log.warning("HLS 代理请求失败：%s", exc)
            self._send(502, str(exc).encode("utf-8", "replace"), "text/plain; charset=utf-8")

    # ---------------------------------------------------------------- 媒体文件
    def _handle_media(self, app: "AppServer", path: str, head: bool = False) -> None:
        rest = path[len("/media/records/"):]
        parts = rest.split("/")
        if len(parts) != 2:
            self._send(404, b"not found", "text/plain; charset=utf-8", head=head)
            return
        rec_id, filename = parts
        if not re.fullmatch(r"[0-9a-fA-F]{6,32}", rec_id) or "/" in filename or "\\" in filename or not filename.lower().endswith(".mp4"):
            self._send(403, b"forbidden", "text/plain; charset=utf-8", head=head)
            return
        with app.api_lock:
            state = app.controller.recorder.active.get(rec_id)
            dir_text = state.dir if state is not None else ""
            if not dir_text:
                row = app.controller.db.get_recording(rec_id)
                dir_text = str(row.get("dir") or "") if row else ""
        if not dir_text:
            self._send(404, b"recording not found", "text/plain; charset=utf-8", head=head)
            return
        base_dir = Path(dir_text).resolve()
        target = (base_dir / filename).resolve()
        try:
            target.relative_to(base_dir)
        except ValueError:
            self._send(403, b"forbidden", "text/plain; charset=utf-8", head=head)
            return
        if not target.is_file():
            self._send(404, b"file not found", "text/plain; charset=utf-8", head=head)
            return
        size = target.stat().st_size
        range_header = self.headers.get("Range") or ""
        start, end = 0, size - 1
        status = 200
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
        if match and size > 0:
            raw_start, raw_end = match.group(1), match.group(2)
            if raw_start:
                start = int(raw_start)
                end = int(raw_end) if raw_end else size - 1
            elif raw_end:
                suffix = int(raw_end)
                start = max(0, size - suffix)
                end = size - 1
            if start > end or start >= size:
                self._send(416, b"", "text/plain; charset=utf-8", headers={"Content-Range": f"bytes */{size}"}, head=head)
                return
            end = min(end, size - 1)
            status = 206
        length = max(0, end - start + 1)
        self.send_response(status)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if head:
            return
        try:
            with open(target, "rb") as handle:
                handle.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = handle.read(min(256 * 1024, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass


class AppServer:
    def __init__(
        self,
        controller: Any,
        preferred_port: int = 17310,
        port: int | None = None,
        auto_exit: bool = False,
        open_mini: Any = None,
        static_dir: Path | None = None,
    ) -> None:
        self.controller = controller
        self.api_lock = threading.RLock()
        self.preferred_port = int(preferred_port)
        self.requested_port = port
        self.auto_exit = bool(auto_exit)
        self.open_mini = open_mini
        self.web_dir = Path(static_dir) if static_dir else WEB_DIR
        self.httpd: ThreadingHTTPServer | None = None
        self.port = 0
        self._serve_thread: threading.Thread | None = None
        self._pump_thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._sse_lock = threading.Lock()
        self._sse_clients: list["queue.Queue[tuple[str, dict[str, Any]]]"] = []
        self._logs: "deque[dict[str, Any]]" = deque(maxlen=500)
        self._logs_lock = threading.Lock()
        self._started_at = time.time()
        self._last_heartbeat = time.time()
        self._had_client = False
        self._last_sse_empty = 0.0
        self._mini_beats = 0
        self._mini_tokens: set[str] = set()
        self._stopped = False
        self._prev_notify = getattr(controller, "_notify", None)
        controller._notify = self._on_controller_notify
        self._log_handler = BroadcastLogHandler(self)
        root_logger = logging.getLogger()
        root_logger.addHandler(self._log_handler)

    # ---------------------------------------------------------------- 生命周期
    def bind(self) -> int:
        if self.httpd is not None:
            return self.port
        ports: list[int] = []
        if self.requested_port is not None:
            ports = [int(self.requested_port)]
        else:
            ports = list(range(self.preferred_port, self.preferred_port + 20)) + [0]
        last_error: Exception | None = None
        for candidate in ports:
            try:
                httpd = ThreadingHTTPServer(("127.0.0.1", candidate), AppRequestHandler)
                httpd.daemon_threads = True
                httpd.block_on_close = False
                httpd.app = self  # type: ignore[attr-defined]
                self.httpd = httpd
                self.port = int(httpd.server_address[1])
                return self.port
            except OSError as exc:
                last_error = exc
                continue
        raise RuntimeError(f"无法绑定本地端口：{last_error}")

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> int:
        self.bind()
        assert self.httpd is not None
        self._started_at = time.time()
        self._last_heartbeat = time.time()
        self._serve_thread = threading.Thread(
            target=self.httpd.serve_forever, kwargs={"poll_interval": 0.2}, name="http-server", daemon=True
        )
        self._serve_thread.start()
        self._pump_thread = threading.Thread(target=self._pump_loop, name="event-pump", daemon=True)
        self._pump_thread.start()
        return self.port

    def wait(self) -> None:
        self._stop_event.wait()

    def request_stop(self) -> None:
        if not self._stop_event.is_set():
            self._stop_event.set()

    @property
    def stop_requested(self) -> bool:
        return self._stop_event.is_set()

    @property
    def has_client(self) -> bool:
        """前端是否已经真正连上（完成过页面启动的 ping / SSE）。"""
        return bool(self._had_client)

    @property
    def mini_beats(self) -> int:
        return int(self._mini_beats)

    def mini_token_seen(self, token: str) -> bool:
        return token in self._mini_tokens

    def close(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        self._stop_event.set()
        if self.httpd is not None:
            try:
                self.httpd.shutdown()
            except Exception:  # noqa: BLE001
                pass
            try:
                self.httpd.server_close()
            except Exception:  # noqa: BLE001
                pass
        root_logger = logging.getLogger()
        try:
            root_logger.removeHandler(self._log_handler)
        except Exception:  # noqa: BLE001
            pass

    # ---------------------------------------------------------------- 事件/日志
    def _on_controller_notify(self, event: str, payload: dict[str, Any]) -> None:
        if callable(self._prev_notify):
            try:
                self._prev_notify(event, payload)
            except Exception:  # noqa: BLE001
                pass
        self.publish(event, payload)

    def publish(self, event: str, payload: dict[str, Any] | None = None) -> None:
        data = payload if isinstance(payload, dict) else {}
        with self._sse_lock:
            clients = list(self._sse_clients)
        for client_queue in clients:
            try:
                client_queue.put_nowait((event, data))
            except queue.Full:
                continue

    def register_sse(self, client_queue: "queue.Queue[tuple[str, dict[str, Any]]]") -> None:
        with self._sse_lock:
            self._sse_clients.append(client_queue)
        was_connected = self._had_client
        self._had_client = True
        self._last_heartbeat = time.time()
        if not was_connected:
            log.info("前端页面已连接（SSE）")

    def unregister_sse(self, client_queue: "queue.Queue[tuple[str, dict[str, Any]]]") -> None:
        with self._sse_lock:
            if client_queue in self._sse_clients:
                self._sse_clients.remove(client_queue)
            if not self._sse_clients:
                self._last_sse_empty = time.time()

    def _has_sse_clients(self) -> bool:
        with self._sse_lock:
            return bool(self._sse_clients)

    def add_log(self, payload: dict[str, Any]) -> None:
        with self._logs_lock:
            self._logs.append(payload)
        self.publish("log", payload)

    def logs_tail(self) -> list[dict[str, Any]]:
        with self._logs_lock:
            return list(self._logs)

    def _pump_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                with self.api_lock:
                    self.controller.poll_events(budget_ms=40)
            except Exception:  # noqa: BLE001
                log.exception("事件泵异常")
            if self.auto_exit:
                now = time.time()
                if self._had_client:
                    # 浏览器后台标签/最小化时定时器会被节流，心跳超时放宽到 150 秒；
                    # 页面关闭时 SSE 连接会断开（最多 4 秒发现），此时 30 秒无心跳即可安全退出。
                    if now - self._last_heartbeat > 150.0:
                        log.info("前端窗口长时间无心跳，自动退出")
                        self.request_stop()
                        break
                    if (not self._has_sse_clients()
                            and now - self._last_sse_empty > 12.0
                            and now - self._last_heartbeat > 12.0):
                        log.info("前端窗口已关闭，自动退出")
                        self.request_stop()
                        break
                elif now - self._started_at > 90.0:
                    log.warning("等待前端连接超时，自动退出")
                    self.request_stop()
                    break
            time.sleep(0.02)

    # ---------------------------------------------------------------- 状态快照
    @staticmethod
    def _cookie_public(state: Any) -> dict[str, Any]:
        return {
            "state": state.state,
            "label": state.label,
            "message": state.message,
            "detail": state.detail,
            "short_detail": state.short_detail,
            "uid": state.uid,
            "uname": state.uname,
            "checked_at": state.checked_at,
            "checked_text": state.checked_text,
            "warnings": list(state.warnings),
            "fingerprint": state.fingerprint,
        }

    def _task_public(self, task: Any) -> dict[str, Any]:
        controller = self.controller
        data = task.to_dict()
        data["cookie_state"] = self._cookie_public(controller.cookie_state(task.id))
        runtime = controller.runtime(task.id)
        running = controller.is_running(task.id)
        data["runtime"] = {
            "running": running,
            "status": getattr(runtime, "status", "stopped" if runtime else "idle"),
            "total": int(getattr(runtime, "total", 0) or 0),
            "ok": int(getattr(runtime, "ok", 0) or 0),
            "failed": int(getattr(runtime, "failed", 0) or 0),
            "progress": str(getattr(runtime, "progress", "") or ""),
            "next_at": getattr(runtime, "next_at", None),
            "error": str(getattr(runtime, "error", "") or ""),
            "completed": bool(getattr(runtime, "completed", False)),
        }
        if data["runtime"].get("next_at"):
            try:
                data["runtime"]["next_in"] = max(0.0, float(data["runtime"]["next_at"]) - _time_mod.monotonic())
            except (TypeError, ValueError):
                data["runtime"]["next_in"] = None
        else:
            data["runtime"]["next_in"] = None
        data["single_pending"] = controller.single_pending(task.id)
        rec = controller.recorder.active_for_task(task.id)
        data["recording"] = rec.to_public() if rec is not None else None
        data["send_stats"] = controller.db.send_stats(task.id)
        data["account_state"] = (
            self._cookie_public(controller.account_state(task.account_id)) if getattr(task, "account_id", "") else None
        )
        dm = controller.permissions_for(task.id)
        if dm is not None:
            data["permissions"] = {
                "fetched": bool(dm.fetched),
                "message": dm.message,
                "guard_level": dm.guard_level,
                "guard_text": dm.guard_text,
                "modes": [{"value": item.value, "name": item.name, "enabled": item.enabled} for item in dm.modes],
                "colors": [{"value": item.value, "name": item.name, "enabled": item.enabled} for item in dm.colors],
            }
        else:
            data["permissions"] = None
        return data

    def _account_public(self, account: Any) -> dict[str, Any]:
        data = account.to_dict()
        data["display_name"] = account.display_name
        data["cookie_state"] = self._cookie_public(self.controller.account_state(account.id))
        return data

    def _settings_public(self) -> dict[str, Any]:
        cfg = self.controller.cfg
        return {
            "save_cookie": cfg.save_cookie,
            "timeout_seconds": cfg.timeout_seconds,
            "history_interval_seconds": cfg.history_interval_seconds,
            "monitor_interval_seconds": cfg.monitor_interval_seconds,
            "record_segment_minutes": cfg.record_segment_minutes,
            "recordings_dir": cfg.recordings_dir,
            "recordings_path": str(cfg.recordings_path),
            "download_dir": str(DOWNLOAD_DIR),
            "export_dir": str(EXPORT_DIR),
            "data_dir": str(DATA_DIR),
            "app_dir": str(APP_DIR),
            "config_path": str(self.controller.config_path),
            "db_path": str(self.controller.db.path),
            "version": __version__,
            "port": self.port,
            "overlay_url": f"/overlay?task=__ACTIVE__",
            "record_qn_labels": {str(k): v for k, v in RECORD_QN_LABELS.items()},
            "source_labels": SOURCE_LABELS,
            "mode_labels": MODE_LABELS,
        }

    def bootstrap(self) -> dict[str, Any]:
        controller = self.controller
        tasks = [self._task_public(task) for task in controller.cfg.tasks]
        accounts = [self._account_public(account) for account in controller.cfg.accounts]
        return {
            "ok": True,
            "version": __version__,
            "now": time.time(),
            "settings": self._settings_public(),
            "active_task_id": controller.cfg.active_task_id,
            "tasks": tasks,
            "accounts": accounts,
            "downloads": controller.public_downloads(),
            "subscriptions": controller.subscriptions(),
            "records": controller.recordings(60),
            "recent_sends": list(controller.recent_sends),
            "logs": self.logs_tail()[-250:],
            "emoticon_room": {task.id: controller.emoticon_state(task.id).room_id for task in controller.cfg.tasks},
        }

    # ---------------------------------------------------------------- API 分发
    def dispatch_api(self, method: str, path: str, query: dict[str, list[str]], body: dict[str, Any]) -> tuple[int, str, Any] | None:
        controller = self.controller

        def ok(payload: dict[str, Any] | None = None) -> tuple[int, str, Any]:
            data = {"ok": True}
            if payload:
                data.update(payload)
            return 200, "json", data

        def fail(message: str, status: int = 400, **extra: Any) -> tuple[int, str, Any]:
            return status, "json", {"ok": False, "error": message, **extra}

        q1 = lambda key, default="": (query.get(key) or [default])[0]

        # ---- 基础
        if method == "GET" and path in ("/api/bootstrap", "/api/state"):
            return ok(self.bootstrap())
        if method == "GET" and path == "/api/logs/download":
            log_path = APP_DIR / "logs" / "biligo.log"
            if not log_path.exists():
                return fail("日志文件不存在", 404)
            return 200, "bytes", (
                log_path.read_bytes(),
                "text/plain; charset=utf-8",
                {"Content-Disposition": "attachment; filename=biligo.log"},
            )
        if method == "POST" and path == "/api/system/shutdown":
            threading.Timer(0.3, self.request_stop).start()
            return ok({"stopping": True})
        if method == "POST" and path == "/api/system/mini":
            if not callable(self.open_mini):
                return fail("当前模式不支持迷你窗口")
            result = self.open_mini()
            return ok({"opened": bool(result)}) if result else fail("无法打开迷你窗口")
        if method == "POST" and path == "/api/system/open":
            target = str(body.get("target") or "")
            explicit = str(body.get("path") or "")
            folder_map = {
                "downloads": DOWNLOAD_DIR,
                "recordings": controller.cfg.recordings_path,
                "data": DATA_DIR,
                "logs": APP_DIR / "logs",
                "exports": EXPORT_DIR,
                "app": APP_DIR,
            }
            target_path: Path | None = None
            if explicit:
                candidate = Path(explicit).expanduser()
                if not candidate.is_absolute():
                    return fail("路径必须是绝对路径")
                target_path = candidate
                if not target_path.exists():
                    # 文件被移动/删除时退回打开所在目录，而不是直接报错
                    parent = target_path.parent
                    if parent.exists() and parent.is_dir():
                        target_path = parent
                    else:
                        return fail("目标路径不存在", 404)
            elif target in folder_map:
                target_path = folder_map[target]
                try:
                    target_path.mkdir(parents=True, exist_ok=True)
                except OSError:
                    pass
            if target_path is None:
                return fail("未知的目录标识", 404)
            if not target_path.exists():
                return fail("目标路径不存在", 404)
            try:
                open_path_with_system(target_path)
            except PermissionError as exc:
                return fail(str(exc), 403, path=str(target_path))
            except Exception as exc:  # noqa: BLE001
                return fail(f"打开失败：{exc}", 500)
            return ok({"path": str(target_path)})

        # ---- 任务
        if method == "POST" and path == "/api/tasks":
            action = str(body.get("action") or "")
            task_id = str(body.get("task_id") or "")
            if action == "add":
                try:
                    task = controller.add_task(
                        None,
                        name=str(body.get("name") or ""),
                        room_id=body.get("room_id"),
                        cookie=str(body.get("cookie") or ""),
                        account_id=str(body.get("account_id") or ""),
                    )
                except ValueError as exc:
                    return fail(str(exc))
                return ok({"task_id": task.id, "task": self._task_public(task)})
            if action == "duplicate":
                source_id = task_id or controller.cfg.active_task_id
                if controller.task(source_id) is None:
                    return fail("任务不存在", 404)
                task = controller.copy_task(source_id)
                if task is None:
                    return fail("任务不存在", 404)
                return ok({"task_id": task.id, "task": self._task_public(task)})
            if action == "delete":
                if not controller.delete_task(task_id):
                    return fail("无法删除任务（至少保留一个）")
                return ok({"active_task_id": controller.cfg.active_task_id})
            if action == "select":
                if not controller.set_active_task(task_id):
                    return fail("任务不存在", 404)
                return ok({"active_task_id": controller.cfg.active_task_id})
            if action == "start_all":
                started, total = controller.start_all()
                return ok({"started": started, "total": total})
            if action == "stop_all":
                controller.stop_all()
                return ok()
            return fail("未知任务操作")

        task_match = re.fullmatch(r"/api/tasks/([^/]+)(?:/(.*))?", path)
        if task_match:
            task_id = task_match.group(1)
            sub = task_match.group(2) or ""
            if controller.task(task_id) is None:
                return fail("任务不存在", 404)
            if method == "PATCH" and not sub:
                patch = body.get("patch")
                if not isinstance(patch, dict):
                    patch = {k: v for k, v in body.items() if k != "task_id"}
                success, errors = controller.update_task(task_id, patch)
                task = controller.task(task_id)
                return ok({"errors": errors, "task": self._task_public(task) if task else None}) if success else (200, "json", {"ok": False, "errors": errors, "task": self._task_public(task) if task else None})
            if method == "POST":
                if sub == "start":
                    success, message = controller.start_task(task_id, restart_novel=bool(body.get("restart_novel")))
                    return ok({"message": message}) if success else fail(message)
                if sub == "stop":
                    controller.stop_task(task_id)
                    return ok()
                if sub == "detect":
                    if not controller.detect_room(task_id):
                        return fail("检测直播间需要先填写 Cookie")
                    return ok()
                if sub == "cookie":
                    if "account_id" in body:
                        success, message = controller.assign_account(task_id, str(body.get("account_id") or ""))
                        return ok() if success else fail(message)
                    if "clear_account" in body and body.get("clear_account"):
                        controller.assign_account(task_id, "")
                    if "cookie" in body:
                        controller.set_cookie(task_id, str(body.get("cookie") or ""), verify=bool(body.get("verify", True)))
                    return ok({"task": self._task_public(controller.task(task_id))})  # type: ignore[arg-type]
                if sub == "cookie/verify":
                    controller.verify_cookie_async(task_id, force=True)
                    return ok()
                if sub == "send":
                    emo = None
                    raw_emo = body.get("emote")
                    if isinstance(raw_emo, dict) and raw_emo.get("unique"):
                        emo = Emoticon(
                            unique=str(raw_emo.get("unique") or ""),
                            name=str(raw_emo.get("name") or ""),
                            emoji=str(raw_emo.get("emoji") or ""),
                            url=str(raw_emo.get("url") or ""),
                            perm=bool(raw_emo.get("perm", True)),
                            combinable=bool(raw_emo.get("combinable", False)),
                        )
                    text = str(body.get("text") or "")
                    if controller.single_pending(task_id):
                        return fail("上一条弹幕还在发送中")
                    started = controller.send_single(task_id, text, emo=emo, target="single")
                    if not started:
                        return fail("发送失败：请检查 Cookie 或内容")
                    return ok({"pending": True})
                if sub == "library/save" and method == "POST":
                    saved = controller.save_library_now(task_id)
                    return ok({"saved": saved})
            if method == "POST" and sub == "library/clone":
                path = controller.clone_task_library(task_id)
                if path is None:
                    return fail("创建独立消息库失败，请检查目录权限", 500)
                task = controller.task(task_id)
                return ok({"path": str(path), "task": self._task_public(task) if task else None})
            if method == "GET" and sub == "library":
                state = controller.library_state(task_id)
                items = []
                for item in state.items:
                    data = item.to_dict()
                    data.update(
                        {
                            "display_text": item.display_text,
                            "usable": item.usable,
                            "is_emoticon": item.is_emoticon,
                        }
                    )
                    items.append(data)
                return ok(
                    {
                        "path": str(state.path or controller.task(task_id).messages_path),
                        "error": state.error,
                        "dirty": state.dirty,
                        "items": items,
                    }
                )
            if method == "POST" and sub == "library":
                raw_items = body.get("items")
                if not isinstance(raw_items, list):
                    return fail("items 必须是数组")
                try:
                    items = parse_message_dicts(raw_items)
                except Exception as exc:  # noqa: BLE001
                    return fail(f"消息格式错误：{exc}")
                controller.set_library_items(task_id, items)
                return ok({"count": len(items)})
            if method == "GET" and sub == "library/export":
                state = controller.library_state(task_id)
                text = json.dumps([item.to_dict() for item in state.items], ensure_ascii=False, indent=2) + "\n"
                return 200, "bytes", (
                    text.encode("utf-8"),
                    "application/json; charset=utf-8",
                    {"Content-Disposition": "attachment; filename=messages.json"},
                )
            if method == "POST" and sub == "emoticons/fetch":
                if not controller.fetch_emoticons(task_id, force=bool(body.get("force"))):
                    return fail("无法拉取表情：请检查 Cookie 或等待当前请求完成")
                return ok()
            if method == "GET" and sub == "emoticons":
                return ok(self._emoticons_public(task_id))
            emo_match = re.fullmatch(r"emoticons/image/(.+)", sub)
            if method == "GET" and emo_match:
                unique = unquote(emo_match.group(1))
                state = controller.emoticon_state(task_id)
                path = state.images.get(unique)
                if not path or not Path(path).is_file():
                    return fail("表情图片不存在", 404)
                suffix = Path(path).suffix.lower()
                ctype = {
                    ".png": "image/png",
                    ".gif": "image/gif",
                    ".jpg": "image/jpeg",
                    ".jpeg": "image/jpeg",
                    ".webp": "image/webp",
                }.get(suffix, "application/octet-stream")
                return 200, "bytes", (Path(path).read_bytes(), ctype, {"Cache-Control": "public, max-age=86400"})
            if method == "POST" and sub == "emoticons/add":
                unique = str(body.get("unique") or "")
                state = controller.emoticon_state(task_id)
                target_emo = None
                for pkg in state.packages:
                    for emo in pkg.emoticons:
                        if emo.unique == unique:
                            target_emo = emo
                            break
                    if target_emo:
                        break
                if target_emo is None:
                    return fail("表情不存在，请先拉取表情列表", 404)
                success, message = controller.add_emoticon_to_library(task_id, target_emo)
                return ok({"message": message}) if success else fail(message)
            if method == "POST" and sub == "emoticons/export":
                pkg_id = int(body.get("pkg_id") or 0)
                state = controller.emoticon_state(task_id)
                target_pkg = next((pkg for pkg in state.packages if pkg.pkg_id == pkg_id), None)
                if target_pkg is None:
                    return fail("表情包不存在", 404)
                success, message, folder = controller.save_emoticon_package(task_id, target_pkg)
                return ok({"message": message, "folder": str(folder) if folder else ""}) if success else fail(message)
            # 直播实时弹幕
            if method == "POST" and sub == "history/start":
                interval = body.get("interval")
                if not controller.start_history(task_id, interval=float(interval) if interval else None):
                    return fail("实时弹幕需要当前任务的 Cookie")
                return ok()
            if method == "POST" and sub == "history/stop":
                controller.stop_history()
                return ok()
            if method == "POST" and sub == "history/clear":
                controller.clear_history()
                return ok()
            if method == "GET" and sub == "history":
                task = controller.task(task_id)
                if controller.history_task_id != task_id:
                    controller.switch_history_task(task_id)
                items = []
                for item in controller.history_items[-300:]:
                    items.append(
                        {
                            "uid": item.uid,
                            "nickname": item.nickname,
                            "text": item.text,
                            "timeline": item.timeline,
                            "dm_type": item.dm_type,
                            "is_admin": item.is_admin,
                        }
                    )
                return ok(
                    {
                        "task_id": task_id,
                        "room_id": task.room_id if task else 0,
                        "status": controller.history_status,
                        "live": controller.history_live,
                        "items": items,
                    }
                )
            if method == "POST" and sub == "history/repeat":
                item = body.get("item") or {}
                dm = HistoryDanmaku(
                    uid=str(item.get("uid") or ""),
                    nickname=str(item.get("nickname") or ""),
                    text=str(item.get("text") or ""),
                    timeline=str(item.get("timeline") or ""),
                    dm_type=int(item.get("dm_type") or 0),
                    is_admin=bool(item.get("is_admin")),
                )
                started = controller.repeat_history(dm)
                return ok() if started else fail("无法复读该弹幕")
            # 弹幕工坊
            if method == "POST" and sub == "collect/start":
                success, result = controller.start_collect(task_id)
                return ok({"collector": result}) if success else fail(str(result))
            if method == "POST" and sub == "collect/stop":
                success, result = controller.stop_collect(task_id)
                return ok({"collector": result}) if success else fail(str(result))
            if method == "GET" and sub == "workshop":
                stats = controller.workshop_stats(task_id)
                if stats is None:
                    return fail("任务不存在", 404)
                return ok({"stats": stats})
            if method == "GET" and sub == "workshop/danmaku":
                limit = int(q1("limit", "80") or 80)
                search = q1("search", "")
                rows = controller.workshop_rows(task_id, limit=limit, search=search)
                return ok({"items": rows})
            if method == "GET" and sub == "workshop/export":
                fmt = q1("format", "csv")
                filename, data, ctype = controller.workshop_export(task_id, fmt)
                return 200, "bytes", (
                    data,
                    ctype,
                    {"Content-Disposition": f"attachment; filename={filename}"},
                )
            if method == "POST" and sub == "workshop/clear":
                removed = controller.clear_workshop(task_id)
                return ok({"removed": removed})
            if method == "POST" and sub == "workshop/to_library":
                texts = body.get("texts")
                if not isinstance(texts, list):
                    return fail("texts 必须是数组")
                added = controller.workshop_top_to_library(task_id, [str(x) for x in texts])
                return ok({"added": added})
            # 录制
            if method == "POST" and sub == "record/start":
                success, result = controller.start_recording(task_id, auto=False)
                if success:
                    return ok({"record": result.to_public()})
                return fail(str(result))
            if method == "POST" and sub == "record/stop":
                active = controller.recorder.active_for_task(task_id)
                if active is None:
                    return fail("当前任务没有正在进行的录制")
                controller.stop_recording(active.id)
                return ok()
            if method == "POST" and sub == "record/auto":
                controller.update_task(task_id, {"auto_record": bool(body.get("enabled"))})
                return ok({"task": self._task_public(controller.task(task_id))})  # type: ignore[arg-type]

        # ---- 文件浏览 / 小说信息
        if method == "GET" and path == "/api/fs/list":
            raw_path = q1("path", "").strip()
            kind = q1("kind", "")
            if not raw_path or raw_path == "__roots__":
                roots = []
                seen_roots: set[str] = set()

                def add_root(label: str, folder: Path) -> None:
                    try:
                        if folder.exists() and folder.is_dir():
                            text = str(folder)
                            if text not in seen_roots:
                                seen_roots.add(text)
                                roots.append({"name": label, "path": text})
                    except OSError:
                        return

                if os.name == "nt":
                    for letter in string.ascii_uppercase:
                        drive = Path(f"{letter}:\\")
                        try:
                            if drive.exists():
                                add_root(f"{letter}: 盘", drive)
                        except OSError:
                            continue
                home = Path.home()
                add_root("用户目录", home)
                add_root("桌面", home / "Desktop")
                add_root("文档", home / "Documents")
                add_root("下载", home / "Downloads")
                add_root("应用目录", APP_DIR)
                add_root("下载目录", DOWNLOAD_DIR)
                add_root("录播目录", controller.cfg.recordings_path)
                return ok({"path": "", "parent": None, "roots": roots, "dirs": [], "files": []})
            target = Path(raw_path).expanduser()
            try:
                target = target.resolve()
            except OSError as exc:
                return fail(f"路径无效：{exc}")
            if target.is_file():
                target = target.parent
            if not target.is_dir():
                return fail("目录不存在", 404)
            dirs: list[dict[str, Any]] = []
            files: list[dict[str, Any]] = []
            try:
                children = sorted(target.iterdir(), key=lambda item: (not item.is_dir(), item.name.lower()))
            except PermissionError:
                return fail("没有权限访问该目录（Windows 拒绝访问），请换一个目录或直接输入可访问的路径", 403)
            except OSError as exc:
                return fail(f"无法读取目录：{exc}", 400)
            for child in children[:400]:
                try:
                    if child.is_dir():
                        if child.name.startswith(".") or child.name in (
                            "$RECYCLE.BIN",
                            "System Volume Information",
                            "Documents and Settings",
                            "Config.Msi",
                        ):
                            continue
                        dirs.append({"name": child.name, "path": str(child)})
                    elif child.is_file():
                        if kind == "novel" and child.suffix.lower() not in (".txt", ".md"):
                            continue
                        if kind == "json" and child.suffix.lower() != ".json":
                            continue
                        files.append({"name": child.name, "path": str(child), "size": child.stat().st_size})
                except OSError:
                    continue
            parent = str(target.parent) if target.parent != target else None
            return ok({"path": str(target), "parent": parent, "roots": [], "dirs": dirs, "files": files})

        task_extra = re.fullmatch(r"/api/tasks/([^/]+)/novel", path)
        if method == "GET" and task_extra:
            info = controller.novel_info(task_extra.group(1))
            return ok({"novel": info}) if info is not None else fail("任务不存在", 404)

        # ---- 任务列表级操作
        if method == "GET" and path == "/api/tasks":
            return ok({"tasks": [self._task_public(task) for task in controller.cfg.tasks]})

        # ---- 二维码登录
        if method == "POST" and path == "/api/qr/generate":
            try:
                key, url = controller.qr_generate()
                return ok({"key": key, "url": url})
            except BilibiliError as exc:
                return fail(f"获取二维码失败：{exc}")
        if method == "POST" and path == "/api/qr/poll":
            key = str(body.get("key") or "")
            if not key:
                return fail("缺少二维码 key")
            status = controller.qr_poll(key)
            payload: dict[str, Any] = {"state": status.state, "message": status.message, "code": status.code}
            if status.state == "success" and status.cookie:
                try:
                    account = controller.apply_qr_cookie(
                        status.cookie,
                        task_id=str(body.get("task_id") or ""),
                        account_id=str(body.get("account_id") or ""),
                        name=str(body.get("name") or ""),
                    )
                    payload["account"] = self._account_public(account)
                except ValueError as exc:
                    payload["state"] = "error"
                    payload["message"] = str(exc)
            return ok(payload)

        # ---- 账号库
        if method == "GET" and path == "/api/accounts":
            return ok({"accounts": [self._account_public(acc) for acc in controller.cfg.accounts]})
        if method == "POST" and path == "/api/accounts":
            account = controller.add_account(str(body.get("name") or ""), str(body.get("cookie") or ""))
            return ok({"account": self._account_public(account)})
        account_match = re.fullmatch(r"/api/accounts/([^/]+)(?:/(.*))?", path)
        if account_match:
            account_id = account_match.group(1)
            sub = account_match.group(2) or ""
            if controller.account(account_id) is None:
                return fail("账号不存在", 404)
            if method == "PATCH" and not sub:
                patch = {k: v for k, v in body.items() if k in ("name", "cookie")}
                success, message = controller.update_account(account_id, patch)
                account = controller.account(account_id)
                return ok({"account": self._account_public(account)}) if success else fail(message)
            if method == "DELETE" and not sub:
                controller.delete_account(account_id)
                return ok()
            if method == "POST" and sub == "verify":
                controller.verify_account_async(account_id, force=True)
                return ok()

        # ---- 设置
        if method == "PATCH" and path == "/api/settings":
            patch = body.get("patch") if isinstance(body.get("patch"), dict) else body
            errors: dict[str, str] = {}
            if "save_cookie" in patch:
                controller.set_save_cookie(bool(patch.get("save_cookie")))
            rest = {k: v for k, v in patch.items() if k != "save_cookie"}
            success, errors = controller.update_settings(rest)
            return (200, "json", {"ok": success, "errors": errors, "settings": self._settings_public()})

        # ---- 直播录制列表/详情
        if method == "GET" and path == "/api/records":
            return ok({"records": controller.recordings(int(q1("limit", "80") or 80))})
        rec_stop = re.fullmatch(r"/api/records/([^/]+)/stop", path)
        if method == "POST" and rec_stop:
            rec_id = rec_stop.group(1)
            if not controller.stop_recording(rec_id):
                return fail("录制不存在或已停止", 404)
            return ok()
        rec_export = re.fullmatch(r"/api/records/([^/]+)/export", path)
        if rec_export:
            rec_id = rec_export.group(1)
            if method == "GET":
                return ok({"job": controller.exporter.status(rec_id)})
            if method == "POST":
                try:
                    job = controller.exporter.start(rec_id)
                except ValueError as exc:
                    return fail(str(exc), 400)
                return ok({"job": job})
            if method == "DELETE":
                return ok({"cancelled": controller.exporter.cancel(rec_id)})
            return fail("不支持的请求方法", 405)
        rec_export_file = re.fullmatch(r"/api/records/([^/]+)/export/(?:file|download)", path)
        if method in ("GET", "HEAD") and rec_export_file:
            job = controller.exporter.status(rec_export_file.group(1))
            if not job or job.get("status") != "done" or not job.get("output"):
                return fail("还没有导出完成的弹幕视频", 404)
            output = Path(str(job["output"])).resolve()
            try:
                output.relative_to(EXPORT_DIR.resolve())
            except ValueError:
                return fail("导出路径无效", 403)
            if not output.is_file():
                return fail("导出文件已不存在", 404)
            return 200, "download", (output, str(job.get("output_name") or output.name))
        rec_detail = re.fullmatch(r"/api/records/([^/]+)", path)
        if method == "GET" and rec_detail:
            detail = controller.record_detail(rec_detail.group(1))
            return ok({"record": detail}) if detail else fail("录制不存在", 404)

        # ---- 视频解析/下载
        if method == "POST" and path == "/api/video/parse":
            url = str(body.get("url") or "").strip()
            if not url:
                return fail("请输入视频链接、BV 号或合集链接")
            try:
                payload = controller.parse_video(url)
            except (ValueError, BilibiliError) as exc:
                return fail(str(exc))
            return ok(payload)
        if method == "POST" and path == "/api/downloads":
            payload = body.get("payload")
            if not isinstance(payload, dict):
                url = str(body.get("url") or "").strip()
                if not url:
                    return fail("缺少视频信息或链接")
                try:
                    payload = controller.parse_video(url)
                except (ValueError, BilibiliError) as exc:
                    return fail(str(exc))
            quality = str(body.get("quality") or "best")
            pages = body.get("pages") if isinstance(body.get("pages"), list) else None
            if pages:
                try:
                    pages = [int(x) for x in pages]
                except (TypeError, ValueError):
                    pages = None
            try:
                jobs = controller.start_download_from_parse(
                    payload,
                    quality=quality,
                    pages=pages,
                    out_dir=body.get("out_dir") or None,
                    account_id=str(body.get("account_id") or ""),
                )
            except (ValueError, BilibiliError) as exc:
                return fail(str(exc))
            return ok({"jobs": [job.to_public() for job in jobs]})
        if method == "GET" and path == "/api/downloads":
            return ok({"downloads": controller.public_downloads()})
        dl_match = re.fullmatch(r"/api/downloads/([^/]+)(?:/(cancel))?", path)
        if dl_match:
            download_id, action = dl_match.group(1), dl_match.group(2)
            if method == "POST" and action == "cancel":
                controller.cancel_video_download(download_id)
                return ok()
            if method == "DELETE" and not action:
                if not controller.remove_video_download(download_id):
                    return fail("任务正在下载中，无法移除")
                return ok()

        # ---- 追更订阅
        if method == "GET" and path == "/api/subscriptions":
            return ok({"subscriptions": controller.subscriptions()})
        if method == "POST" and path == "/api/subscriptions":
            payload = dict(body)
            if "url" in payload and "kind" not in payload:
                try:
                    parsed_info = controller.parse_video(str(payload.get("url") or ""))
                except (ValueError, BilibiliError) as exc:
                    return fail(str(exc))
                if parsed_info.get("kind") == "season":
                    season = parsed_info.get("season") or {}
                    payload.update(
                        {
                            "kind": "season",
                            "mid": season.get("mid"),
                            "season_id": season.get("season_id"),
                        }
                    )
                else:
                    video = parsed_info.get("video") or {}
                    payload.update({"kind": "multi", "bvid": video.get("bvid")})
            try:
                sub = controller.add_subscription(payload)
            except (ValueError, BilibiliError) as exc:
                return fail(str(exc))
            return ok({"subscription": sub})
        if method == "POST" and path == "/api/subscriptions/check_all":
            results = controller.check_all_subscriptions(force=True)
            return ok({"results": results})
        sub_match = re.fullmatch(r"/api/subscriptions/([^/]+)(?:/(.*))?", path)
        if sub_match:
            sub_id, sub = sub_match.group(1), sub_match.group(2) or ""
            if controller.db.get_subscription(sub_id) is None:
                return fail("订阅不存在", 404)
            if method == "DELETE" and not sub:
                controller.remove_subscription(sub_id)
                return ok()
            if method == "POST" and sub == "check":
                return ok({"result": controller.check_subscription(sub_id)})
            if method == "POST" and sub == "toggle":
                controller.set_subscription_enabled(sub_id, bool(body.get("enabled")))
                return ok()

        return None

    def _emoticons_public(self, task_id: str) -> dict[str, Any]:
        state = self.controller.emoticon_state(task_id)
        packages = []
        for pkg in state.packages:
            emotes = []
            for emo in pkg.emoticons:
                data = asdict(emo)
                has_image = emo.unique in state.images and Path(state.images[emo.unique]).is_file()
                data["has_image"] = has_image
                data["image_url"] = (
                    f"/api/tasks/{task_id}/emoticons/image/{quote(emo.unique, safe='')}" if has_image else ""
                )
                emotes.append(data)
            packages.append(
                {
                    "pkg_id": pkg.pkg_id,
                    "name": pkg.name,
                    "perm": pkg.perm,
                    "pkg_type": pkg.pkg_type,
                    "emoticons": emotes,
                }
            )
        return {
            "task_id": task_id,
            "loading": state.loading,
            "loaded": state.loaded,
            "room_id": state.room_id,
            "status": state.status,
            "packages": packages,
        }


def create_server(controller: Any, **kwargs: Any) -> AppServer:
    return AppServer(controller, **kwargs)
