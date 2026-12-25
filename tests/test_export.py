"""录播弹幕导出测试：ASS 字幕生成与真实 ffmpeg 烧录（两段拼接）。"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TEST_TMP = Path(__file__).resolve().parent / ".tmp"
FFMPEG = ROOT / "runtime" / "ffmpeg.exe"


def _case_dir(name: str) -> Path:
    TEST_TMP.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=f"{name}_", dir=TEST_TMP))


class BuildAssTests(unittest.TestCase):
    def test_scrolling_style_lane_collision_and_escaping(self) -> None:
        from biligo.exporter import build_ass

        danmaku = [
            {"offset": 0.5 + i * 0.01, "text": f"同刻弹幕{i}"} for i in range(30)
        ] + [{"offset": 3.0, "text": "带{花括号}\\反斜杠 和空格"}]
        text = build_ass(danmaku, 1920, 1080)
        self.assertIn("PlayResX: 1920", text)
        self.assertIn("PlayResY: 1080", text)
        self.assertIn("Style: Danmaku,Microsoft YaHei", text)
        self.assertIn("&H00FFFFFF", text)
        events = [line for line in text.splitlines() if line.startswith("Dialogue:")]
        self.assertGreater(len(events), 5)
        # 同一时刻的弹幕被分到不同轨道且互不重叠（同一 x 起始，y 各不相同）
        rows = []
        for line in events:
            if "同刻弹幕" in line:
                m = re.search(r"\\move\((\d+),(\d+),(-?\d+),(\d+)\)", line)
                self.assertIsNotNone(m)
                rows.append(int(m.group(2)))
        self.assertGreater(len(set(rows)), 5)
        self.assertLessEqual(len(rows), 20)
        # 文本转义：不出现会破坏 ASS 语法的花括号/反斜杠
        self.assertIn("带(花括号)/反斜杠 和空格", text)
        self.assertNotIn("{花括号}", text)
        # 时间格式 H:MM:SS.cc
        self.assertRegex(events[0], r"Dialogue: 0,\d:\d\d:\d\d\.\d\d,\d:\d\d:\d\d\.\d\d,")

    def test_dense_burst_respects_lane_capacity(self) -> None:
        from biligo.exporter import build_ass

        danmaku = [{"offset": 1.0, "text": "弹" * 20} for _ in range(300)]
        text = build_ass(danmaku, 1280, 720)
        events = [line for line in text.splitlines() if line.startswith("Dialogue:")]
        self.assertLessEqual(len(events), 20)
        self.assertGreaterEqual(len(events), 1)


@unittest.skipUnless(FFMPEG.exists(), "需要 runtime/ffmpeg.exe 才能跑真实烧录测试")
class ExporterEndToEndTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = _case_dir("export")
        self.rec_dir = self.dir / "rec"
        self.rec_dir.mkdir()
        self.out_dir = self.dir / "exports"

    def tearDown(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

    def _make_segment(self, name: str, color: str) -> None:
        cmd = [
            str(FFMPEG), "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", f"color=c={color}:s=320x180:r=15:d=1.0",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1.0",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", str(self.rec_dir / name),
        ]
        result = subprocess.run(cmd, capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", "replace")[-400:])

    def test_export_two_segments_burns_danmaku(self) -> None:
        from biligo import exporter as exporter_mod

        self._make_segment("seg1.mp4", "blue")
        self._make_segment("seg2.mp4", "red")
        detail = {
            "id": "abc123456",
            "title": "测试/录制:弹幕版",
            "status": "done",
            "dir": str(self.rec_dir),
            "started_at": 1760000000.0,
            "ended_at": 1760000002.0,
            "duration": 2.0,
            "files": [
                {"name": "seg1.mp4", "start_offset": 0.0, "duration": 1.0},
                {"name": "seg2.mp4", "start_offset": 1.0, "duration": 1.0},
            ],
            "danmaku": [
                {"offset": 0.2, "text": "第一条滚动弹幕"},
                {"offset": 0.8, "text": "hello bilibili"},
                {"offset": 1.3, "text": "第二段也有弹幕"},
            ],
        }

        class FakeController:
            def record_detail(self, rec_id):
                return detail if rec_id == "abc123456" else None

            def ffmpeg_exe(self):
                return str(FFMPEG)

        with mock.patch.object(exporter_mod, "EXPORT_DIR", self.out_dir):
            manager = exporter_mod.RecordExporter(FakeController())
            job = manager.start("abc123456")
            self.assertEqual(job["status"], "queued")
            deadline = time.time() + 60
            state = job
            while time.time() < deadline:
                state = manager.status("abc123456")
                if state["status"] in ("done", "error", "cancelled"):
                    break
                time.sleep(0.2)
            self.assertEqual(state["status"], "done", state.get("error"))
            self.assertEqual(state["progress"], 100.0)
            out = Path(state["output"])
            self.assertTrue(out.is_file())
            self.assertGreater(out.stat().st_size, 2000)
            self.assertIn("弹幕版", out.name)
            self.assertEqual(manager.status("missing"), None)
            # 输出是合法的 H.264/AAC MP4，能完整解码
            probe = subprocess.run(
                [str(FFMPEG), "-hide_banner", "-loglevel", "error", "-i", str(out), "-f", "null", "-"],
                capture_output=True, timeout=30,
            )
            self.assertEqual(probe.returncode, 0, probe.stderr.decode("utf-8", "replace")[-300:])
            info = subprocess.run([str(FFMPEG), "-hide_banner", "-i", str(out)], capture_output=True, timeout=30)
            meta = info.stderr.decode("utf-8", "replace")
            self.assertIn("320x180", meta)
            self.assertIn("Audio: aac", meta)
            # 临时目录里的中间文件已清理（工作区沙箱目录本身可能不允许删目录，只校验里面已空）
            leftovers = [p for p in self.out_dir.iterdir() if p.name.startswith(".export_")]
            for folder in leftovers:
                self.assertEqual(list(folder.iterdir()), [])

    def test_export_validation_errors(self) -> None:
        from biligo import exporter as exporter_mod

        class FakeController:
            detail = {}
            def record_detail(self, rec_id):
                return dict(self.detail) if rec_id == "r1" else None
            def ffmpeg_exe(self):
                return str(FFMPEG)

        fake = FakeController()
        with mock.patch.object(exporter_mod, "EXPORT_DIR", self.out_dir):
            manager = exporter_mod.RecordExporter(fake)
            with self.assertRaises(ValueError):
                manager.start("nope")
            fake.detail = {"status": "recording", "files": [{"name": "a.mp4"}], "danmaku": [{"offset": 1, "text": "x"}]}
            with self.assertRaises(ValueError):
                manager.start("r1")
            fake.detail = {"status": "done", "files": [{"name": "a.mp4"}], "danmaku": []}
            with self.assertRaises(ValueError):
                manager.start("r1")
            fake.detail = {"status": "done", "files": [], "danmaku": [{"offset": 1, "text": "x"}]}
            with self.assertRaises(ValueError):
                manager.start("r1")


class ExportApiTests(unittest.TestCase):
    def test_record_export_api_shapes(self) -> None:
        from biligo import server as server_mod
        from biligo.config import AppConfig
        from biligo.controller import AppController

        work = _case_dir("export_api")
        try:
            cfg = AppConfig()
            controller = AppController(config=cfg, config_path=work / "config.json", db_path=work / "data" / "biligo.db")
            server = server_mod.AppServer(controller, port=0)
            port = server.start()
            base = f"http://127.0.0.1:{port}"
            try:
                def req(path, method="GET"):
                    r = urllib.request.Request(base + path, data=b"{}" if method in ("POST", "DELETE") else None,
                                               headers={"Content-Type": "application/json"}, method=method)
                    try:
                        with urllib.request.urlopen(r, timeout=5) as resp:
                            return resp.status, json.loads(resp.read())
                    except urllib.error.HTTPError as exc:
                        return exc.code, json.loads(exc.read())

                status, data = req("/api/records/nope/export")
                self.assertEqual(status, 200)
                self.assertIsNone(data["job"])
                status, data = req("/api/records/nope/export", "POST")
                self.assertEqual(status, 400)
                self.assertIn("录制不存在", data["error"])
                status, data = req("/api/records/nope/export/file")
                self.assertEqual(status, 404)
                status, data = req("/api/records/nope/export", "DELETE")
                self.assertEqual(status, 200)
                self.assertFalse(data["cancelled"])

                # 已完成的导出任务：下载接口返回文件流（含中文文件名与 HEAD 支持）
                out_dir = work / "exports"
                out_dir.mkdir(parents=True, exist_ok=True)
                fake_file = out_dir / "测试视频_弹幕版.mp4"
                payload_bytes = b"fake-mp4-data-for-download-test"
                fake_file.write_bytes(payload_bytes)
                with mock.patch.object(server_mod, "EXPORT_DIR", out_dir):
                    controller.exporter.jobs["r1"] = {
                        "rec_id": "r1", "status": "done", "progress": 100.0,
                        "output": str(fake_file), "output_name": fake_file.name,
                    }
                    with urllib.request.urlopen(base + "/api/records/r1/export/file", timeout=5) as resp:
                        self.assertEqual(resp.status, 200)
                        self.assertEqual(resp.headers.get("Content-Type"), "video/mp4")
                        self.assertIn("attachment", resp.headers.get("Content-Disposition", ""))
                        self.assertEqual(resp.read(), payload_bytes)
                    head_req = urllib.request.Request(base + "/api/records/r1/export/file", method="HEAD")
                    with urllib.request.urlopen(head_req, timeout=5) as resp:
                        self.assertEqual(resp.status, 200)
                        self.assertEqual(int(resp.headers.get("Content-Length")), len(payload_bytes))
                    # 输出文件不在 exports 目录内时拒绝
                    outside = work / "outside.mp4"
                    outside.write_bytes(b"x")
                    controller.exporter.jobs["r2"] = {
                        "rec_id": "r2", "status": "done", "progress": 100.0,
                        "output": str(outside), "output_name": "outside.mp4",
                    }
                    status, data = req("/api/records/r2/export/file")
                    self.assertEqual(status, 403)
            finally:
                server.close()
                controller.shutdown()
        finally:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
