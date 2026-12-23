"""用内置 Python 运行时 + PyInstaller 打包免安装 BiliGo（onedir + zip）。

用法：
    runtime\\python.exe tools/build_exe.py

输出：
    dist/BiliGo/BiliGo.exe                 免安装目录，双击即用（内置 Python / PySide6 / ffmpeg / yt-dlp）
    dist/BiliGo_v3.0.0_win64.zip           整个目录的压缩包，解压后双击 BiliGo.exe
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUNTIME = ROOT / "runtime"
DIST = ROOT / "dist"


def read_version() -> str:
    text = (ROOT / "biligo" / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r'__version__\s*=\s*"([^"]+)"', text)
    return match.group(1) if match else "0.0.0"


def dir_size(path: Path) -> int:
    return sum(item.stat().st_size for item in path.rglob("*") if item.is_file())


def main() -> int:
    parser = argparse.ArgumentParser(description="构建免安装 BiliGo 目录与发布 zip")
    parser.add_argument("--name", default="BiliGo")
    parser.add_argument("--console", action="store_true", help="保留控制台窗口（调试用）")
    parser.add_argument("--no-clean", action="store_true")
    args = parser.parse_args()

    python = RUNTIME / "python.exe"
    if not python.exists():
        raise SystemExit("找不到 runtime/python.exe，请先运行：py -3.15 tools/prepare_runtime.py")
    ffmpeg = RUNTIME / "ffmpeg.exe"
    if not ffmpeg.exists():
        raise SystemExit("runtime 中缺少 ffmpeg.exe，请重新运行 prepare_runtime.py")
    icon = ROOT / "assets" / "biligo.ico"
    if not icon.exists():
        raise SystemExit("缺少 assets/biligo.ico")

    stamp = time.strftime("%Y%m%d-%H%M%S")
    BUILD = ROOT / ".build" / f"pyinstaller-{stamp}"
    BUILD.mkdir(parents=True, exist_ok=True)
    DIST.mkdir(parents=True, exist_ok=True)
    # 已存在的同名输出先挪走，避免 Windows 文件锁导致 PyInstaller 清理失败
    app_dir = DIST / args.name
    archive = DIST / f"{args.name}_v{read_version()}_win64.zip"
    if app_dir.exists() or archive.exists():
        stash = ROOT / ".build" / "old_output" / stamp
        stash.mkdir(parents=True, exist_ok=True)
        for item in (app_dir, archive):
            if item.exists():
                try:
                    item.rename(stash / item.name)
                except OSError as exc:
                    raise SystemExit(f"无法移动旧构建产物 {item}：{exc}")

    version = read_version()
    cmd = [
        str(python), "-m", "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--windowed" if not args.console else "--console",
        "--name", args.name,
        "--icon", str(icon),
        "--distpath", str(DIST),
        "--workpath", str(BUILD / "work"),
        "--specpath", str(BUILD),
        "--add-data", f"{ROOT / 'messages'};messages",
        "--add-binary", f"{ffmpeg};.",
        "--collect-all", "yt_dlp",
        "--collect-all", "yt_dlp_ejs",
        "--hidden-import", "qrcode",
        "--hidden-import", "PySide6.QtMultimedia",
        "--hidden-import", "PySide6.QtMultimediaWidgets",
        # 明显用不到的大型 Qt 模块，减小体积
        "--exclude-module", "PySide6.QtWebEngineCore",
        "--exclude-module", "PySide6.QtWebEngineWidgets",
        "--exclude-module", "PySide6.QtWebEngineQuick",
        "--exclude-module", "PySide6.Qt3DCore",
        "--exclude-module", "PySide6.Qt3DRender",
        "--exclude-module", "PySide6.QtCharts",
        "--exclude-module", "PySide6.QtDataVisualization",
        "--exclude-module", "PySide6.QtGraphs",
        "--exclude-module", "PySide6.QtQuick",
        "--exclude-module", "PySide6.QtQml",
        "--exclude-module", "PySide6.QtBluetooth",
        "--exclude-module", "PySide6.QtNfc",
        "--exclude-module", "PySide6.QtLocation",
        "--exclude-module", "PySide6.QtPositioning",
        "--exclude-module", "PySide6.QtSql",
        "--exclude-module", "PySide6.QtTest",
        "--exclude-module", "PySide6.QtPdf",
        "--exclude-module", "PySide6.QtPdfWidgets",
        str(ROOT / "main.py"),
    ]
    print(f"构建 BiliGo v{version}（{sys.version.split()[0]} / runtime {python}）")
    started = time.time()
    result = subprocess.run(cmd, cwd=ROOT)
    if result.returncode != 0:
        raise SystemExit(f"PyInstaller 构建失败（exit {result.returncode}）")
    app_dir = DIST / args.name
    exe = app_dir / f"{args.name}.exe"
    if not exe.exists():
        raise SystemExit(f"构建结束但没有找到 {exe}")
    readme = app_dir / "使用说明.txt"
    readme.write_text(
        f"BiliGo v{version}（Windows x64 免安装版）\n"
        "========================================\n\n"
        "1. 把整个 BiliGo 文件夹解压到任意位置（路径可以有空格和中文）。\n"
        "2. 双击 BiliGo.exe 直接使用，已内置 Python 3.15.2 / PySide6 / ffmpeg / yt-dlp。\n"
        "3. 配置 config.json、日志 logs/、下载 downloads/ 会生成在 BiliGo.exe 同目录。\n"
        "4. 不要删除 _internal 文件夹；不要单独移动 BiliGo.exe。\n\n"
        "注意：本工具仅供个人学习使用，Cookie 会明文保存在本机 config.json。\n",
        encoding="utf-8-sig",
    )
    if archive.exists():
        archive.unlink()
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for path in sorted(app_dir.rglob("*")):
            if path.is_file():
                zf.write(path, path.relative_to(DIST))
    print(f"程序目录：{app_dir}（{dir_size(app_dir) / 1024 / 1024:.1f} MB）")
    print(f"可执行文件：{exe}（{exe.stat().st_size / 1024 / 1024:.1f} MB）")
    print(f"发布压缩包：{archive}（{archive.stat().st_size / 1024 / 1024:.1f} MB，耗时 {time.time() - started:.0f} 秒）")
    print(f"构建目录：{BUILD}（{dir_size(BUILD) / 1024 / 1024:.1f} MB）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
