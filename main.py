"""BiliGo 入口。

    runtime\\python.exe main.py              启动本地服务并打开桌面应用窗口
    runtime\\python.exe main.py --web-only   只开本地 Web 服务（终端打印地址）
    runtime\\python.exe main.py --port 17310 指定端口
    runtime\\python.exe main.py --cli        命令行后台发送当前任务，Ctrl+C 停止
"""

from __future__ import annotations

import argparse
import logging
import os
import queue
import sys
import threading
import time
import uuid
from logging.handlers import RotatingFileHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from biligo.config import APP_DIR, ensure_runtime_dirs  # noqa: E402

log = logging.getLogger("biligo")


def setup_logging(console: bool = False) -> None:
    """文件日志始终开启；Web 模式的界面日志由本地服务挂载 SSE handler。"""
    ensure_runtime_dirs()
    root = logging.getLogger()
    if getattr(root, "_biligo_configured", False):
        return
    root.setLevel(logging.INFO)
    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")

    log_dir = APP_DIR / "logs"
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            log_dir / "biligo.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"
        )
        file_handler.setLevel(logging.INFO)
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)
    except OSError:
        pass

    if console and sys.stdout is not None:
        stream = logging.StreamHandler(sys.stdout)
        stream.setLevel(logging.INFO)
        stream.setFormatter(formatter)
        root.addHandler(stream)
    root._biligo_configured = True  # type: ignore[attr-defined]


def run_cli() -> int:
    from biligo.client import BilibiliClient
    from biligo.config import SOURCE_NOVEL, SOURCE_REPEAT, SOURCE_POOL, load_config, resolve_path, save_config
    from biligo.messages import MessageFileError, MessagePool, load_messages
    from biligo.novel import NovelError, load_book
    from biligo.runner import DanmakuRunner
    from biligo.sources import NovelSource, PoolSource, RepeatSource

    cfg = load_config()
    task = cfg.active_task
    if not task.cookie:
        print("config.json 里还没有 Cookie：请先打开界面填写，或使用扫码登录。")
        return 2

    try:
        if task.source == SOURCE_REPEAT:
            source = RepeatSource(task.interval_seconds)
            summary = f"复读机（统计窗口 {task.interval_seconds:g} 秒）"
        elif task.source == SOURCE_NOVEL:
            if not task.novel_path:
                print("当前任务使用说书人模式，但还没有选择小说文件。")
                return 2
            book = load_book(resolve_path(task.novel_path), task.novel_chunk_size)
            source = NovelSource(book, task.novel_index)
            summary = source.progress_text()
        else:
            items = load_messages(task.messages_path)
            pool = MessagePool(items, mode=task.mode, avoid_repeat=task.avoid_repeat)
            source = PoolSource(pool)
            summary = f"{len(pool)} 条可用弹幕"
    except (MessageFileError, NovelError, ValueError) as exc:
        print(f"内容读取失败：{exc}")
        return 2

    events: "queue.Queue[dict]" = queue.Queue()
    client = BilibiliClient(task.cookie, timeout=cfg.timeout_seconds)
    runner = DanmakuRunner(task, source, events, client)
    runner.start()
    print(
        f"正在启动：任务 {task.display_name}，房间 {task.room_id}，间隔 {task.interval_seconds:g} 秒，"
        f"{summary}。按 Ctrl+C 停止。"
    )
    try:
        while runner.running:
            time.sleep(0.2)
    except KeyboardInterrupt:
        print("\n正在停止…")
        runner.stop()
    runner.join(5.0)
    if task.source == SOURCE_NOVEL and isinstance(source, NovelSource):
        task.novel_index = source.index
        try:
            save_config(cfg)
        except OSError as exc:
            print(f"保存说书进度失败：{exc}")
    return 1 if runner.last_error else 0


def _wait_until(check, timeout: float, stop_event: threading.Event | None = None) -> bool:
    """在超时前轮询 check()。

    注意：不要因为 Edge 启动进程提前退出（把窗口交棒给新进程）就判失败，
    Edge 的启动进程经常秒退，真正的窗口进程仍在加载页面；这里始终等满超时。
    """
    deadline = time.time() + timeout
    while True:
        if stop_event is not None and stop_event.is_set():
            return False
        try:
            if check():
                return True
        except Exception:  # noqa: BLE001
            pass
        if time.time() >= deadline:
            return False
        time.sleep(0.25)


