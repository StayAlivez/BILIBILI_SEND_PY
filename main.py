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
import webbrowser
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


def _wait_until(check, timeout: float, proc=None) -> bool:
    """在超时前轮询 check()；proc 退出时提前结束。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if check():
                return True
        except Exception:  # noqa: BLE001
            pass
        try:
            if proc is not None and proc.poll() is not None:
                return bool(check())
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.25)
    try:
        return bool(check())
    except Exception:  # noqa: BLE001
        return False


def run_web(args: argparse.Namespace) -> int:
    from biligo import __version__
    from biligo.controller import AppController
    from biligo.launcher import cleanup_stale_profiles, close_process_tree, launch_window
    from biligo.server import AppServer

    # 上次实例遗留的 Edge 临时配置目录在后台回收，不阻塞启动
    threading.Thread(target=cleanup_stale_profiles, name="stale-profile-cleanup", daemon=True).start()
    controller = AppController()
    controller.start_services()
    window_procs: list = []
    web_only = bool(args.web_only) or os.environ.get("BILIGO_NO_BROWSER") == "1"

    def open_mini() -> bool:
        server = server_ref.get("server")
        if server is None:
            return False
        token = uuid.uuid4().hex[:10]
        mini_url = f"{server.url}/?mini=1&w={token}"
        proc = launch_window(mini_url, mini=True)
        if proc is None:
            log.warning("无法启动迷你窗口（未找到浏览器），改用默认浏览器打开")
            try:
                webbrowser.open(mini_url)
            except Exception:  # noqa: BLE001
                pass
            return False
        window_procs.append(proc)

        def watch(proc, token: str) -> None:
            if _wait_until(lambda: server.mini_token_seen(token), 11.0, proc):
                return
            log.warning("迷你窗口未在预期时间内加载页面，使用全新配置目录重试…")
            close_process_tree(proc)
            if proc in window_procs:
                window_procs.remove(proc)
            retry = launch_window(mini_url, mini=True)
            if retry is not None:
                window_procs.append(retry)
                if _wait_until(lambda: server.mini_token_seen(token), 11.0, retry):
                    return
                log.warning("迷你窗口重试仍未加载，改用默认浏览器打开")
                close_process_tree(retry)
                if retry in window_procs:
                    window_procs.remove(retry)
            try:
                webbrowser.open(mini_url)
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=watch, args=(proc, token), name="mini-watch", daemon=True).start()
        return True

    server_ref: dict = {}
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
        port = server.start()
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
        proc = launch_window(url, mini=False)
        if proc is None:
            log.warning("未找到可用的 Edge / Chromium，已回退到默认浏览器")
            try:
                webbrowser.open(url)
            except Exception:  # noqa: BLE001
                pass
            return
        window_procs.append(proc)

        def watch(proc) -> None:
            if _wait_until(lambda: server.has_client, 12.0, proc):
                return
            log.warning("主窗口未在预期时间内加载页面，使用全新配置目录重新打开…")
            close_process_tree(proc)
            if proc in window_procs:
                window_procs.remove(proc)
            retry = launch_window(url, mini=False)
            if retry is not None:
                window_procs.append(retry)
                if _wait_until(lambda: server.has_client, 12.0, retry):
                    return
                log.warning("重新打开主窗口仍未加载，改用默认浏览器打开：%s", url)
                close_process_tree(retry)
                if retry in window_procs:
                    window_procs.remove(retry)
            try:
                webbrowser.open(url)
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=watch, args=(proc,), name="main-watch", daemon=True).start()

    if not web_only:
        open_main()

    try:
        server.wait()
    except KeyboardInterrupt:
        log.info("收到中断信号，正在退出…")
    finally:
        log.info("正在关闭 BiliGo…")
        started = time.time()
        server.close()
        log.info("本地服务已停止（%.2fs）", time.time() - started)
        for proc in list(window_procs):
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
