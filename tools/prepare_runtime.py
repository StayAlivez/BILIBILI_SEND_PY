"""生成项目根目录 runtime/：固定 Python 3.15.2 + 全部内置依赖 + ffmpeg。

用法：
    py -3.15 tools/prepare_runtime.py
    py -3.15 tools/prepare_runtime.py --force --proxy http://127.0.0.1:7897

生成结果（runtime/ 不提交 git，可由本脚本随时重建）：
    runtime/python.exe              嵌入式 Python 3.15.2
    runtime/Lib/site-packages/      PySide6 / yt-dlp / qrcode / PyInstaller 等
    runtime/ffmpeg.exe              内置 ffmpeg（视频合并、音频转码）
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUNTIME = ROOT / "runtime"
CACHE = ROOT / ".cache"
WHEELS = CACHE / "wheels"
REQUIREMENTS = ROOT / "tools" / "requirements-runtime.txt"
PY_VERSION = "3.15.2"
EMBED_URL = f"https://www.python.org/ftp/python/{PY_VERSION}/python-{PY_VERSION}-embed-amd64.zip"
EMBED_ZIP = CACHE / f"python-{PY_VERSION}-embed-amd64.zip"


def run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
    print("$", " ".join(str(part) for part in cmd))
    return subprocess.run(cmd, text=True, **kwargs)


def download(url: str, dest: Path, proxy: str | None) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 1_000_000:
        print(f"已存在：{dest.name}")
        return dest
    handlers = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    opener = urllib.request.build_opener(*handlers)
    print(f"下载 {url}")
    tmp = dest.with_suffix(dest.suffix + ".part")
    with opener.open(url, timeout=180) as response, open(tmp, "wb") as handle:
        while chunk := response.read(1 << 20):
            handle.write(chunk)
    tmp.replace(dest)
    print(f"完成：{dest.name}（{dest.stat().st_size / 1024 / 1024:.1f} MB）")
    return dest


def full_python() -> str:
    """用于下载 wheel / 解压；优先当前 3.15，找不到就用 py 启动器。"""
    if sys.version_info[:2] == (3, 15):
        return sys.executable
    candidate = shutil.which("py")
    if candidate:
        result = subprocess.run([candidate, "-3.15", "-c", "import sys;print(sys.executable)"], capture_output=True, text=True)
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    raise SystemExit("需要本机安装 Python 3.15（用于准备 runtime 的引导工具）")


def prepare_base(force: bool, proxy: str | None = None) -> None:
    if force and RUNTIME.exists():
        # 只清理构建生成的 runtime，避免误删其它目录
        shutil.rmtree(RUNTIME)
    EMBED_ZIP_PATH = download(EMBED_URL, EMBED_ZIP, proxy=proxy)
    if not (RUNTIME / "python.exe").exists():
        if RUNTIME.exists():
            shutil.rmtree(RUNTIME)
        RUNTIME.mkdir(parents=True)
        with zipfile.ZipFile(EMBED_ZIP_PATH) as archive:
            archive.extractall(RUNTIME)
        pth = RUNTIME / "python315._pth"
        pth.write_text("python315.zip\n.\nLib\\site-packages\nimport site\n", encoding="utf-8")
        print(f"已展开嵌入式 Python {PY_VERSION} -> {RUNTIME}")
    (RUNTIME / "Lib" / "site-packages").mkdir(parents=True, exist_ok=True)


def download_wheels(proxy: str | None, python: str, refresh: bool) -> list[Path]:
    WHEELS.mkdir(parents=True, exist_ok=True)
    if refresh:
        for wheel in WHEELS.glob("*.whl"):
            wheel.unlink()
    cmd = [
        python, "-m", "pip", "download",
        "--only-binary=:all:",
        "--dest", str(WHEELS),
        "-r", str(REQUIREMENTS),
    ]
    if proxy:
        cmd += ["--proxy", proxy]
    result = run(cmd, capture_output=True)
    if result.returncode != 0:
        # 如果已经下载齐全，允许离线继续
        existing = list(WHEELS.glob("*.whl"))
        if len(existing) < 10:
            print(result.stdout)
            print(result.stderr)
            raise SystemExit("下载依赖 wheel 失败，请检查网络或使用 --proxy")
    return sorted(WHEELS.glob("*.whl"))


def extract_wheels(python: str) -> None:
    site = RUNTIME / "Lib" / "site-packages"
    wheels = sorted(WHEELS.glob("*.whl"))
    # 顺序无关：wheels 包共享 PySide6/ 目录时采用合并解压，不删除已有文件
    for wheel in wheels:
        if wheel.name.lower().startswith("imageio_ffmpeg"):
            continue
        with zipfile.ZipFile(wheel) as archive:
            archive.extractall(site)
        print("  安装", wheel.name)
    ffmpeg_wheels = list(WHEELS.glob("imageio_ffmpeg-*.whl"))
    if not ffmpeg_wheels:
        raise SystemExit("缺少 imageio-ffmpeg wheel，无法提供内置 ffmpeg")
    target = RUNTIME / "ffmpeg.exe"
    with zipfile.ZipFile(ffmpeg_wheels[0]) as archive:
        exe_names = [name for name in archive.namelist() if name.endswith(".exe")]
        if not exe_names:
            raise SystemExit("imageio-ffmpeg 中没有 ffmpeg.exe")
        target.write_bytes(archive.read(exe_names[0]))
    print(f"  内置 ffmpeg -> {target.name}（{target.stat().st_size / 1024 / 1024:.1f} MB）")


def verify() -> None:
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    check = run(
        [
            str(RUNTIME / "python.exe"), "-c",
            "import sys; print('Python', sys.version.split()[0]);"
            "from PySide6 import QtCore, QtWidgets, QtMultimedia, QtMultimediaWidgets;"
            "import qrcode, yt_dlp, PyInstaller;"
            "print('PySide6', QtCore.qVersion(), '| QtMultimedia OK');"
            "print('yt-dlp', yt_dlp.version.__version__, '| PyInstaller', PyInstaller.__version__);"
            "print('qrcode OK')",
        ],
        capture_output=True,
        env=env,
    )
    if check.returncode != 0:
        print(check.stdout)
        print(check.stderr)
        raise SystemExit("runtime 自检失败")
    print(check.stdout.strip())
    ff = run([str(RUNTIME / "ffmpeg.exe"), "-version"], capture_output=True)
    if ff.returncode != 0:
        raise SystemExit("ffmpeg 自检失败")
    print("ffmpeg:", ff.stdout.splitlines()[0] if ff.stdout else "OK")


def main() -> int:
    parser = argparse.ArgumentParser(description="准备 BiliGo 内置 Python 3.15.2 runtime")
    parser.add_argument("--force", action="store_true", help="删除并重新生成 runtime/")
    parser.add_argument("--refresh", action="store_true", help="重新下载全部 wheel")
    parser.add_argument("--proxy", help="下载代理，例如 http://127.0.0.1:7897")
    parser.add_argument("--skip-download", action="store_true", help="跳过下载，直接用 .cache/wheels")
    args = parser.parse_args()
    python = full_python()
    prepare_base(args.force, args.proxy)
    if not args.skip_download:
        download_wheels(args.proxy, python, args.refresh)
    extract_wheels(python)
    verify()
    size = sum(p.stat().st_size for p in RUNTIME.rglob("*") if p.is_file()) / 1024 / 1024
    print(f"runtime 就绪：{RUNTIME}（{size:.1f} MB）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
