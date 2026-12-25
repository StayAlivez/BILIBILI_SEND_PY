"""v4.0 新能力回归测试：配置/账号、弹幕工坊、WebSocket 协议、录播、服务端 API。"""

from __future__ import annotations

import json
import struct
import sys
import time
import unittest
import urllib.error
import urllib.request
import zlib
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TEST_TMP = Path(__file__).resolve().parent / ".tmp"
GOOD_COOKIE = "SESSDATA=abc%2C123; bili_jct=deadbeef; DedeUserID=57796390"


def _case_dir(name: str) -> Path:
    import tempfile

    TEST_TMP.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=f"{name}_", dir=TEST_TMP))


class ConfigV4Tests(unittest.TestCase):
    def test_v4_roundtrip_with_accounts_and_recording_fields(self) -> None:
        from biligo.config import AccountConfig, AppConfig, TaskConfig, load_config, save_config

        folder = _case_dir("ConfigV4Tests_roundtrip")
        path = folder / "config.json"
        cfg = AppConfig(
            save_cookie=True,
            timeout_seconds=7.5,
            history_interval_seconds=3,
            monitor_interval_seconds=45,
            record_segment_minutes=20,
            recordings_dir="records",
            tasks=[
                TaskConfig(
                    id="t1", name="主任务", room_id=123, cookie=GOOD_COOKIE,
                    monitor=True, auto_record=True, record_qn=400,
                )
            ],
            accounts=[AccountConfig(id="a1", name="主号", cookie=GOOD_COOKIE, uname="测试", uid="1")],
            active_task_id="t1",
        )
        save_config(cfg, path)
        raw = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(raw["version"], 4)
        self.assertEqual(raw["monitor_interval_seconds"], 45.0)
        self.assertEqual(raw["record_segment_minutes"], 20)
        self.assertEqual(raw["recordings_dir"], "records")
        self.assertEqual(len(raw["accounts"]), 1)
        loaded = load_config(path)
        self.assertEqual(loaded.tasks[0].auto_record, True)
        self.assertEqual(loaded.tasks[0].monitor, True)
        self.assertEqual(loaded.tasks[0].record_qn, 400)
        self.assertEqual(loaded.accounts[0].cookie, GOOD_COOKIE)
        self.assertEqual(loaded.monitor_interval_seconds, 45.0)

    def test_v3_config_migration_creates_backup(self) -> None:
        from biligo.config import load_config

        folder = _case_dir("ConfigV4Tests_migrate")
        path = folder / "config.json"
        old = {
            "version": 3,
            "save_cookie": True,
            "timeout_seconds": 5,
            "history_interval_seconds": 2,
            "active_task_id": "t1",
            "tasks": [
                {
                    "id": "t1", "name": "旧任务", "room_id": 111, "cookie": GOOD_COOKIE,
                    "interval_seconds": 30, "source": "pool", "messages_file": "messages/weighted.json",
                }
            ],
        }
        path.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
        cfg = load_config(path)
        self.assertEqual(cfg.tasks[0].name, "旧任务")
        self.assertEqual(cfg.tasks[0].cookie, GOOD_COOKIE)
        self.assertFalse(cfg.tasks[0].auto_record)
        self.assertEqual(cfg.record_segment_minutes, 30)
        self.assertTrue((folder / "config.json.v3.bak").exists())

    def test_save_cookie_false_clears_accounts_too(self) -> None:
        from biligo.config import AccountConfig, AppConfig, TaskConfig

        cfg = AppConfig(
            save_cookie=False,
            tasks=[TaskConfig(id="t1", cookie=GOOD_COOKIE)],
            accounts=[AccountConfig(id="a1", cookie=GOOD_COOKIE)],
        )
        clean = cfg.storage_copy()
        self.assertEqual(clean.tasks[0].cookie, "")
        self.assertEqual(clean.accounts[0].cookie, "")
        data = cfg.to_dict()
        self.assertEqual(data["accounts"][0]["cookie"], "")
        self.assertEqual(data["tasks"][0]["cookie"], "")


