"""控制器 / 认证 / 扫码 / 下载流程回归测试（不访问真实网络）。"""

from __future__ import annotations

import json
import sys
import time
import types
import unittest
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


def _wait(predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


class ControllerTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = _case_dir(f"{type(self).__name__}_{self._testMethodName}")
        self.config_path = self.dir / "config.json"
        self.messages_a = self.dir / "a.json"
        self.messages_b = self.dir / "b.json"
        self.messages_a.write_text(json.dumps([{"msg": "A消息", "weight": 1}], ensure_ascii=False), encoding="utf-8")
        self.messages_b.write_text(json.dumps([{"msg": "B消息", "weight": 2}], ensure_ascii=False), encoding="utf-8")
        self.events: list[tuple[str, dict]] = []
        from biligo.config import AppConfig, TaskConfig
        from biligo.controller import AppController

        cfg = AppConfig(
            save_cookie=True,
            tasks=[
                TaskConfig(
                    id="t1", name="任务一", room_id=111, cookie=GOOD_COOKIE,
                    messages_file=str(self.messages_a), source="pool",
                ),
                TaskConfig(
                    id="t2", name="任务二", room_id=222, cookie="",
                    messages_file=str(self.messages_b), source="pool",
                ),
            ],
            active_task_id="t1",
        )
        self.controller = AppController(
            config=cfg,
            config_path=self.config_path,
            notify=lambda event, payload: self.events.append((event, payload)),
            save_delay=60.0,
        )

    def tearDown(self) -> None:
        try:
            self.controller._closing = True  # noqa: SLF001
            for timer in self.controller._library_timers.values():  # noqa: SLF001
                timer.cancel()
            if self.controller._save_timer is not None:  # noqa: SLF001
                self.controller._save_timer.cancel()
        finally:
            try:
                self.controller.shutdown()
            except Exception:
                pass
            import shutil

            shutil.rmtree(self.dir, ignore_errors=True)

    @staticmethod
    def noop_notify(event: str, payload: dict) -> None:
        return None

    def wait_polled(self, predicate, timeout: float = 3.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.controller.poll_events()
            if predicate():
                return True
            time.sleep(0.01)
        return False


class TaskFlowTests(ControllerTestBase):
    def test_rename_is_immediate_and_persisted(self) -> None:
        self.controller.update_task("t1", {"name": "新任务名"})
        self.assertEqual(self.controller.task("t1").name, "新任务名")
        self.assertTrue(any(e[0] == "task_changed" and "name" in e[1].get("fields", []) for e in self.events))
        self.controller.save_now()
        from biligo.config import load_config

        loaded = load_config(self.config_path)
        self.assertEqual(loaded.task_by_id("t1").name, "新任务名")

    def test_invalid_fields_report_inline_errors_without_changing(self) -> None:
        ok, errors = self.controller.update_task(
            "t1", {"room_id": "abc", "interval_seconds": 0, "fontsize": 999, "name": "保留"}
        )
        self.assertFalse(ok)
        self.assertIn("room_id", errors)
        self.assertIn("interval_seconds", errors)
        self.assertIn("fontsize", errors)
        task = self.controller.task("t1")
        self.assertEqual(task.room_id, 111)
        self.assertEqual(task.interval_seconds, 30.0)
        self.assertEqual(task.name, "保留")

    def test_task_switch_keeps_own_library(self) -> None:
        self.controller.set_active_task("t2")
        self.assertEqual(self.controller.active_task().id, "t2")
        state = self.controller.library_state("t2")
        self.assertEqual(state.path, self.messages_b)
        self.assertEqual([item.text for item in state.items], ["B消息"])
        state_a = self.controller.library_state("t1")
        self.assertEqual([item.text for item in state_a.items], ["A消息"])

    def test_build_source_uses_task_messages_path_not_global(self) -> None:
        from biligo.config import TaskConfig

        task = TaskConfig(id="x", room_id=1, messages_file=str(self.messages_b))
        source, err = self.controller._build_source(task)  # noqa: SLF001
        self.assertEqual(err, "")
        item = source.next()
        self.assertEqual(item.text, "B消息")

    def test_empty_library_can_be_saved_and_reloaded(self) -> None:
        from biligo.messages import load_messages

        self.controller.set_library_items("t2", [])
        self.assertTrue(self.controller.save_library_now("t2"))
        self.assertEqual(json.loads(self.messages_b.read_text(encoding="utf-8")), [])
        self.assertEqual(load_messages(self.messages_b), [])
        state = self.controller.reload_library("t2")
        self.assertEqual(state.items, [])
        self.assertEqual(state.error, "")

    def test_save_cookie_false_removes_all_cookies(self) -> None:
        self.controller.set_save_cookie(False)
        self.controller.save_now()
        raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertFalse(raw["save_cookie"])
        self.assertTrue(all(task["cookie"] == "" for task in raw["tasks"]))
        self.assertEqual(self.controller.task("t1").cookie, "")

    def test_cookie_state_is_per_task_and_real_state_machine(self) -> None:
        from biligo.auth import (
            STATE_CHECKING,
            STATE_EXPIRED,
            STATE_MALFORMED,
            STATE_UNVERIFIED,
            CookieState,
            verify_cookie,
        )

        self.controller.set_cookie("t1", "SESSDATA=only", verify=False)
        self.assertEqual(self.controller.cookie_state("t1").state, STATE_MALFORMED)
        self.controller.set_cookie("t1", GOOD_COOKIE, verify=False)
        self.assertEqual(self.controller.cookie_state("t1").state, STATE_UNVERIFIED)
        self.assertEqual(self.controller.cookie_state("t2").state, "empty")

        def fake_verify(raw: str, timeout: float = 8.0) -> CookieState:
            return CookieState(
                state=STATE_EXPIRED, message="账号未登录", uid="57796390", checked_at=time.time(),
                fingerprint=self.controller.cookie_state("t1").fingerprint,
            )

        with mock.patch("biligo.controller.verify_cookie", fake_verify):
            self.controller.verify_cookie_async("t1", force=True)
            self.assertEqual(self.controller.cookie_state("t1").state, STATE_CHECKING)
            self.assertTrue(self.wait_polled(lambda: self.controller.cookie_state("t1").state == STATE_EXPIRED))
            self.controller.poll_events()
        self.assertEqual(self.controller.cookie_state("t1").state, STATE_EXPIRED)
        self.assertEqual(self.controller.cookie_state("t2").state, "empty")

    def test_start_task_blocks_expired_cookie(self) -> None:
        from biligo.auth import CookieState, STATE_EXPIRED

        self.controller.cookie_states["t1"] = CookieState(state=STATE_EXPIRED, message="账号未登录")
        ok, message = self.controller.start_task("t1")
        self.assertFalse(ok)
        self.assertIn("失效", message)

    def test_verify_cookie_expired_with_mocked_client(self) -> None:
        from biligo.auth import STATE_EXPIRED, verify_cookie
        from biligo.client import LoginStatus

        with mock.patch("biligo.auth.BilibiliClient") as client_cls:
            client_cls.return_value.check_login.return_value = LoginStatus(
                known=True, logged_in=False, message="账号未登录"
            )
            state = verify_cookie(GOOD_COOKIE)
        self.assertEqual(state.state, STATE_EXPIRED)
        self.assertEqual(state.message, "账号未登录")


class DetectAndPermissionTests(ControllerTestBase):
    def test_expired_login_is_reported_as_expired_not_logged_in(self) -> None:
        from biligo.client import LoginStatus, RoomInfo

        class FakeClient:
            def __init__(self, cookie: str, timeout: float = 5.0) -> None:
                self.cookie = cookie

            def resolve_room(self, room_id: int) -> RoomInfo:
                return RoomInfo(room_id=room_id, title="测试直播间", anchor="主播", live_status=1, area="测试", online=9)

            def check_login(self) -> LoginStatus:
                return LoginStatus(known=True, logged_in=False, message="账号未登录")

            def get_danmaku_config(self, room_id: int):  # pragma: no cover - 不应被调用
                raise AssertionError("登录失效时不应请求弹幕权限")

        with mock.patch("biligo.controller.BilibiliClient", FakeClient):
            self.assertTrue(self.controller.detect_room("t1"))
            self.assertTrue(self.wait_polled(lambda: any(e[0] == "detect_state" and e[1].get("state") == "done" for e in self.events)))
            self.controller.poll_events()
        state = self.controller.cookie_state("t1")
        self.assertEqual(state.state, "expired")
        detected = [e for e in self.events if e[0] == "detected"][-1][1]
        self.assertFalse(detected["login"].logged_in)
        self.assertFalse(detected["dm"].fetched)
        self.assertEqual(self.controller.task("t1").room_title, "测试直播间")

    def test_client_get_danmaku_config_error_code_is_not_fetched(self) -> None:
        from biligo.client import BilibiliClient

        client = BilibiliClient(GOOD_COOKIE)
        client._json = lambda *a, **k: {"code": -101, "message": "账号未登录", "data": None}  # type: ignore[method-assign]
        dm = client.get_danmaku_config(1)
        self.assertFalse(dm.fetched)
        self.assertIn("账号未登录", dm.message)


class QrLoginTests(unittest.TestCase):
    class Headers:
        def __init__(self, values: list[str]) -> None:
            self.values = values

        def get_all(self, name: str):
            return self.values

    def test_cookie_from_set_cookie_headers(self) -> None:
        from biligo.client import BilibiliClient

        headers = self.Headers(
            [
                "SESSDATA=abc%2C123; Path=/; Domain=.bilibili.com; HttpOnly",
                "bili_jct=deadbeef; Path=/",
                "DedeUserID=57796390; Path=/",
            ]
        )
        cookie = BilibiliClient._cookie_from_qr(headers, "")
        self.assertIn("SESSDATA=abc%2C123", cookie)
        self.assertIn("bili_jct=deadbeef", cookie)
        self.assertIn("DedeUserID=57796390", cookie)

    def test_cookie_from_redirect_url_fallback(self) -> None:
        from biligo.client import BilibiliClient

        url = (
            "https://passport.biligame.com/crossDomain?DedeUserID=57796390"
            "&DedeUserID__ckMd5=abc&Expires=123&SESSDATA=abc%2C123&bili_jct=deadbeef&gourl=x"
        )
        cookie = BilibiliClient._cookie_from_qr(self.Headers([]), url)
        self.assertIn("SESSDATA=abc%2C123", cookie)
        self.assertIn("bili_jct=deadbeef", cookie)
        self.assertIn("DedeUserID=57796390", cookie)
        self.assertNotIn("gourl", cookie)


class DownloadTests(ControllerTestBase):
    def _fake_ffmpeg_dir(self) -> Path:
        folder = self.dir / "fakebin"
        folder.mkdir(exist_ok=True)
        (folder / "ffmpeg.exe").write_bytes(b"fake")
        self.controller.ffmpeg_dir = lambda: str(folder)  # type: ignore[method-assign]
        return folder

    def _sample_payload(self) -> dict:
        return {
            "kind": "video",
            "video": {
                "bvid": "BV1test00001",
                "aid": 1,
                "cid": 100,
                "title": "测试视频",
                "cover": "",
                "duration": 30,
                "owner_name": "测试UP",
            },
            "pages": [{"index": 1, "cid": 100, "title": "测试视频", "duration": 30}],
            "season": None,
        }

    def test_download_url_validation(self) -> None:
        with self.assertRaises(ValueError):
            self.controller.start_video_download("")
        with self.assertRaises(ValueError):
            self.controller.start_video_download("not a url")
        client = __import__("biligo.client", fromlist=["BilibiliClient"]).BilibiliClient("")
        with self.assertRaises(ValueError):
            client.parse_video_url("https://example.com/video/1")

    def test_parse_video_url_variants(self) -> None:
        from biligo.client import BilibiliClient

        client = BilibiliClient("")
        self.assertEqual(client.parse_video_url("BV14kUrzvEGp"), {"kind": "video", "bvid": "BV14kUrzvEGp"})
        self.assertEqual(client.parse_video_url("av170001"), {"kind": "video", "aid": 170001})
        self.assertEqual(
            client.parse_video_url("https://www.bilibili.com/video/BV14kUrzvEGp/?p=2"),
            {"kind": "video", "bvid": "BV14kUrzvEGp"},
        )
        self.assertEqual(
            client.parse_video_url("https://space.bilibili.com/11164088/lists/65324?type=season"),
            {"kind": "season", "mid": 11164088, "season_id": 65324},
        )
        with mock.patch.object(client, "_resolve_redirect", return_value="https://www.bilibili.com/video/BV1ZfUDzyEtU"):
            self.assertEqual(client.parse_video_url("https://b23.tv/abc"), {"kind": "video", "bvid": "BV1ZfUDzyEtU"})

    def test_stream_selection_helpers(self) -> None:
        from biligo.client import AudioStream, VideoStream
        from biligo.downloader import choose_audio_stream, choose_video_stream, sanitize_filename, unique_path

        streams = [
            VideoStream(32, "u32", [], 500, "avc1", 852, 480),
            VideoStream(80, "u80-hevc", [], 900, "hev1", 1920, 1080),
            VideoStream(80, "u80-avc", [], 1000, "avc1", 1920, 1080),
            VideoStream(64, "u64", [], 700, "avc1", 1280, 720),
        ]
        self.assertEqual(choose_video_stream(streams, "best").url, "u80-avc")
        self.assertEqual(choose_video_stream(streams, "720p").url, "u64")
        self.assertEqual(choose_video_stream(streams, "480p").url, "u32")
        audio = choose_audio_stream([AudioStream(30232, "a1", [], 96), AudioStream(30280, "a2", [], 192)])
        self.assertEqual(audio.url, "a2")
        self.assertEqual(sanitize_filename('标题: "测试"/视频?'), "标题 测试 视频")
        existing = self.dir / "a.mp4"
        existing.write_bytes(b"x")
        self.assertEqual(unique_path(existing).name, "a (2).mp4")

    def test_native_download_video_and_audio_jobs(self) -> None:
        from biligo.client import PlayStreams, VideoStream, AudioStream
        from biligo.downloader import DownloadManager

        self._fake_ffmpeg_dir()

        class FakeClient:
            def __init__(self, cookie: str, timeout: float = 5.0) -> None:
                self.cookie = cookie

            def get_video_streams(self, bvid=None, aid=None, cid=0, qn=127):
                return PlayStreams(
                    quality=80,
                    accept_quality=[80],
                    videos=[VideoStream(80, "https://video.example/v.m4s", [], 1000, "avc1", 1920, 1080)],
                    audios=[AudioStream(30280, "https://audio.example/a.m4s", [], 192, "mp4a")],
                )

        def fake_download(self, urls, dest, job, progress_start, progress_span, expect_total, referer):
            dest.write_bytes(b"fake-media-" + b"x" * 16)
            return dest.stat().st_size

        def fake_ffmpeg(self, cmd, timeout):
            # cmd 最后一个参数是输出路径
            Path(cmd[-1]).write_bytes(b"merged-output")
            return 0

        with mock.patch("biligo.downloader.BilibiliClient", FakeClient), \
             mock.patch.object(DownloadManager, "_download_stream", fake_download), \
             mock.patch.object(DownloadManager, "_run_ffmpeg", fake_ffmpeg):
            jobs = self.controller.start_download_from_parse(
                self._sample_payload(), quality="1080p", out_dir=self.dir / "out"
            )
            download_id = jobs[0].id
            self.assertTrue(self.wait_polled(lambda: self.controller.downloads[download_id].status == "done"))
            job = self.controller.downloads[download_id]
            self.assertEqual(job.title, "测试视频")
            self.assertTrue(Path(job.filename).exists())
            self.assertTrue(job.filename.endswith(".mp4"))
            self.assertIn("BV1test00001", job.filename)
            self.assertEqual(job.progress, 1.0)

            audio_jobs = self.controller.start_download_from_parse(
                self._sample_payload(), quality="audio", out_dir=self.dir / "out"
            )
            audio_id = audio_jobs[0].id
            self.assertTrue(self.wait_polled(lambda: self.controller.downloads[audio_id].status == "done"))
            audio_job = self.controller.downloads[audio_id]
            self.assertTrue(audio_job.filename.endswith(".mp3"))
            self.assertTrue(Path(audio_job.filename).exists())
            self.assertEqual(audio_job.quality, "audio")

    def test_download_parse_and_cancel_api(self) -> None:
        from biligo.client import VideoInfo, VideoPage, VideoSeason
        from biligo.downloader import DownloadManager

        info = VideoInfo(
            bvid="BV1test00002",
            aid=2,
            cid=200,
            title="合集视频",
            cover="",
            duration=60,
            owner_mid=9,
            owner_name="UP",
            pages=[VideoPage(1, 200, "P1", 30), VideoPage(2, 201, "P2", 30)],
            season=VideoSeason(season_id=88, mid=9, title="测试合集", cover="", ep_count=2),
        )
        fake = mock.MagicMock()
        fake.parse_video_url.return_value = {"kind": "video", "bvid": "BV1test00002"}
        fake.get_video_info.return_value = info
        with mock.patch.object(DownloadManager, "_client_for", return_value=fake):
            parsed = self.controller.parse_video("https://www.bilibili.com/video/BV1test00002")
        self.assertEqual(parsed["video"]["title"], "合集视频")
        self.assertEqual(len(parsed["pages"]), 2)
        self.assertEqual(parsed["season"]["season_id"], 88)

class QrLoginFlowTests(unittest.TestCase):
    class Headers:
        def __init__(self, values: list[str]) -> None:
            self.values = values

        def get_all(self, name: str):
            return self.values

    def test_generate_and_poll_success(self) -> None:
        from biligo.client import BilibiliClient

        client = BilibiliClient("")
        with mock.patch.object(
            client,
            "_json",
            return_value={"code": 0, "data": {"qrcode_key": "key123", "url": "https://account.bilibili.com/scan"}},
        ):
            key, url = client.qr_login_generate()
        self.assertEqual(key, "key123")
        self.assertEqual(url, "https://account.bilibili.com/scan")

        body = json.dumps(
            {
                "code": 0,
                "data": {
                    "code": 0,
                    "message": "",
                    "refresh_token": "refresh",
                    "url": "https://passport.biligame.com/crossDomain?SESSDATA=s%2C1&bili_jct=csrf&DedeUserID=42",
                },
            }
        ).encode("utf-8")
        headers = self.Headers(["SESSDATA=s%2C1; Path=/", "bili_jct=csrf; Path=/", "DedeUserID=42; Path=/"])
        with mock.patch.object(client, "_open_with_headers", return_value=(body, headers)):
            status = client.qr_login_poll("key123")
        self.assertEqual(status.state, "success")
        self.assertIn("SESSDATA=s%2C1", status.cookie)
        self.assertIn("bili_jct=csrf", status.cookie)
        self.assertEqual(status.refresh_token, "refresh")

    def test_poll_waiting_scanned_expired(self) -> None:
        from biligo.client import BilibiliClient

        client = BilibiliClient("")
        headers = self.Headers([])
        for data_code, expected in ((86101, "waiting"), (86090, "scanned"), (86038, "expired")):
            body = json.dumps({"code": 0, "data": {"code": data_code, "message": ""}}).encode("utf-8")
            with mock.patch.object(client, "_open_with_headers", return_value=(body, headers)):
                status = client.qr_login_poll("k")
            self.assertEqual(status.state, expected)


class LivePlayInfoTests(unittest.TestCase):
    def _payload(self) -> dict:
        return {
            "code": 0,
            "data": {
                "playurl_info": {
                    "playurl": {
                        "g_qn_desc": [{"qn": 10000, "desc": "原画"}, {"qn": 400, "desc": "蓝光"}],
                        "stream": [
                            {
                                "protocol_name": "http_stream",
                                "format": [
                                    {
                                        "format_name": "flv",
                                        "codec": [
                                            {
                                                "codec_name": "avc",
                                                "current_qn": 10000,
                                                "base_url": "/live/flv?",
                                                "url_info": [{"host": "https://flv.example.com", "extra": "expires=1&sign=x"}],
                                            }
                                        ],
                                    }
                                ],
                            },
                            {
                                "protocol_name": "http_hls",
                                "format": [
                                    {
                                        "format_name": "ts",
                                        "codec": [
                                            {
                                                "codec_name": "hevc",
                                                "current_qn": 10000,
                                                "base_url": "/live/hevc.m3u8?",
                                                "url_info": [{"host": "https://hevc.example.com", "extra": "expires=1"}],
                                            },
                                            {
                                                "codec_name": "avc",
                                                "current_qn": 10000,
                                                "base_url": "/live/avc.m3u8?",
                                                "url_info": [{"host": "https://hls.example.com", "extra": "expires=1&sign=y"}],
                                            },
                                        ],
                                    }
                                ],
                            },
                        ],
                    }
                }
            },
        }

    def test_prefers_hls_avc_and_builds_url(self) -> None:
        from biligo.client import BilibiliClient

        client = BilibiliClient("")
        with mock.patch.object(client, "_json", return_value=self._payload()):
            info = client.get_live_play_info(123)
        self.assertTrue(info.available)
        self.assertEqual(info.protocol, "http_hls")
        self.assertEqual(info.format, "ts")
        self.assertEqual(info.qn_desc, "原画")
        self.assertEqual(info.url, "https://hls.example.com/live/avc.m3u8?expires=1&sign=y")

    def test_offline_returns_not_available(self) -> None:
        from biligo.client import BilibiliClient

        client = BilibiliClient("")
        with mock.patch.object(client, "_json", return_value={"code": 0, "data": {"playurl_info": None}}):
            info = client.get_live_play_info(123)
        self.assertFalse(info.available)
        self.assertIn("未开播", info.message)


if __name__ == "__main__":
    unittest.main(verbosity=2)
