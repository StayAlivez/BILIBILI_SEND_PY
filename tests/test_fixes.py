"""回归测试：空白窗口、迷你窗、直播间号、独立消息库、打开目录权限修复。"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TEST_TMP = Path(__file__).resolve().parent / ".tmp"
GOOD_COOKIE = "SESSDATA=abc%2C123; bili_jct=deadbeef; DedeUserID=57796390"


def _case_dir(name: str) -> Path:
    TEST_TMP.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=f"{name}_", dir=TEST_TMP))


class TaskFixBase(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = _case_dir(f"{type(self).__name__}_{self._testMethodName}")
        self.msg_a = self.dir / "a.json"
        self.msg_b = self.dir / "b.json"
        self.msg_a.write_text(json.dumps([{"msg": "A消息", "weight": 1}], ensure_ascii=False), encoding="utf-8")
        self.msg_b.write_text(json.dumps([{"msg": "B消息", "weight": 2}], ensure_ascii=False), encoding="utf-8")
        from biligo.config import AppConfig, TaskConfig
        from biligo.controller import AppController

        cfg = AppConfig(
            tasks=[
                TaskConfig(id="t1", name="任务一", room_id=111, cookie=GOOD_COOKIE, messages_file=str(self.msg_a)),
                TaskConfig(id="t2", name="任务二", room_id=222, cookie="", messages_file=str(self.msg_b)),
            ],
            active_task_id="t1",
        )
        self.events: list[tuple[str, dict]] = []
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
        shutil.rmtree(self.dir, ignore_errors=True)


class TaskRoomLibraryTests(TaskFixBase):
    def test_new_task_uses_given_room_and_gets_independent_library(self) -> None:
        from biligo.messages import MessageItem, load_messages

        active = self.controller.task("t1")
        task = self.controller.add_task(None, name="新任务", room_id=888)
        self.assertEqual(task.name, "新任务")
        self.assertEqual(task.room_id, 888)
        # 不再复制模板任务的 Cookie
        self.assertEqual(task.cookie, "")
        self.assertEqual(task.account_id, "")
        # 独立消息库，内容从当前任务复制
        self.assertNotEqual(task.messages_file, active.messages_file)
        new_path = task.messages_path
        self.assertTrue(new_path.exists())
        self.assertEqual([item.text for item in load_messages(new_path)], ["A消息"])
        # 修改新任务消息库不影响原任务文件
        self.controller.set_library_items(task.id, [MessageItem("仅新任务")])
        self.assertTrue(self.controller.save_library_now(task.id))
        self.assertEqual([item.text for item in load_messages(new_path)], ["仅新任务"])
        self.assertEqual([item.text for item in load_messages(self.msg_a)], ["A消息"])

    def test_new_task_can_bind_account(self) -> None:
        account = self.controller.add_account("小号", GOOD_COOKIE, verify=False)
        task = self.controller.add_task(None, name="绑定账号", room_id=999, account_id=account.id)
        self.assertEqual(task.account_id, account.id)
        self.assertEqual(task.cookie, GOOD_COOKIE)
        self.assertEqual(task.room_id, 999)

    def test_new_task_rejects_invalid_room_id(self) -> None:
        with self.assertRaises(ValueError):
            self.controller.add_task(None, room_id="abc")
        with self.assertRaises(ValueError):
            self.controller.add_task(None, room_id=0)

    def test_duplicate_task_clones_library_without_sharing(self) -> None:
        from biligo.messages import MessageItem, load_messages

        dup = self.controller.copy_task("t1")
        self.assertIsNotNone(dup)
        self.assertNotEqual(dup.messages_file, self.controller.task("t1").messages_file)
        self.assertEqual([item.text for item in load_messages(dup.messages_path)], ["A消息"])
        self.controller.set_library_items("t1", [MessageItem("改A")])
        self.controller.save_library_now("t1")
        self.assertEqual([item.text for item in load_messages(dup.messages_path)], ["A消息"])
        self.assertEqual(dup.room_id, 111)
        self.assertEqual(dup.cookie, GOOD_COOKIE)

    def test_change_room_id_resets_room_info_and_cache(self) -> None:
        task = self.controller.task("t1")
        task.room_title = "旧标题"
        task.anchor_name = "旧主播"
        task.room_area = "旧分区"
        task.room_live_status = 1
        task.room_online = 123
        self.controller._dm_cache[("t1", 111, "x")] = "cached"  # noqa: SLF001
        ok, errors = self.controller.update_task("t1", {"room_id": 333})
        self.assertTrue(ok, errors)
        self.assertEqual(task.room_id, 333)
        self.assertEqual([task.room_title, task.anchor_name, task.room_area], ["", "", ""])
        self.assertEqual(task.room_live_status, 0)
        self.assertEqual(task.room_online, 0)
        self.assertFalse(any(key[0] == "t1" for key in self.controller._dm_cache))  # noqa: SLF001
        # 非法房间号不修改原值
        ok, errors = self.controller.update_task("t1", {"room_id": "abc"})
        self.assertFalse(ok)
        self.assertIn("room_id", errors)
        self.assertEqual(task.room_id, 333)

    def test_room_change_blocked_while_recording(self) -> None:
        with mock.patch.object(self.controller.recorder, "active_for_task", return_value=object()):
            ok, errors = self.controller.update_task("t1", {"room_id": 444})
        self.assertFalse(ok)
        self.assertIn("room_id", errors)
        self.assertEqual(self.controller.task("t1").room_id, 111)

    def test_clone_library_creates_new_file_and_switch_reloads(self) -> None:
        from biligo.messages import load_messages

        path = self.controller.clone_task_library("t2")
        self.assertIsNotNone(path)
        assert path is not None
        self.assertTrue(path.exists())
        task = self.controller.task("t2")
        self.assertNotEqual(task.messages_file, str(self.msg_b))
        self.assertEqual([item.text for item in load_messages(path)], ["B消息"])
        # 旧文件保持不变
        self.assertEqual([item.text for item in load_messages(self.msg_b)], ["B消息"])
        # 切换回任务一文件，消息库立即重载
        ok, errors = self.controller.update_task("t2", {"messages_file": str(self.msg_a)})
        self.assertTrue(ok, errors)
        self.assertEqual([item.text for item in self.controller.library_state("t2").items], ["A消息"])
        from biligo.config import resolve_path

        # 指向非法 JSON 时拒绝切换
        bad = self.dir / "bad.json"
        bad.write_text("{not json", encoding="utf-8")
        ok, errors = self.controller.update_task("t2", {"messages_file": str(bad)})
        self.assertFalse(ok)
        self.assertIn("messages_file", errors)
        self.assertEqual(resolve_path(self.controller.task("t2").messages_file), self.msg_a.resolve())
        # 非 .json 文件拒绝
        txt = self.dir / "note.txt"
        txt.write_text("[]", encoding="utf-8")
        ok, errors = self.controller.update_task("t2", {"messages_file": str(txt)})
        self.assertFalse(ok)
        self.assertIn("messages_file", errors)


class OpenPathTests(unittest.TestCase):
    def test_open_path_uses_explorer_for_directory(self) -> None:
        from biligo import server as server_mod

        folder = Path(tempfile.mkdtemp(prefix="open_dir_", dir=TEST_TMP if TEST_TMP.exists() else None))
        try:
            with mock.patch.object(server_mod, "is_low_integrity", return_value=False), \
                 mock.patch.object(server_mod.subprocess, "Popen") as popen:
                server_mod.open_path_with_system(folder)
                popen.assert_called_once_with(["explorer.exe", str(folder)])
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def test_open_path_in_low_integrity_does_not_spawn_explorer(self) -> None:
        from biligo import server as server_mod

        folder = Path(tempfile.mkdtemp(prefix="open_low_", dir=TEST_TMP if TEST_TMP.exists() else None))
        try:
            with mock.patch.object(server_mod, "is_low_integrity", return_value=True), \
                 mock.patch.object(server_mod.subprocess, "Popen") as popen:
                with self.assertRaises(PermissionError):
                    server_mod.open_path_with_system(folder)
                popen.assert_not_called()
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def test_open_path_selects_file_in_explorer(self) -> None:
        from biligo import server as server_mod

        TEST_TMP.mkdir(parents=True, exist_ok=True)
        folder = Path(tempfile.mkdtemp(prefix="open_file_", dir=TEST_TMP))
        try:
            target = folder / "video.mp4"
            target.write_bytes(b"x")
            with mock.patch.object(server_mod, "is_low_integrity", return_value=False), \
                 mock.patch.object(server_mod.subprocess, "Popen") as popen:
                server_mod.open_path_with_system(target)
                popen.assert_called_once_with(["explorer.exe", "/select,", str(target)])
        finally:
            shutil.rmtree(folder, ignore_errors=True)


class LauncherProfileTests(unittest.TestCase):
    def setUp(self) -> None:
        TEST_TMP.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(prefix="edge_profiles_", dir=TEST_TMP))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_unique_profiles_under_localappdata_and_stale_cleanup(self) -> None:
        from biligo import launcher

        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.tmp)}, clear=False):
            p1 = launcher.new_profile_dir(False)
            p2 = launcher.new_profile_dir(False)
            m1 = launcher.new_profile_dir(True)
            self.assertNotEqual(p1, p2)
            self.assertNotEqual(p1, m1)
            for folder in (p1, p2, m1):
                self.assertTrue(folder.is_dir())
                self.assertTrue(str(folder).startswith(str(self.tmp)))
            # 固定配置目录即使很久没更新也不能被当临时目录回收
            stable = launcher.stable_profile_dir(False, 17310)
            old = time.time() - 100000
            os.utime(stable, (old, old))
            # 模拟上一次已退出实例遗留的目录（PID 已不存在）
            dead = launcher.profile_root() / "main-999999-1700000000-deadbeef"
            dead.mkdir()
            with mock.patch.object(launcher, "_pid_alive", side_effect=lambda pid: pid == os.getpid()), \
                 mock.patch.object(launcher.shutil, "rmtree") as rmtree, \
                 mock.patch.object(launcher.time, "sleep"):
                launcher.cleanup_stale_profiles(max_age_hours=12)
            removed = {Path(call.args[0]).name for call in rmtree.call_args_list}
            self.assertIn(dead.name, removed)
            # 当前进程创建的 profile 不清理（可能在用）
            self.assertNotIn(p1.name, removed)
            self.assertNotIn(p2.name, removed)
            self.assertNotIn(m1.name, removed)
            self.assertNotIn(stable.name, removed)

    def test_launch_window_adds_no_sandbox_only_when_low_integrity(self) -> None:
        from biligo import launcher

        def fake_popen(cmd, **kwargs):
            proc = mock.MagicMock()
            proc.pid = 4321
            proc.poll.return_value = None
            return proc

        with mock.patch.object(launcher, "find_edge", return_value="msedge.exe"), \
             mock.patch.object(launcher, "profile_root", return_value=self.tmp), \
             mock.patch.object(launcher.subprocess, "Popen", side_effect=fake_popen) as popen:
            with mock.patch.object(launcher, "is_low_integrity", return_value=True):
                launcher.launch_window("http://127.0.0.1:17310/", mini=False, slot=17310)
            cmd_low = popen.call_args.args[0]
            self.assertIn("--no-sandbox", cmd_low)
            self.assertIn("--test-type", cmd_low)
            with mock.patch.object(launcher, "is_low_integrity", return_value=False):
                launcher.launch_window("http://127.0.0.1:17310/", mini=False, slot=17310)
            cmd_normal = popen.call_args.args[0]
            self.assertNotIn("--no-sandbox", cmd_normal)
            self.assertNotIn("--test-type", cmd_normal)

    def test_open_external_prefers_edge_then_default_browser(self) -> None:
        from biligo import launcher

        with mock.patch.object(launcher, "find_edge", return_value="msedge.exe"), \
             mock.patch.object(launcher.subprocess, "Popen") as popen:
            self.assertTrue(launcher.open_external("http://127.0.0.1:17310/"))
            self.assertEqual(popen.call_args.args[0], ["msedge.exe", "http://127.0.0.1:17310/"])
        with mock.patch.object(launcher, "find_edge", return_value=None), \
             mock.patch.object(launcher.webbrowser, "open", return_value=True) as wb:
            self.assertTrue(launcher.open_external("http://127.0.0.1:17310/"))
            wb.assert_called_once_with("http://127.0.0.1:17310/")

    def test_launch_window_uses_stable_profile_and_fresh_retry(self) -> None:
        from biligo import launcher

        procs: list[mock.MagicMock] = []

        def fake_popen(cmd, **kwargs):
            proc = mock.MagicMock()
            proc.pid = 1000 + len(procs)
            proc.poll.return_value = None
            procs.append(proc)
            return proc

        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.tmp)}, clear=False), \
             mock.patch.object(launcher, "find_edge", return_value="msedge.exe"), \
             mock.patch.object(launcher, "profile_root", return_value=self.tmp), \
             mock.patch.object(launcher, "_kill_profile_processes") as killer, \
             mock.patch.object(launcher.subprocess, "Popen", side_effect=fake_popen) as popen:
            first = launcher.launch_window("http://127.0.0.1:17310/", mini=False, slot=17310)
            # 首次创建固定配置目录时无需清理旧进程
            killer.assert_not_called()
            second = launcher.launch_window("http://127.0.0.1:17310/?mini=1&w=abc", mini=True, slot=17310)
            # 主/迷你窗配置目录不同，且已有配置目录再次启动时先清掉同目录残留进程
            self.assertIs(first, procs[0])
            self.assertIs(second, procs[1])
            cmd1 = popen.call_args_list[0].args[0]
            cmd2 = popen.call_args_list[1].args[0]
            prof1 = Path([arg for arg in cmd1 if arg.startswith("--user-data-dir=")][0].split("=", 1)[1])
            prof2 = Path([arg for arg in cmd2 if arg.startswith("--user-data-dir=")][0].split("=", 1)[1])
            self.assertEqual(prof1.name, "profile-main-17310")
            self.assertEqual(prof2.name, "profile-mini-17310")
            self.assertTrue(prof1.is_dir())
            self.assertTrue(prof2.is_dir())
            self.assertIn("--disable-background-mode", cmd1)
            self.assertIn("--disable-background-networking", cmd1)
            self.assertIn("--app=http://127.0.0.1:17310/", cmd1)
            # 同一个固定配置目录再次启动（如重新打开窗口）会先清理残留 Edge 进程
            launcher.launch_window("http://127.0.0.1:17310/", mini=False, slot=17310)
            killer.assert_any_call(prof1)

            # 固定配置目录关闭时只杀进程、不删除（保留预热加速下次启动）
            procs[0].poll.return_value = 0
            with mock.patch.object(launcher, "_schedule_profile_cleanup") as cleaner, \
                 mock.patch.object(launcher, "_kill_profile_processes") as close_killer:
                launcher.close_process_tree(first)
            close_killer.assert_called_once_with(prof1)
            cleaner.assert_not_called()

            # 兜底重试使用一次性临时配置目录，关闭后需要清理
            fresh = launcher.launch_window("http://127.0.0.1:17310/", mini=False, fresh=True, slot=17310)
            cmd3 = popen.call_args_list[-1].args[0]
            prof3 = Path([arg for arg in cmd3 if arg.startswith("--user-data-dir=")][0].split("=", 1)[1])
            self.assertNotEqual(prof3.name, prof1.name)
            self.assertTrue(prof3.name.startswith("main-"))
            fresh.poll.return_value = 0
            with mock.patch.object(launcher, "_schedule_profile_cleanup") as fresh_cleaner, \
                 mock.patch.object(launcher, "_kill_profile_processes"):
                launcher.close_process_tree(fresh)
            fresh_cleaner.assert_called_once_with(prof3)


class ServerFixTests(TaskFixBase):
    def setUp(self) -> None:
        super().setUp()
        from biligo.server import AppServer

        self.server = AppServer(self.controller, port=0)
        self.port = self.server.start()
        self.base = f"http://127.0.0.1:{self.port}"

    def tearDown(self) -> None:
        try:
            self.server.close()
        except Exception:
            pass
        super().tearDown()

    def _request(self, path: str, data=None, method: str = "GET"):
        body = json.dumps(data or {}).encode("utf-8") if data is not None else None
        headers = {"Content-Type": "application/json"} if body is not None else {}
        req = urllib.request.Request(self.base + path, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                raw = resp.read()
                return resp.status, raw
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def test_add_task_api_accepts_room_and_creates_library(self) -> None:
        from biligo.messages import load_messages

        from biligo.config import resolve_path

        status, raw = self._request(
            "/api/tasks", {"action": "add", "name": "API 新任务", "room_id": 777}, "POST"
        )
        self.assertEqual(status, 200)
        payload = json.loads(raw)
        self.assertTrue(payload["ok"])
        task = payload["task"]
        self.assertEqual(task["room_id"], 777)
        self.assertEqual(task["name"], "API 新任务")
        self.assertEqual(task["cookie"], "")
        self.assertNotEqual(task["messages_file"], self.controller.task("t1").messages_file)
        new_path = resolve_path(task["messages_file"])
        self.assertTrue(new_path.exists())
        self.assertEqual([item.text for item in load_messages(new_path)], ["A消息"])
        # 非法房间号返回明确错误
        status, raw = self._request("/api/tasks", {"action": "add", "room_id": "abc"}, "POST")
        self.assertEqual(status, 400)
        self.assertFalse(json.loads(raw)["ok"])

    def test_library_clone_api(self) -> None:
        status, raw = self._request("/api/tasks/t2/library/clone", {}, "POST")
        self.assertEqual(status, 200)
        payload = json.loads(raw)
        self.assertTrue(payload["ok"])
        path = Path(payload["path"])
        self.assertTrue(path.exists())
        from biligo.config import resolve_path

        self.assertEqual(resolve_path(payload["task"]["messages_file"]), path.resolve())
        status, raw = self._request("/api/tasks/t2/library")
        self.assertEqual(len(json.loads(raw)["items"]), 1)
        self.assertEqual(json.loads(raw)["items"][0]["msg"], "B消息")

    def test_open_directory_api_does_not_use_startfile(self) -> None:
        from biligo import server as server_mod

        with mock.patch.object(server_mod, "open_path_with_system") as opener:
            status, raw = self._request("/api/system/open", {"target": "downloads"}, "POST")
            self.assertEqual(status, 200)
            self.assertTrue(json.loads(raw)["ok"])
            self.assertTrue(opener.call_count == 1)
            self.assertTrue(opener.call_args.args[0].is_dir())
            # 文件已被删除时退回打开所在目录
            missing = self.dir / "gone.mp4"
            status, raw = self._request("/api/system/open", {"path": str(missing)}, "POST")
            self.assertEqual(status, 200)
            self.assertEqual(Path(opener.call_args.args[0]), self.dir)
            status, _ = self._request("/api/system/open", {"target": "unknown"}, "POST")
            self.assertEqual(status, 404)

    def test_fs_list_has_writable_roots_and_permission_message(self) -> None:
        status, raw = self._request("/api/fs/list?path=")
        self.assertEqual(status, 200)
        names = [root["name"] for root in json.loads(raw)["roots"]]
        self.assertIn("应用目录", names)
        self.assertIn("下载目录", names)
        # 模拟无权限目录
        from biligo import server as server_mod

        with mock.patch.object(Path, "iterdir", side_effect=PermissionError(13, "拒绝访问")):
            status, raw = self._request("/api/fs/list?path=" + urllib.parse.quote(str(self.dir)))
        self.assertEqual(status, 403)
        self.assertIn("没有权限", json.loads(raw)["error"])

    def test_health_endpoint_reports_app_and_version(self) -> None:
        from biligo import __version__

        status, raw = self._request("/api/health")
        data = json.loads(raw)
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["app"], "BiliGo")
        self.assertEqual(data["version"], __version__)
        self.assertEqual(data["port"], self.port)

    def test_mini_ping_token_tracking(self) -> None:
        status, _ = self._request("/api/ping?mini=1&w=mini42", {}, "POST")
        self.assertEqual(status, 200)
        self.assertTrue(self.server.mini_token_seen("mini42"))
        self.assertFalse(self.server.mini_token_seen("other"))

    def test_ping_not_blocked_by_api_lock(self) -> None:
        # 即使其它接口正持有全局 API 锁（慢操作），心跳也必须立刻返回
        self.server.api_lock.acquire()
        try:
            req = urllib.request.Request(
                self.base + "/api/ping?mini=1&w=locktoken",
                data=b"{}",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                self.assertEqual(resp.status, 200)
        finally:
            self.server.api_lock.release()
        self.assertTrue(self.server.mini_token_seen("locktoken"))

    def test_ping_keepalive_does_not_corrupt_next_request(self) -> None:
        import http.client

        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("POST", "/api/ping", body="{}", headers={"Content-Type": "application/json"})
            first = conn.getresponse()
            first.read()
            self.assertEqual(first.status, 200)
            # 复用同一条 TCP 连接请求静态资源，不能被上一次心跳的请求体污染成 501
            conn.request("GET", "/static/js/core.js")
            second = conn.getresponse()
            body = second.read()
            self.assertEqual(second.status, 200)
            self.assertGreater(len(body), 1000)
        finally:
            conn.close()

    def test_auto_exit_tolerates_quiet_mini_and_exits_when_client_gone(self) -> None:
        self.server.auto_exit = True
        self.server._had_client = True
        # 迷你窗单独在用时：SSE 为空但心跳仍在，不能误退出
        self.server._last_heartbeat = time.time() - 5
        self.server._last_sse_empty = time.time() - 100
        time.sleep(0.35)
        self.assertFalse(self.server.stop_requested)
        # 窗口真的关掉后：无 SSE 且心跳停止超过 30 秒才退出
        self.server._last_heartbeat = time.time() - 60
        self.server._last_sse_empty = time.time() - 60
        for _ in range(40):
            if self.server.stop_requested:
                break
            time.sleep(0.05)
        self.assertTrue(self.server.stop_requested)

    def test_auto_exit_waits_longer_for_first_client(self) -> None:
        self.server.auto_exit = True
        self.server._started_at = time.time() - 160
        for _ in range(40):
            if self.server.stop_requested:
                break
            time.sleep(0.05)
        self.assertTrue(self.server.stop_requested)


if __name__ == "__main__":
    unittest.main(verbosity=2)