class ControllerV4Base(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = _case_dir(f"{type(self).__name__}_{self._testMethodName}")
        self.messages = self.dir / "messages.json"
        self.messages.write_text(json.dumps([{"msg": "测试弹幕", "weight": 2}], ensure_ascii=False), encoding="utf-8")
        from biligo.config import AppConfig, TaskConfig
        from biligo.controller import AppController

        self.events: list[tuple[str, dict]] = []
        cfg = AppConfig(
            tasks=[TaskConfig(id="t1", name="任务一", room_id=111, cookie="", messages_file=str(self.messages))],
            active_task_id="t1",
        )
        self.controller = AppController(
            config=cfg,
            config_path=self.dir / "config.json",
            notify=lambda event, payload: self.events.append((event, payload)),
            save_delay=60.0,
        )

    def tearDown(self) -> None:
        try:
            self.controller.shutdown()
        except Exception:
            pass
        import shutil

        shutil.rmtree(self.dir, ignore_errors=True)

    def wait_polled(self, predicate, timeout: float = 3.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.controller.poll_events()
            if predicate():
                return True
            time.sleep(0.01)
        return False


class AccountSettingsTests(ControllerV4Base):
    def test_account_lifecycle_and_task_propagation(self) -> None:
        controller = self.controller
        account = controller.add_account("主号", GOOD_COOKIE, verify=False)
        self.assertEqual(controller.account_state(account.id).state, "unverified")
        # 绑定任务后同步 Cookie
        ok, _ = controller.assign_account("t1", account.id)
        self.assertTrue(ok)
        task = controller.task("t1")
        self.assertEqual(task.account_id, account.id)
        self.assertEqual(task.cookie, GOOD_COOKIE)
        # 修改账号 Cookie 自动同步到绑定任务
        new_cookie = "SESSDATA=new%2C1; bili_jct=newcsrf; DedeUserID=42"
        controller.update_account(account.id, {"name": "改名", "cookie": new_cookie}, verify=False)
        self.assertEqual(controller.task("t1").cookie, new_cookie)
        self.assertEqual(controller.account(account.id).name, "改名")
        # 解绑保留 Cookie
        controller.assign_account("t1", "")
        self.assertEqual(controller.task("t1").account_id, "")
        self.assertEqual(controller.task("t1").cookie, new_cookie)
        # 删除账号不影响任务
        controller.assign_account("t1", account.id)
        self.assertTrue(controller.delete_account(account.id))
        self.assertEqual(controller.task("t1").account_id, "")
        self.assertEqual(controller.task("t1").cookie, new_cookie)
        # 保存后账号库持久化
        controller.save_now()
        raw = json.loads((self.dir / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(raw["accounts"], [])

    def test_apply_qr_cookie_creates_account_and_binds_task(self) -> None:
        controller = self.controller
        account = controller.apply_qr_cookie(GOOD_COOKIE, task_id="t1", name="扫码号")
        self.assertEqual(account.name, "扫码号")
        task = controller.task("t1")
        self.assertEqual(task.account_id, account.id)
        self.assertEqual(task.cookie, GOOD_COOKIE)
        # 同一 Cookie 再次扫码复用账号
        another = controller.apply_qr_cookie(GOOD_COOKIE, task_id="t1")
        self.assertEqual(another.id, account.id)
        self.assertEqual(len(controller.accounts()), 1)

    def test_auto_record_forces_monitor_and_qn_validation(self) -> None:
        controller = self.controller
        ok, errors = controller.update_task("t1", {"auto_record": True})
        self.assertTrue(ok, errors)
        self.assertTrue(controller.task("t1").monitor)
        ok, errors = controller.update_task("t1", {"monitor": False})
        self.assertTrue(ok)
        self.assertFalse(controller.task("t1").auto_record)
        ok, errors = controller.update_task("t1", {"record_qn": 12345})
        self.assertFalse(ok)
        self.assertIn("record_qn", errors)
        ok, _ = controller.update_task("t1", {"record_qn": 400})
        self.assertEqual(controller.task("t1").record_qn, 400)

    def test_update_settings_validation_and_persist(self) -> None:
        controller = self.controller
        ok, errors = controller.update_settings(
            {
                "timeout_seconds": 8.5,
                "history_interval_seconds": 4,
                "monitor_interval_seconds": 30,
                "record_segment_minutes": 15,
                "recordings_dir": str(self.dir / "recordings"),
            }
        )
        self.assertTrue(ok, errors)
        self.assertEqual(controller.cfg.timeout_seconds, 8.5)
        self.assertEqual(controller.cfg.record_segment_minutes, 15)
        bad, errors = controller.update_settings(
            {"timeout_seconds": 99, "monitor_interval_seconds": 1, "record_segment_minutes": 1}
        )
        self.assertFalse(bad)
        self.assertEqual(set(errors), {"timeout_seconds", "monitor_interval_seconds", "record_segment_minutes"})
        controller.save_now()
        raw = json.loads((self.dir / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(raw["timeout_seconds"], 8.5)
        self.assertEqual(raw["record_segment_minutes"], 15)
        self.assertTrue(Path(raw["recordings_dir"]).exists())


class WorkshopTests(unittest.TestCase):
    def _rows(self):
        base = 1_700_000_000.0
        texts = ["哈哈哈哈哈", "好好好", "好好好", "主播加油", "好好好", "晚安"]
        return [
            {
                "uid": str(index % 3 + 1),
                "nickname": f"用户{index % 3 + 1}",
                "text": text,
                "timeline": f"00:00:{index:02d}",
                "captured_at": base + index * 10.0,
            }
            for index, text in enumerate(texts)
        ]

    def test_analyze_rows_density_highlights_and_words(self) -> None:
        from biligo.workshop import analyze_rows, build_highlights, build_word_cloud

        rows = self._rows()
        result = analyze_rows(rows)
        self.assertEqual(result["total"], 6)
        self.assertEqual(result["unique_users"], 3)
        self.assertTrue(result["density"]["buckets"])
        self.assertEqual(sum(b["count"] for b in result["density"]["buckets"]), 6)
        self.assertEqual(result["top_senders"][0]["count"], 2)
        words = {w["text"]: w["count"] for w in result["words"]}
        self.assertEqual(words.get("好好好"), 3)
        self.assertNotIn("这个", words)
        highlights = build_highlights(rows)
        self.assertTrue(highlights)
        self.assertGreaterEqual(highlights[0]["count"], 1)
        cloud = build_word_cloud(rows)
        self.assertTrue(any(item["text"] == "好好好" for item in cloud))

    def test_export_csv_and_srt(self) -> None:
        from biligo.workshop import build_csv, build_srt

        rows = self._rows()
        csv_text = build_csv(rows)
        self.assertTrue(csv_text.startswith("\ufeff"))
        self.assertIn("用户1", csv_text)
        self.assertIn("好好好", csv_text)
        srt = build_srt(rows[:4])
        self.assertIn("-->", srt)
        self.assertIn("1", srt.splitlines()[0])

    def test_database_danmaku_sendlog_download_and_recording(self) -> None:
        from biligo.db import Database

        folder = _case_dir("WorkshopTests_db")
        db = Database(folder / "data" / "biligo.db")
        try:
            db.add_danmaku_bulk(123, self._rows())
            self.assertEqual(db.danmaku_count(123), 6)
            rows = db.danmaku_rows(123, desc=True, limit=2)
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["text"], "晚安")
            db.add_send_log("t1", 123, "你好", True, 0, "ok", "single")
            db.add_send_log("t1", 123, "失败", False, -101, "未登录", "runner")
            stats = db.send_stats("t1")
            self.assertEqual(stats, {"total": 2, "ok": 1, "failed": 1})
            db.upsert_download(
                {
                    "id": "d1", "bvid": "BV1", "cid": 1, "page": 1, "title": "视频",
                    "quality": "best", "status": "done", "filename": "a.mp4", "error": "",
                    "size": 10, "created_at": time.time(), "finished_at": time.time(), "source": "manual",
                }
            )
            self.assertEqual(db.list_downloads()[0]["title"], "视频")
            db.create_recording("rec1", "t1", 123, "标题", "主播", "原画", str(folder), time.time(), False)
            db.update_recording(
                "rec1", status="done", segments=[{"name": "a.mp4", "bytes": 5, "start_offset": 0}],
                highlights=[{"start": 1, "end": 2, "count": 3}],
            )
            record = db.get_recording("rec1")
            self.assertEqual(record["segments"][0]["name"], "a.mp4")
            self.assertEqual(record["highlights"][0]["count"], 3)
            self.assertEqual(db.clear_danmaku(123), 6)
            self.assertEqual(db.danmaku_count(123), 0)
        finally:
            db.close()


class LiveWsProtocolTests(unittest.TestCase):
    @staticmethod
    def _packet(body: bytes, operation: int, protover: int = 1) -> bytes:
        return struct.pack(">IHHII", 16 + len(body), 16, protover, operation, 1) + body

    def test_decode_zlib_danmaku_and_auth_reply(self) -> None:
        from biligo.live_ws import _convert_danmu, _decode_packets

        event = {
            "cmd": "DANMU_MSG",
            "info": [
                [0, 1, 25, 0, int(time.time() * 1000), 0, 0, "", 0, 0, 0, "", 0],
                "测试弹幕",
                [12345, "测试用户", 1],
            ],
        }
        inner = self._packet(json.dumps(event, ensure_ascii=False).encode("utf-8"), 5, 1)
        compressed = self._packet(zlib.compress(inner), 5, 2)
        events: list[dict] = []
        auth: list[int] = []
        _decode_packets(compressed, events, auth)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["cmd"], "DANMU_MSG")
        msg = _convert_danmu(events[0])
        self.assertEqual(msg["uid"], "12345")
        self.assertEqual(msg["nickname"], "测试用户")
        self.assertEqual(msg["text"], "测试弹幕")
        self.assertTrue(msg["is_admin"])

        _decode_packets(self._packet(b'{"code":0}', 8, 1), events, auth)
        self.assertEqual(auth, [0])

    def test_controller_history_uses_websocket_stream(self) -> None:
        class HistoryHarness(ControllerV4Base):
            def runTest(self) -> None:
                return None

        base = HistoryHarness()
        base.setUp()
        try:
            sample = {
                "uid": "9", "nickname": "实时观众", "text": "实时弹幕",
                "timeline": "12:00:00", "dm_type": 0, "is_admin": False,
            }

            class FakeStream:
                def __init__(self, cookie, room_id, timeout=10.0):
                    self.cookie = cookie
                    self.room_id = room_id

                def iter_items(self, stop=None, on_connected=None):
                    if on_connected:
                        on_connected()
                    yield sample
                    while stop is not None and not stop.is_set():
                        time.sleep(0.02)

                def close(self):
                    return None

            with mock.patch("biligo.controller.LiveDanmakuStream", FakeStream):
                self.assertTrue(base.controller.start_history("t1"))
                self.assertTrue(
                    base.wait_polled(
                        lambda: any(i.text == "实时弹幕" for i in base.controller.history_items)
                    )
                )
                self.assertIn("WebSocket", base.controller.history_status)
                base.controller.stop_history()
        finally:
            base.tearDown()


class RecorderTests(ControllerV4Base):
    def test_record_detail_merges_segments_danmaku_and_highlights(self) -> None:
        from biligo.config import TaskConfig

        controller = self.controller
        task = controller.task("t1")
        task.room_id = 321
        started = time.time() - 60
        session_dir = self.dir / "recordings" / "session"
        session_dir.mkdir(parents=True, exist_ok=True)
        (session_dir / "20260101_000000.mp4").write_bytes(b"0123456789")
        controller.db.create_recording("abcdef12", "t1", 321, "测试录制", "主播", "原画", str(session_dir), started, False)
        controller.db.update_recording(
            "abcdef12",
            status="done",
            ended_at=started + 20,
            duration=20,
            total_bytes=10,
            segments=[{"name": "20260101_000000.mp4", "bytes": 10, "start_offset": 0, "duration": 20}],
        )
        base = started
        controller.db.add_danmaku_bulk(
            321,
            [
                {"uid": "1", "nickname": "甲", "text": "第一段", "timeline": "00:00:01", "captured_at": base + 2},
                {"uid": "2", "nickname": "乙", "text": "第二段", "timeline": "00:00:05", "captured_at": base + 5},
                {"uid": "1", "nickname": "甲", "text": "第三段", "timeline": "00:00:09", "captured_at": base + 9},
            ],
        )
        detail = controller.record_detail("abcdef12")
        self.assertIsNotNone(detail)
        self.assertEqual(len(detail["files"]), 1)
        self.assertEqual(len(detail["danmaku"]), 3)
        self.assertAlmostEqual(detail["danmaku"][0]["offset"], 2.0, places=1)
        self.assertTrue(detail["highlights"])
        records = controller.recordings()
        self.assertTrue(any(rec["id"] == "abcdef12" for rec in records))

    def test_scan_segments_reports_offsets_and_bytes(self) -> None:
        from biligo.recorder import RecordState

        controller = self.controller
        manager = controller.recorder
        session_dir = self.dir / "scan"
        session_dir.mkdir(parents=True, exist_ok=True)
        first = session_dir / "a.mp4"
        second = session_dir / "b.mp4"
        first.write_bytes(b"12345")
        second.write_bytes(b"1234567890")
        state = RecordState(
            id="abcdef99", task_id="t1", room_id=1, title="t", anchor="a", quality="原画",
            qn=10000, status="recording", dir=str(session_dir), started_at=time.time() - 30,
        )
        files = manager._scan_segments("abcdef99", state)
        self.assertEqual([f["name"] for f in files], ["a.mp4", "b.mp4"])
        self.assertEqual(files[0]["bytes"], 5)
        self.assertEqual(files[1]["bytes"], 10)
        self.assertGreaterEqual(files[0]["start_offset"], 0.0)


class ServerApiTests(ControllerV4Base):
    def setUp(self) -> None:
        super().setUp()
        from biligo.server import AppServer

        self.controller.cfg.tasks[0].room_id = 321
        self.server = AppServer(self.controller, port=0)
        self.port = self.server.start()
        self.base = f"http://127.0.0.1:{self.port}"

    def tearDown(self) -> None:
        try:
            self.server.close()
        except Exception:
            pass
        super().tearDown()

    def _request(self, path: str, data=None, method: str = "GET", headers: dict | None = None):
        body = json.dumps(data or {}).encode("utf-8") if data is not None else None
        hdrs = {"Content-Type": "application/json"} if body is not None else {}
        hdrs.update(headers or {})
        req = urllib.request.Request(self.base + path, data=body, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                raw = resp.read()
                return resp.status, resp.headers, raw
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers, exc.read()

    def test_static_assets_and_bootstrap(self) -> None:
        status, headers, raw = self._request("/")
        self.assertEqual(status, 200)
        self.assertIn("BiliGo", raw.decode("utf-8"))
        self.assertIn("text/html", headers.get("Content-Type", ""))
        status, _, raw = self._request("/api/bootstrap")
        self.assertEqual(status, 200)
        payload = json.loads(raw)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["version"], "4.0.2")
        self.assertEqual(len(payload["tasks"]), 1)
        self.assertIn("single_pending", payload["tasks"][0])
        status, _, raw = self._request("/overlay?task=t1")
        self.assertEqual(status, 200)
        self.assertIn("BiliGo OBS Overlay", raw.decode("utf-8"))

    def test_task_patch_validation_and_library_flow(self) -> None:
        status, _, raw = self._request("/api/tasks", {"action": "add"}, "POST")
        self.assertEqual(status, 200)
        new_id = json.loads(raw)["task_id"]
        status, _, raw = self._request(f"/api/tasks/{new_id}", {"patch": {"name": ""}}, "PATCH")
        payload = json.loads(raw)
        self.assertTrue(payload["ok"])
        status, _, raw = self._request(f"/api/tasks/{new_id}", {"patch": {"interval_seconds": 0}}, "PATCH")
        payload = json.loads(raw)
        self.assertFalse(payload["ok"])
        self.assertIn("interval_seconds", payload["errors"])
        status, _, raw = self._request("/api/tasks/t1/library")
        lib = json.loads(raw)
        self.assertEqual(len(lib["items"]), 1)
        status, _, raw = self._request(
            "/api/tasks/t1/library",
            {"items": lib["items"] + [{"msg": "新弹幕", "weight": 3}]},
            "POST",
        )
        self.assertEqual(status, 200)
        status, _, raw = self._request("/api/tasks/t1/library")
        self.assertEqual(len(json.loads(raw)["items"]), 2)
        self.controller.save_library_now("t1")
        saved = json.loads(self.messages.read_text(encoding="utf-8"))
        self.assertEqual(len(saved), 2)

    def test_account_settings_workshop_and_fs_api(self) -> None:
        status, _, raw = self._request("/api/accounts", {"name": "测试号", "cookie": GOOD_COOKIE}, "POST")
        self.assertEqual(status, 200)
        account = json.loads(raw)["account"]
        self.assertEqual(account["name"], "测试号")
        status, _, raw = self._request("/api/settings", {"patch": {"record_segment_minutes": 1}}, "PATCH")
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(raw)["ok"])
        status, _, raw = self._request("/api/settings", {"patch": {"record_segment_minutes": 25}}, "PATCH")
        self.assertTrue(json.loads(raw)["ok"])
        self.assertEqual(self.controller.cfg.record_segment_minutes, 25)
        self.controller.db.add_danmaku_bulk(321, [{"uid": "1", "nickname": "A", "text": "哈哈", "captured_at": time.time()}])
        status, _, raw = self._request("/api/tasks/t1/workshop")
        stats = json.loads(raw)["stats"]
        self.assertEqual(stats["total"], 1)
        self.assertIn("collector", stats)
        status, _, raw = self._request("/api/tasks/t1/workshop/export?format=csv")
        self.assertEqual(status, 200)
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        status, _, raw = self._request("/api/fs/list?kind=novel&path=")
        self.assertEqual(status, 200)
        self.assertIn("roots", json.loads(raw))

    def test_hls_proxy_rejects_unknown_host_and_media_range(self) -> None:
        status, _, _ = self._request("/api/hls/fetch?task_id=t1&u=http%3A%2F%2Fevil.example%2Fa.ts")
        self.assertEqual(status, 403)
        session_dir = self.dir / "rec_range"
        session_dir.mkdir(parents=True, exist_ok=True)
        (session_dir / "test.mp4").write_bytes(b"0123456789")
        self.controller.db.create_recording("abcdef12", "t1", 321, "录制", "主播", "原画", str(session_dir), time.time(), False)
        self.controller.db.update_recording(
            "abcdef12", status="done", ended_at=time.time() + 10, duration=10, total_bytes=10,
            segments=[{"name": "test.mp4", "bytes": 10, "start_offset": 0, "duration": 10}],
        )
        status, headers, raw = self._request("/media/records/abcdef12/test.mp4", headers={"Range": "bytes=2-5"})
        self.assertEqual(status, 206)
        self.assertEqual(raw, b"2345")
        self.assertEqual(headers.get("Content-Range"), "bytes 2-5/10")
        status, _, raw = self._request("/media/records/abcdef12/../secret.mp4")
        self.assertIn(status, (403, 404))


if __name__ == "__main__":
    unittest.main(verbosity=2)
