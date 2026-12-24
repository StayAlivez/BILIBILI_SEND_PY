"""生成项目根目录 runtime/：固定 Python 3.15.2 + PyInstaller 构建工具 + ffmpeg。

BiliGo 4.0 本体只使用 Python 标准库，因此 runtime 里不再需要 PySide6 / yt-dlp /
qrcode 等运行时依赖，仅保留打包工具和内置 ffmpeg。

用法：
    py -3.15 tools/prepare_runtime.py
    py -3.15 tools/prepare_runtime.py --force --proxy http://127.0.0.1:7897

生成结果（runtime/ 不提交 git，可由本脚本随时重建）：
    runtime/python.exe             嵌入式 Python 3.15.2
    runtime/Lib/site-packages/     PyInstaller（仅构建时使用）
    runtime/ffmpeg.exe             内置 ffmpeg（录播、视频合并、MP3 转码）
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
        result = subprocess.run(
            [candidate, "-3.15", "-c", "import sys;print(sys.executable)"],
            capture_output=True,
            text=True,
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    raise SystemExit("需要本机安装 Python 3.15（用于准备 runtime 的引导工具）")


def prepare_base(force: bool, proxy: str | None = None) -> None:
    if force and RUNTIME.exists():
        print(f"清理旧运行时：{RUNTIME}")
        shutil.rmtree(RUNTIME)
    embed_zip = download(EMBED_URL, EMBED_ZIP, proxy=proxy)
    if not (RUNTIME / "python.exe").exists():
        if RUNTIME.exists():
            shutil.rmtree(RUNTIME)
        RUNTIME.mkdir(parents=True)
        with zipfile.ZipFile(embed_zip) as archive:
            archive.extractall(RUNTIME)
        pth = RUNTIME / "python315._pth"
        pth.write_text("python315.zip\n.\nLib\\site-packages\nimport site\n", encoding="utf-8")
        print(f"已展开嵌入式 Python {PY_VERSION} -> {RUNTIME}")
    (RUNTIME / "Lib" / "site-packages").mkdir(parents=True, exist_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="准备 BiliGo 最小内置 Python 3.15.2 runtime")
    parser.add_argument("--force", action="store_true", help="删除并重新生成 runtime/")
    parser.add_argument("--refresh", action="store_true", help="重新下载全部 wheel")
    parser.add_argument("--proxy", help="下载代理，例如 http://127.0.0.1:7897")
    parser.add_argument("--skip-download", action="store_true", help="跳过下载，直接用 .cache/wheels")
    args = parser.parse_args()
    python = full_python()
    prepare_base(args.force, args.proxy)
    WHEELS.mkdir(parents=True, exist_ok=True)
    if not args.skip_download:
        if args.refresh:
            for wheel in WHEELS.glob("*.whl"):
                wheel.unlink()
        cmd = [
            python, "-m", "pip", "download",
            "--only-binary=:all:",
            "--dest", str(WHEELS),
            "-r", str(REQUIREMENTS),
        ]
        if args.proxy:
            cmd += ["--proxy", args.proxy]
        result = run(cmd, capture_output=True)
        if result.returncode != 0:
            print(result.stdout)
            print(result.stderr)
            raise SystemExit("下载打包依赖失败，请检查网络或使用 --proxy")
    site = RUNTIME / "Lib" / "site-packages"
    installed = 0
    for wheel in sorted(WHEELS.glob("*.whl")):
        if wheel.name.lower().startswith("imageio_ffmpeg"):
            continue
        # 只安装 requirements-runtime.txt 需要的包，忽略缓存里历史遗留的 PySide6/yt-dlp 等
        with zipfile.ZipFile(wheel) as archive:
            archive.extractall(site)
        installed += 1
        print("  安装", wheel.name)
    ffmpeg_wheels = sorted(WHEELS.glob("imageio_ffmpeg-*.whl"))
    if not ffmpeg_wheels:
        raise SystemExit("缺少 imageio-ffmpeg wheel，无法提供内置 ffmpeg")
    target = RUNTIME / "ffmpeg.exe"
    with zipfile.ZipFile(ffmpeg_wheels[-1]) as archive:
        exe_names = [name for name in archive.namelist() if name.endswith(".exe")]
        if not exe_names:
            raise SystemExit("imageio-ffmpeg 中没有 ffmpeg.exe")
        target.write_bytes(archive.read(exe_names[0]))
    print(f"  内置 ffmpeg -> {target.name}（{target.stat().st_size / 1024 / 1024:.1f} MB）")

    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    check = run(
        [
            str(RUNTIME / "python.exe"), "-c",
            "import sys, sqlite3, ssl, zlib, urllib.request, zipfile, PyInstaller;"
            "print('Python', sys.version.split()[0]);"
            "print('stdlib OK | PyInstaller', PyInstaller.__version__)",
        ],
        capture_output=True,
        env=env,
    )
    if check.returncode != 0:
        print(check.stdout)
        print(check.stderr)
        raise SystemExit("runtime 自检失败")
    print(check.stdout.strip())
    ff = run([str(target), "-version"], capture_output=True)
    if ff.returncode != 0:
        raise SystemExit("ffmpeg 自检失败")
    print("ffmpeg:", ff.stdout.splitlines()[0] if ff.stdout else "OK")
    size = sum(p.stat().st_size for p in RUNTIME.rglob("*") if p.is_file()) / 1024 / 1024
    print(f"runtime 就绪：{RUNTIME}（{size:.1f} MB，安装 {installed} 个 wheel）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
