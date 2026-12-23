"""BiliGo 入口。

    runtime\\python.exe main.py          打开图形界面
    runtime\\python.exe main.py --cli    不开界面，命令行后台发送，Ctrl+C 停止
"""

from __future__ import annotations

import argparse
import logging
import os
import queue
import sys
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from biligo.config import APP_DIR, ensure_runtime_dirs  # noqa: E402
from biligo.logbus import LOG_QUEUE, QueueLogHandler  # noqa: E402

log = logging.getLogger("biligo")


def setup_logging(gui: bool) -> None:
    """文件日志始终开启；界面模式再挂一个投递到 GUI 的 handler。"""
    ensure_runtime_dirs()
    root = logging.getLogger()
    if getattr(root, "_biligo_configured", False):
        return
    root.setLevel(logging.DEBUG)
    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")

    log_dir = APP_DIR / "logs"
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            log_dir / "biligo.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8"
        )
        file_handler.setLevel(logging.INFO)
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)
    except OSError:
        pass

    if gui:
        ui_handler = QueueLogHandler(LOG_QUEUE)
        ui_handler.setLevel(logging.INFO)
        ui_handler.setFormatter(logging.Formatter("%(message)s"))
        root.addHandler(ui_handler)
    elif sys.stdout is not None:
        console = logging.StreamHandler(sys.stdout)
        console.setLevel(logging.INFO)
        console.setFormatter(formatter)
        root.addHandler(console)
    root._biligo_configured = True  # type: ignore[attr-defined]


def run_gui() -> int:
    try:
        from PySide6.QtCore import QTimer
        from PySide6.QtGui import QIcon
        from PySide6.QtWidgets import QApplication
    except ImportError as exc:
        print("无法加载 PySide6 图形界面：", exc)
        print("请确认使用项目内置的 runtime/ 运行，或重新安装 BiliGo。")
        return 1
    try:
        from biligo.ui import theme
        from biligo.ui.app import MainWindow
    except ImportError as exc:
        print("无法加载界面模块：", exc)
        return 1

    app = QApplication([sys.argv[0]])
    app.setApplicationName("BiliGo")
    app.setApplicationDisplayName("BiliGo")
    app.setOrganizationName("BiliGo")
    app.setStyle("Fusion")
    app.setFont(theme.make_font(10))
    app.setWindowIcon(QIcon(theme.app_logo(64)))
    app.setStyleSheet(theme.QSS)
    window = MainWindow()
    window.show()

    if os.environ.get("BILI_SEND_SMOKE") == "1":
        shot = os.environ.get("BILI_SEND_SMOKE_SHOT", "")
        try:
            page_index = int(os.environ.get("BILI_SEND_SMOKE_PAGE", "0") or 0)
        except ValueError:
            page_index = 0
        if 0 <= page_index < len(window.pages):
            window._switch_page(page_index)  # noqa: SLF001
        if os.environ.get("BILI_SEND_SMOKE_LIVE") == "1":
            QTimer.singleShot(700, window.live_page.play_stream)
        smoke_download_id = ""
        smoke_download_url = os.environ.get("BILI_SEND_SMOKE_DOWNLOAD_URL", "")
        if smoke_download_url:
            def start_smoke_download() -> None:
                nonlocal smoke_download_id
                try:
                    window._switch_page(5)  # noqa: SLF001
                    smoke_download_id = window.controller.start_video_download(
                        smoke_download_url,
                        os.environ.get("BILI_SEND_SMOKE_DOWNLOAD_QUALITY", "audio"),
                        os.environ.get("BILI_SEND_SMOKE_DOWNLOAD_DIR", "") or None,
                    )
                except Exception as exc:  # noqa: BLE001
                    log.warning("烟测下载启动失败：%s", exc)

            QTimer.singleShot(700, start_smoke_download)
        try:
            delay_ms = int(os.environ.get("BILI_SEND_SMOKE_DELAY", "1600"))
        except ValueError:
            delay_ms = 1600

        def finish() -> None:
            if shot:
                try:
                    window.grab().save(shot)
                except Exception:  # noqa: BLE001
                    pass
            result_path = os.environ.get("BILI_SEND_SMOKE_RESULT", "")
            if result_path:
                try:
                    import json

                    lp = window.live_page
                    payload = {
                        "page": window.stack.currentIndex(),
                        "live_playing": bool(lp._playing),
                        "player_state": str(lp.player.playbackState()),
                        "media_status": str(lp.player.mediaStatus()),
                        "has_video": bool(lp.player.hasVideo()),
                        "error": lp.player.errorString(),
                        "executable": sys.executable,
                        "frozen": bool(getattr(sys, "frozen", False)),
                    }
                    if smoke_download_id:
                        download = window.controller.downloads.get(smoke_download_id)
                        if download is not None:
                            payload["download"] = {
                                "status": download.status,
                                "progress": download.progress,
                                "title": download.title,
                                "filename": download.filename,
                                "error": download.error,
                            }
                    Path(result_path).write_text(
                        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
                    )
                except Exception:  # noqa: BLE001
                    pass
            app.quit()

        QTimer.singleShot(delay_ms, finish)
    return app.exec()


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
        print("config.json 里还没有 Cookie：请先打开图形界面填写，或使用扫码登录。")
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


def _ensure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if stream is None:
            continue
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="BiliGo · B 站直播弹幕与视频下载工作台")
    parser.add_argument("--cli", action="store_true", help="不打开界面，直接在命令行运行当前任务")
    parser.add_argument("--version", action="store_true", help="显示版本号")
    args = parser.parse_args(argv)

    from biligo import __version__

    _ensure_utf8_stdio()
    if args.version:
        print(f"BiliGo {__version__}")
        return 0
    setup_logging(gui=not args.cli)
    log.info("BiliGo %s 启动，模式：%s", __version__, "命令行" if args.cli else "图形界面")
    if args.cli:
        return run_cli()
    return run_gui()


if __name__ == "__main__":
    try:
        import multiprocessing

        multiprocessing.freeze_support()
    except Exception:  # noqa: BLE001
        pass
    sys.exit(main())
