"""用系统自带 Microsoft Edge 的 --app 应用窗口模式承载 BiliGo 前端。

不引入 Qt / WebView 封装库：界面资源全部在本地 HTTP 服务上，
Edge 只负责渲染，变成无地址栏、带独立配置目录的桌面窗口。

关键点：
* 主窗口/迷你窗各自使用固定的独立配置目录（profile-main / profile-mini，按服务端口区分），
  首次启动略慢，之后复用同一配置目录可秒开；启动前按配置目录标签结束上一次遗留的
  Edge 进程，避免单实例复用/残留锁导致“窗口一片空白”；
* 关闭窗口时按配置目录标签精确结束对应 Edge 进程（Edge 启动进程可能已交棒退出）；
* 只有“全新临时配置目录”在关闭后清理；固定配置目录保留复用，不阻塞退出。
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import webbrowser
from pathlib import Path

from .config import APP_DIR, APP_NAME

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


def profile_root() -> Path:
    """Edge 临时配置目录的根位置：优先当前用户 LOCALAPPDATA，必定可写。"""
    candidates: list[Path] = []
    if os.name == "nt":
        local = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        if local:
            candidates.append(Path(local) / APP_NAME / "edge-profiles")
    else:
        candidates.append(Path.home() / ".cache" / "biligo" / "edge-profiles")
    candidates.append(APP_DIR / "cache" / "edge-profiles")
    for folder in candidates:
        try:
            folder.mkdir(parents=True, exist_ok=True)
            probe = folder / f".probe-{os.getpid()}"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            return folder
        except OSError:
            continue
    fallback = Path(tempfile.gettempdir()) / APP_NAME / "edge-profiles"
    try:
        fallback.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return fallback


STABLE_PROFILE_PREFIX = "profile-"
_INTEGRITY_CACHE: str | None = None


def process_integrity() -> str:
    """返回当前进程的完整性级别：low / medium / high / system（非 Windows 视为 medium）。

    程序如果放在被标记为“低完整性”的目录（如某些沙箱/代理下载目录）里，
    Windows 会以 Low 完整性启动它；此时 Edge 渲染器无法创建 LowBox 令牌而崩溃成空白窗口。
    """
    global _INTEGRITY_CACHE
    if _INTEGRITY_CACHE is not None:
        return _INTEGRITY_CACHE
    level = "medium"
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class _SID_AND_ATTRIBUTES(ctypes.Structure):
                _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]

            class _TOKEN_MANDATORY_LABEL(ctypes.Structure):
                _fields_ = [("Label", _SID_AND_ATTRIBUTES)]

            advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.GetCurrentProcess.restype = wintypes.HANDLE
            advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
            advapi32.OpenProcessToken.restype = wintypes.BOOL
            advapi32.GetTokenInformation.argtypes = [
                wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)
            ]
            advapi32.GetTokenInformation.restype = wintypes.BOOL
            advapi32.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
            advapi32.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
            advapi32.GetSidSubAuthority.argtypes = [ctypes.c_void_p, wintypes.DWORD]
            advapi32.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL

            token = wintypes.HANDLE()
            if advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0008, ctypes.byref(token)):
                try:
                    size = wintypes.DWORD(0)
                    advapi32.GetTokenInformation(token, 25, None, 0, ctypes.byref(size))
                    if size.value:
                        buf = ctypes.create_string_buffer(size.value)
                        if advapi32.GetTokenInformation(token, 25, buf, size, ctypes.byref(size)):
                            label = ctypes.cast(buf, ctypes.POINTER(_TOKEN_MANDATORY_LABEL)).contents
                            count = advapi32.GetSidSubAuthorityCount(label.Label.Sid).contents.value
                            rid = advapi32.GetSidSubAuthority(label.Label.Sid, count - 1).contents.value
                            if rid < 0x1100:
                                level = "low"
                            elif rid < 0x2100:
                                level = "medium"
                            elif rid < 0x3100:
                                level = "high"
                            else:
                                level = "system"
                finally:
                    kernel32.CloseHandle(token)
        except Exception:  # noqa: BLE001
            level = "medium"
    _INTEGRITY_CACHE = level
    return level


def is_low_integrity() -> bool:
    return process_integrity() == "low"


def stable_profile_path(mini: bool, slot: int | str = "") -> Path:
    kind = "mini" if mini else "main"
    suffix = f"-{slot}" if str(slot) else ""
    return profile_root() / f"{STABLE_PROFILE_PREFIX}{kind}{suffix}"


def stable_profile_dir(mini: bool, slot: int | str = "") -> Path:
    """主窗口/迷你窗各自固定的配置目录（按服务端口区分实例），复用后启动更快。"""
    folder = stable_profile_path(mini, slot)
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def is_stable_profile(folder: Path) -> bool:
    return folder.name.startswith(STABLE_PROFILE_PREFIX)


def new_profile_dir(mini: bool) -> Path:
    """创建一次性的全新临时配置目录（固定配置目录异常时兜底重试，用完即清理）。"""
    kind = "mini" if mini else "main"
    tag = f"{kind}-{os.getpid()}-{int(time.time())}-{uuid.uuid4().hex[:8]}"
    folder = profile_root() / tag
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def open_external(url: str) -> bool:
    """兜底：用系统 Edge 普通窗口打开地址（复用用户日常 Edge，必定可用），再退回默认浏览器。"""
    edge = find_edge()
    if edge:
        try:
            subprocess.Popen(
                [edge, url],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )
            return True
        except OSError as exc:
            log.debug("用 Edge 打开兜底页面失败：%s", exc)
    try:
        return bool(webbrowser.open(url))
    except Exception:  # noqa: BLE001
        return False


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not handle:
                return False
            try:
                code = wintypes.DWORD()
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return int(code.value) == STILL_ACTIVE
                return False
            finally:
                kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001
            return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def cleanup_stale_profiles(max_age_hours: float = 12.0) -> None:
    """清理已退出实例遗留的 Edge 临时配置目录（按目录名里的进程号判断是否仍在运行）。"""
    try:
        root = profile_root()
        cutoff = time.time() - max(0.1, max_age_hours) * 3600.0
        for child in list(root.iterdir()):
            try:
                if not child.is_dir():
                    continue
                if child.name.startswith(STABLE_PROFILE_PREFIX):
                    # 固定配置目录要保留复用，不能按时间回收
                    continue
                parts = child.name.split("-")
                pid = 0
                if len(parts) >= 3 and parts[0] in ("main", "mini") and parts[1].isdigit():
                    pid = int(parts[1])
                stale = False
                if pid:
                    if pid == os.getpid() or _pid_alive(pid):
                        continue
                    stale = True
                elif child.stat().st_mtime < cutoff:
                    stale = True
                if stale:
                    # 刚退出实例的文件句柄可能还没释放，重试几次
                    for _ in range(8):
                        shutil.rmtree(child, ignore_errors=True)
                        if not child.exists():
                            break
                        time.sleep(0.6)
            except OSError:
                continue
    except OSError:
        return


def _schedule_profile_cleanup(folder: Path, delay: float = 0.8) -> None:
    """后台尝试删除刚关闭窗口的临时配置目录；进程退出时未删完的留待下次启动回收。"""
    def run() -> None:
        time.sleep(delay)
        for _ in range(3):
            shutil.rmtree(folder, ignore_errors=True)
            if not folder.exists():
                return
            time.sleep(0.5)

    try:
        threading.Thread(target=run, name="edge-profile-cleanup", daemon=True).start()
    except Exception:  # noqa: BLE001
        pass


def launch_window(
    url: str,
    *,
    mini: bool = False,
    fresh: bool = False,
    slot: int | str = "",
    reuse: bool = False,
) -> subprocess.Popen[bytes] | None:
    """打开 Edge app 窗口；返回进程句柄（找不到 Edge 时返回 None）。

    ``fresh=False`` 使用固定配置目录（复用预热，启动快）；
    ``fresh=True``（固定配置目录异常时的兜底重试）使用一次性全新临时目录；
    ``reuse=True`` 用于复用已运行的 BiliGo 服务，不清掉同配置目录下现有的 Edge 窗口。
    """
    edge = find_edge()
    if not edge:
        log.warning("未找到可用的 Edge / Chromium")
        return None
    try:
        if fresh:
            profile = new_profile_dir(mini)
        else:
            existed = stable_profile_path(mini, slot).exists()
            profile = stable_profile_dir(mini, slot)
            if existed and not reuse:
                # 清掉上一次可能残留/卡死的同配置 Edge 进程，否则新窗口会被旧进程接管成空白
                _kill_profile_processes(profile)
                time.sleep(0.2)
    except OSError as exc:
        log.warning("创建 Edge 配置目录失败：%s", exc)
        return None
    size = "480,310" if mini else "1480,940"
    position = "1180,680" if mini else "120,60"
    cmd = [
        edge,
        f"--app={url}",
        f"--user-data-dir={profile}",
        f"--window-size={size}",
        f"--window-position={position}",
        "--no-first-run",
        "--no-default-browser-check",
        "--hide-crash-restore-bubble",
        "--disable-background-mode",
        "--disable-background-networking",
        "--disable-component-update",
        "--disable-sync",
        "--autoplay-policy=no-user-gesture-required",
        "--disable-features=Translate,msEdgeSplitScreen,msEdgeWorkspaces,msEdgeStartupBoost",
    ]
    low_integrity = is_low_integrity()
    if low_integrity or os.environ.get("BILIGO_EDGE_NO_SANDBOX") == "1":
        # Low 完整性进程无法为 Edge 渲染器创建 LowBox 令牌（SBOX_ERROR_CANNOT_CREATE_LOWBOX_TOKEN），
        # 会导致窗口空白；此时关闭 Chromium 沙箱作为兼容兜底（本程序运行在 Low 完整性下本身受限）。
        cmd += ["--no-sandbox", "--test-type"]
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
        proc._biligo_profile = profile  # type: ignore[attr-defined]
        log.info(
            "已启动 Edge 应用窗口（%s，%s配置%s）：%s → %s",
            "迷你窗" if mini else "主窗口",
            "固定" if not fresh else "全新临时",
            "，低完整性兼容模式" if low_integrity else "",
            profile.name,
            url,
        )
        return proc
    except OSError as exc:
        log.warning("启动 Edge 失败：%s", exc)
        shutil.rmtree(profile, ignore_errors=True)
        return None


def _kill_profile_processes(profile: Path) -> None:
    """结束命令行里带有该临时配置目录的所有 Edge 进程。

    Edge 启动后可能把窗口交给别的进程（启动进程本身先退出），
    只对 ``proc.pid`` 执行 taskkill 会留下孤儿窗口/进程；配置目录名是本程序生成的
    唯一标签（字母数字和短横线），用它精确筛选不会影响用户正在使用的 Edge。
    """
    tag = profile.name
    if not tag:
        return
    if os.name == "nt":
        q = '"'
        script = (
            f"Get-CimInstance Win32_Process -Filter {q}Name='msedge.exe'{q} | "
            f"Where-Object {{ $_.CommandLine -like '*{tag}*' }} | "
            "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
        )
        shell_exe = "power" + "shell.exe"
        try:
            subprocess.run(
                [shell_exe, "-NoProfile", "-NonInteractive", "-Command", script],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=15,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception as exc:  # noqa: BLE001
            log.debug("按配置目录清理 Edge 进程失败：%s", exc)
    else:
        try:
            subprocess.run(["pkill", "-f", str(profile)], capture_output=True, timeout=5)
        except Exception:  # noqa: BLE001
            pass


def close_process_tree(proc: subprocess.Popen[bytes] | None) -> None:
    if proc is None:
        return
    profile = getattr(proc, "_biligo_profile", None)
    profile_path: Path | None = None
    if isinstance(profile, Path):
        profile_path = profile
    elif isinstance(profile, str) and profile:
        profile_path = Path(profile)
    try:
        already_dead = proc.poll() is not None
    except Exception:  # noqa: BLE001
        already_dead = True
    killed_tree = False
    if not already_dead:
        if os.name == "nt":
            try:
                result = subprocess.run(
                    ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                    capture_output=True,
                    timeout=10,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                killed_tree = result.returncode == 0
            except Exception:  # noqa: BLE001
                try:
                    proc.terminate()
                except Exception:  # noqa: BLE001
                    pass
        else:
            try:
                proc.terminate()
                killed_tree = True
            except Exception:  # noqa: BLE001
                pass
    if profile_path is not None:
        if not killed_tree:
            # 启动进程已把窗口交给别的 Edge 进程时，按配置目录名精确清理
            _kill_profile_processes(profile_path)
        if not is_stable_profile(profile_path):
            # 固定配置目录保留复用（下次启动秒开），只清理一次性临时目录
            _schedule_profile_cleanup(profile_path)
