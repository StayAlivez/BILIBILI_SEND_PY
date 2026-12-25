"""用内置 Python 运行时 + PyInstaller 打包免安装 BiliGo 4（onedir + zip）。

用法：
    runtime\\python.exe tools/build_exe.py

输出：
    dist/BiliGo/BiliGo.exe                 免安装目录，双击即用（内置 Python / ffmpeg，零第三方运行库）
    dist/BiliGo_v4.0.4_win64.zip           整个目录的压缩包，解压后双击 BiliGo.exe
"""

from __future__ import annotations

import argparse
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
    web_dir = ROOT / "biligo" / "web"
    if not (web_dir / "index.html").exists():
        raise SystemExit("缺少前端资源 biligo/web/index.html")

    version = read_version()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    BUILD = ROOT / ".build" / f"pyinstaller-{stamp}"
    BUILD.mkdir(parents=True, exist_ok=True)
    # 打包内置默认消息库时使用 git HEAD 版本，避免把本机未提交的 messages/weighted.json 修改带进发布包
    messages_bundle = BUILD / "messages_bundle"
    shutil.copytree(ROOT / "messages", messages_bundle)
    try:
        head = subprocess.run(
            ["git", "show", "HEAD:messages/weighted.json"],
            cwd=ROOT, capture_output=True, timeout=15,
        )
        if head.returncode == 0 and head.stdout.strip():
            (messages_bundle / "weighted.json").write_bytes(head.stdout)
            print("内置默认消息库使用 git HEAD 版本（不打包本地未提交改动）")
    except Exception as exc:  # noqa: BLE001
        print(f"读取 git HEAD 消息库失败，使用本地文件：{exc}")
    DIST.mkdir(parents=True, exist_ok=True)
    app_dir = DIST / args.name
    archive = DIST / f"{args.name}_v{version}_win64.zip"
    # 已存在的同名输出先挪走，避免 Windows 文件锁导致 PyInstaller 清理失败；
    # 如果旧目录正被资源管理器/其他程序占用无法改名，则改到临时输出目录构建后覆盖同步。
    build_in_place = True
    if app_dir.exists() or archive.exists():
        stash = ROOT / ".build" / "old_output" / stamp
        stash.mkdir(parents=True, exist_ok=True)
        for item in (app_dir, archive):
            if not item.exists():
                continue
            try:
                item.rename(stash / item.name)
            except OSError as exc:
                print(f"旧输出 {item.name} 暂时无法移动（可能被资源管理器占用）：{exc}")
                print("改为在临时输出目录构建，完成后覆盖更新，已存在的数据文件不受影响。")
                build_in_place = False
    dist_target = DIST if build_in_place else (BUILD / "dist")
    if not build_in_place:
        dist_target.mkdir(parents=True, exist_ok=True)

    cmd = [
        str(python), "-m", "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--windowed" if not args.console else "--console",
        "--name", args.name,
        "--icon", str(icon),
        "--distpath", str(dist_target),
        "--workpath", str(BUILD / "work"),
        "--specpath", str(BUILD),
        # 内置默认消息库与全新 Web 前端
        "--add-data", f"{messages_bundle};messages",
        "--add-data", f"{web_dir};biligo/web",
        # 内置 ffmpeg（录播、DASH 合并、MP3 转码）
        "--add-binary", f"{ffmpeg};.",
        # 明确排除用不到的大模块，保持最小体积
        "--exclude-module", "tkinter",
        "--exclude-module", "_tkinter",
        "--exclude-module", "PySide6",
        "--exclude-module", "shiboken6",
        "--exclude-module", "yt_dlp",
        "--exclude-module", "qrcode",
        "--exclude-module", "numpy",
        "--exclude-module", "PIL",
        "--exclude-module", "matplotlib",
        "--exclude-module", "unittest",
        "--exclude-module", "pydoc",
        "--exclude-module", "doctest",
        "--exclude-module", "test",
        str(ROOT / "main.py"),
    ]
    print(f"构建 BiliGo v{version}（{sys.version.split()[0]} / runtime {python}）")
    started = time.time()
    result = subprocess.run(cmd, cwd=ROOT)
    if result.returncode != 0:
        raise SystemExit(f"PyInstaller 构建失败（exit {result.returncode}）")
    if not build_in_place:
        app_dir = dist_target / args.name
    exe = app_dir / f"{args.name}.exe"
    if not exe.exists():
        raise SystemExit(f"构建结束但没有找到 {exe}")
    readme = app_dir / "使用说明.txt"
    readme.write_text(
        f"BiliGo v{version}（Windows x64 免安装版）\n"
        "========================================\n\n"
        "1. 把整个 BiliGo 文件夹解压到任意位置（路径可以有空格和中文）。\n"
        "2. 双击 BiliGo.exe 直接使用；已内置 Python 3.15.2 与 ffmpeg，无需安装 Python 或任何依赖。\n"
        "3. 界面由系统自带 Microsoft Edge 以应用窗口渲染（Win10/11 均自带 Edge）；若精简系统缺少 Edge，会自动改用默认浏览器打开。\n"
        "4. 配置 config.json、日志 logs/、下载 downloads/、录播 recordings/、数据 data/ 都生成在 BiliGo.exe 同目录。\n"
        "5. 不要删除 _internal 文件夹；不要单独移动 BiliGo.exe。\n\n"
        "提示：\n"
        "- 扫码登录可自动写入 Cookie；Cookie 明文保存在本机 config.json，请勿分享。\n"
        "- 录播与下载使用内置 ffmpeg；OBS 叠加层地址在「账号设置」页复制。\n"
        "- 本工具仅供个人学习使用。\n",
        encoding="utf-8-sig",
    )
    if not build_in_place:
        # 覆盖同步进 dist/BiliGo：只覆盖程序文件，保留 config/recordings/data 等用户数据
        final_dir = DIST / args.name
        final_dir.mkdir(parents=True, exist_ok=True)
        for name in (f"{args.name}.exe", "使用说明.txt"):
            for attempt in range(10):
                try:
                    shutil.copy2(app_dir / name, final_dir / name)
                    break
                except PermissionError:
                    if attempt == 9:
                        raise
                    time.sleep(1.0)
        shutil.copytree(app_dir / "_internal", final_dir / "_internal", dirs_exist_ok=True)
        print(f"已将新构建覆盖到 {final_dir}（保留现有配置与录播数据）")
    if archive.exists():
        archive.unlink()
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for path in sorted(app_dir.rglob("*")):
            if path.is_file():
                zf.write(path, path.relative_to(app_dir.parent))
    shown_dir = (DIST / args.name) if not build_in_place else app_dir
    print(f"程序目录：{shown_dir}（{dir_size(app_dir) / 1024 / 1024:.1f} MB）")
    print(f"可执行文件：{exe}（{exe.stat().st_size / 1024 / 1024:.1f} MB）")
    print(f"发布压缩包：{archive}（{archive.stat().st_size / 1024 / 1024:.1f} MB，耗时 {time.time() - started:.0f} 秒）")
    print(f"构建目录：{BUILD}（{dir_size(BUILD) / 1024 / 1024:.1f} MB）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
