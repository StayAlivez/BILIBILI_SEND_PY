"""用系统自带 Microsoft Edge 的 --app 应用窗口模式承载 BiliGo 前端。

不引入 Qt / WebView 封装库：界面资源全部在本地 HTTP 服务上，
Edge 只负责渲染，变成无地址栏、带独立配置目录的桌面窗口。
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path

from .config import APP_DIR

log = logging.getLogger(__name__)


def find_edge() -> str | None:
    """查找系统中的 Microsoft Edge 可执行文件。"""
    env = os.environ.get("BILIGO_BROWSER")
    candidates: list[Path] = []
    if env:
        candidates.append(Path(env))
    if os.name == "nt":
        roots = [
            os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
            os.environ.get("ProgramFiles", r"C:\Program Files"),
            os.environ.get("LOCALAPPDATA", ""),
        ]
        for root in roots:
            if not root:
                continue
            candidates.append(Path(root) / "Microsoft" / "Edge" / "Application" / "msedge.exe")
        candidates.append(Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"))
        candidates.append(Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"))
    for command in ("msedge", "microsoft-edge", "google-chrome", "chromium", "chromium-browser"):
        found = shutil.which(command)
        if found:
            candidates.append(Path(found))
    if sys.platform == "darwin":
        candidates.append(Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"))
    for candidate in candidates:
        try:
            if candidate.is_file():
                return str(candidate)
        except OSError:
            continue
    return None


def _profile_dir(mini: bool) -> Path:
    folder = APP_DIR / "cache" / ("edge-profile-mini" if mini else "edge-profile")
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def launch_window(url: str, *, mini: bool = False) -> subprocess.Popen[bytes] | None:
    """打开 Edge app 窗口；返回进程句柄（找不到 Edge 时返回 None）。"""
    edge = find_edge()
    if not edge:
        return None
    size = "480,310" if mini else "1480,940"
    position = "1180,680" if mini else "120,60"
    cmd = [
        edge,
        f"--app={url}",
        f"--user-data-dir={_profile_dir(mini)}",
        f"--window-size={size}",
        f"--window-position={position}",
        "--no-first-run",
        "--no-default-browser-check",
        "--hide-crash-restore-bubble",
        "--autoplay-policy=no-user-gesture-required",
        "--disable-features=Translate,msEdgeSplitScreen,msEdgeWorkspaces",
    ]
    debug_port = os.environ.get("BILIGO_EDGE_DEBUG_PORT", "").strip()
    if debug_port.isdigit():
        cmd.append(f"--remote-debugging-port={debug_port}")
    creationflags = 0
    if os.name == "nt":
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
        )
        log.info("已启动 Edge 应用窗口（%s）：%s", "迷你窗" if mini else "主窗口", url)
        return proc
    except OSError as exc:
        log.warning("启动 Edge 失败：%s", exc)
        return None


def close_process_tree(proc: subprocess.Popen[bytes] | None) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is not None:
            return
    except Exception:  # noqa: BLE001
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True,
                timeout=10,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception:  # noqa: BLE001
            try:
                proc.terminate()
            except Exception:  # noqa: BLE001
                pass
    else:
        try:
            proc.terminate()
        except Exception:  # noqa: BLE001
            pass