def _probe_biligo(port: int, timeout: float = 1.0) -> dict | None:
    """探测指定端口上是否已有正在运行的 BiliGo 本地服务（绕过系统代理）。"""
    import json
    import urllib.request

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}/api/health", timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if isinstance(data, dict) and data.get("ok") and data.get("app") == "BiliGo":
            return data
    except Exception:  # noqa: BLE001
        pass
    # 兼容没有 /api/health 的旧版本（4.0.2 及以前）：用 bootstrap 识别
    try:
        with opener.open(f"http://127.0.0.1:{port}/api/bootstrap", timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if isinstance(data, dict) and data.get("ok") and data.get("version") and isinstance(data.get("settings"), dict):
            return {
                "ok": True,
                "app": "BiliGo",
                "version": str(data.get("version")),
                "pid": None,
                "port": port,
            }
    except Exception:  # noqa: BLE001
        pass
    return None


def _shutdown_biligo(port: int) -> bool:
    """请旧版本 BiliGo 实例优雅退出并等待端口释放。"""
    import urllib.request

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/system/shutdown",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        opener.open(req, timeout=1.5).read()
    except Exception:  # noqa: BLE001
        pass
    deadline = time.time() + 6.0
    while time.time() < deadline:
        if _probe_biligo(port, timeout=0.4) is None:
            return True
        time.sleep(0.25)
    return False


def run_web(args: argparse.Namespace) -> int:
    from biligo import __version__
    from biligo.controller import AppController
    from biligo.launcher import cleanup_stale_profiles, close_process_tree, launch_window, open_external
    from biligo.server import AppServer

    web_only = bool(args.web_only) or os.environ.get("BILIGO_NO_BROWSER") == "1"
    preferred_port = args.port or 17310
    if not web_only:
        existing = _probe_biligo(preferred_port)
        if existing is not None:
            existing_version = str(existing.get("version") or "")
            existing_url = f"http://127.0.0.1:{preferred_port}"
            if existing_version == __version__:
                # 旧窗口关掉了但旧服务还活着：直接复用它并开个新窗口，不必再起第二个进程
                log.info("检测到已运行的 BiliGo v%s（PID %s），复用本地服务：%s",
                         existing_version or "?", existing.get("pid", "?"), existing_url)
                proc = launch_window(existing_url, mini=False, slot=preferred_port, reuse=True)
                if proc is None:
                    open_external(existing_url)
                print(f"已复用运行中的 BiliGo：{existing_url}", flush=True)
                return 0
            # 版本不同：先让旧进程退出，避免新旧版本同时占端口/写同一份配置
            log.info("发现旧版本 BiliGo v%s（PID %s），先关闭再启动 v%s",
                     existing_version or "?", existing.get("pid", "?"), __version__)
            _shutdown_biligo(preferred_port)

    # 上次实例遗留的临时 Edge 配置目录在后台回收，不阻塞启动
    threading.Thread(target=cleanup_stale_profiles, name="stale-profile-cleanup", daemon=True).start()
    controller = AppController()
    controller.start_services()
    window_procs: list = []
    windows_lock = threading.Lock()
    stop_watchers = threading.Event()
    # 固定配置目录正常 1~3 秒即可加载；超时后先用全新临时目录兜底重试，再回退默认浏览器
    WINDOW_WAIT_SECONDS = 18.0

    def track(proc) -> None:
        with windows_lock:
            window_procs.append(proc)

    def untrack(proc) -> None:
        with windows_lock:
            if proc in window_procs:
                window_procs.remove(proc)

    def fallback_browser(target_url: str, why: str) -> bool:
        log.warning("%s，改用系统浏览器窗口打开：%s", why, target_url)
        return open_external(target_url)

    server_ref: dict = {}

    def open_mini() -> bool:
        server = server_ref.get("server")
        if server is None:
            return False
        token = uuid.uuid4().hex[:10]
        mini_url = f"{server.url}/?mini=1&w={token}"
        proc = launch_window(mini_url, mini=True, slot=server.port)
        if proc is None:
            log.warning("无法启动迷你窗口（未找到浏览器）")
            fallback_browser(mini_url, "无法启动迷你窗口")
            return False
        track(proc)

        def watch(proc, token: str) -> None:
            if _wait_until(lambda: server.mini_token_seen(token), WINDOW_WAIT_SECONDS, stop_watchers):
                return
            if stop_watchers.is_set():
                return
            log.warning("迷你窗口未在预期时间内加载页面，使用全新临时配置目录重试…")
            close_process_tree(proc)
            untrack(proc)
            if stop_watchers.is_set():
                return
            retry = launch_window(mini_url, mini=True, fresh=True)
            if retry is not None:
                track(retry)
                if _wait_until(lambda: server.mini_token_seen(token), WINDOW_WAIT_SECONDS, stop_watchers):
                    return
                if stop_watchers.is_set():
                    return
                close_process_tree(retry)
                untrack(retry)
            fallback_browser(mini_url, "迷你窗口重试仍未加载")

        threading.Thread(target=watch, args=(proc, token), name="mini-watch", daemon=True).start()
        return True

    auto_exit = not web_only
    server = AppServer(
        controller,
        preferred_port=args.port or 17310,
        port=args.port if args.explicit_port else None,
        auto_exit=auto_exit,
        open_mini=open_mini,
    )
    server_ref["server"] = server
    try:
        server.start()
    except Exception as exc:  # noqa: BLE001
        log.error("启动本地服务失败：%s", exc)
        try:
            controller.shutdown()
        except Exception:  # noqa: BLE001
            pass
        print(f"启动本地服务失败：{exc}")
        return 1

    url = server.url
    log.info("BiliGo %s 已启动：%s（Python %s）", __version__, url, sys.version.split()[0])
    print(f"BiliGo {__version__} 已启动：{url}", flush=True)

    def open_main() -> None:
        proc = launch_window(url, mini=False, slot=server.port)
        if proc is None:
            fallback_browser(url, "未找到可用的 Edge / Chromium")
            return
        track(proc)

        def watch(proc) -> None:
            if _wait_until(lambda: server.has_client, WINDOW_WAIT_SECONDS, stop_watchers):
                return
            if stop_watchers.is_set():
                return
            log.warning("主窗口未在预期时间内加载页面，使用全新临时配置目录重新打开…")
            close_process_tree(proc)
            untrack(proc)
            if stop_watchers.is_set():
                return
            retry = launch_window(url, mini=False, fresh=True)
            if retry is not None:
                track(retry)
                if _wait_until(lambda: server.has_client, WINDOW_WAIT_SECONDS, stop_watchers):
                    return
                if stop_watchers.is_set():
                    return
                close_process_tree(retry)
                untrack(retry)
            fallback_browser(url, "重新打开主窗口仍未加载")

        threading.Thread(target=watch, args=(proc,), name="main-watch", daemon=True).start()

    if not web_only:
        open_main()

    try:
        server.wait()
    except KeyboardInterrupt:
        log.info("收到中断信号，正在退出…")
    finally:
        # 先通知看门狗线程停止，避免退出过程中它们又拉起新窗口/默认浏览器
        stop_watchers.set()
        log.info("正在关闭 BiliGo…")
        started = time.time()
        server.close()
        log.info("本地服务已停止（%.2fs）", time.time() - started)
        with windows_lock:
            procs = list(window_procs)
            window_procs.clear()
        for proc in procs:
            close_process_tree(proc)
        log.info("窗口进程已清理（%.2fs）", time.time() - started)
        try:
            controller.shutdown()
        except Exception:  # noqa: BLE001
            log.exception("关闭核心服务异常")
        log.info("BiliGo 已退出（%.2fs）", time.time() - started)
    return 0

def _ensure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if stream is None:
            continue
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="BiliGo · B 站直播助手 / 录播工作台")
    parser.add_argument("--cli", action="store_true", help="不打开界面，直接在命令行运行当前任务")
    parser.add_argument("--web-only", action="store_true", help="只启动本地 Web 服务，不打开桌面窗口")
    parser.add_argument("--port", type=int, default=None, help="指定本地服务端口（默认 17310 起自动选择）")
    parser.add_argument("--version", action="store_true", help="显示版本号")
    args = parser.parse_args(argv)
    args.explicit_port = args.port is not None

    from biligo import __version__

    _ensure_utf8_stdio()
    if args.version:
        print(f"BiliGo {__version__}")
        return 0
    if args.cli:
        setup_logging(console=True)
        log.info("BiliGo %s 启动，模式：命令行", __version__)
        return run_cli()
    console = args.web_only or os.environ.get("BILIGO_LOG_CONSOLE") == "1"
    setup_logging(console=console)
    return run_web(args)


if __name__ == "__main__":
    try:
        import multiprocessing

        multiprocessing.freeze_support()
    except Exception:  # noqa: BLE001
        pass
    sys.exit(main())
