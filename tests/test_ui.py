"""PySide6 界面冒烟回归（offscreen，无网络）。"""

from __future__ import annotations

import json
import os
import shutil
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("BILI_SEND_SMOKE", "1")

TEST_TMP = Path(__file__).resolve().parent / ".tmp"
GOOD_COOKIE = "SESSDATA=abc%2C123; bili_jct=deadbeef; DedeUserID=57796390"


class UiSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from PySide6.QtWidgets import QApplication

        from biligo.ui import theme

        cls.app = QApplication.instance() or QApplication([sys.argv[0]])
        cls.app.setStyle("Fusion")
        cls.app.setStyleSheet(theme.QSS)

    def setUp(self) -> None:
        from biligo.config import AppConfig, TaskConfig
        from biligo.controller import AppController
        from biligo.ui.app import MainWindow

        self.dir = TEST_TMP / f"ui_{self._testMethodName}"
        if self.dir.exists():
            shutil.rmtree(self.dir, ignore_errors=True)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.msg_a = self.dir / "a.json"
        self.msg_b = self.dir / "b.json"
        self.msg_a.write_text(json.dumps([{"msg": "任务一弹幕", "weight": 1}], ensure_ascii=False), encoding="utf-8")
        self.msg_b.write_text(json.dumps([{"msg": "任务二弹幕", "weight": 2}], ensure_ascii=False), encoding="utf-8")
        cfg = AppConfig(
            tasks=[
                TaskConfig(id="t1", name="任务一", room_id=111, cookie=GOOD_COOKIE, messages_file=str(self.msg_a)),
                TaskConfig(id="t2", name="任务二", room_id=222, cookie="", messages_file=str(self.msg_b)),
            ],
            active_task_id="t1",
        )
        self.controller = AppController(
            config=cfg, config_path=self.dir / "config.json", notify=None, save_delay=60.0
        )
        self.window = MainWindow(self.controller)
        self.app.processEvents()

    def tearDown(self) -> None:
        try:
            if self.window.live_page._playing:
                self.window.live_page.stop_stream()
            self.window._poll_timer.stop()
            self.window._tick_timer.stop()
            self.window.live_page.shutdown()
            self.controller._closing = True
            for timer in self.controller._library_timers.values():
                timer.cancel()
            if self.controller._save_timer is not None:
                self.controller._save_timer.cancel()
            self.window.deleteLater()
            self.app.processEvents()
        finally:
            shutil.rmtree(self.dir, ignore_errors=True)

    def test_rename_syncs_sidebar_and_header(self) -> None:
        self.window.name_edit.setText("新名字")
        self.window.name_edit.textEdited.emit("新名字")
        self.app.processEvents()
        self.assertEqual(self.controller.task("t1").name, "新名字")
        self.assertEqual(self.window._task_cards["t1"].title_label.text(), "新名字")
        self.assertEqual(self.window.name_edit.text(), "新名字")
        self.controller.save_now()
        saved = json.loads((self.dir / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["tasks"][0]["name"], "新名字")

    def test_switch_task_refreshes_cookie_and_library(self) -> None:
        self.assertIn("未验证", self.window.cookie_badge.text())
        self.assertIn("任务一弹幕", self.window.library_page.table.item(0, 1).text())
        self.window._select_task("t2")
        self.app.processEvents()
        self.assertIn("未填写", self.window.cookie_badge.text())
        self.assertEqual(self.window.library_page._items()[0].text, "任务二弹幕")
        self.assertEqual(self.window.name_edit.text(), "任务二")
        self.assertIn("b.json", self.window.library_page.summary_label.text())

    def test_library_add_update_delete_and_empty_save(self) -> None:
        page = self.window.library_page
        self.assertEqual(len(page._items()), 1)
        page.content_edit.setPlainText("新弹幕")
        page.weight_spin.setValue(3)
        page._on_add()
        self.app.processEvents()
        self.assertEqual([item.text for item in page._items()], ["任务一弹幕", "新弹幕"])
        page._refresh_table(select_index=1)
        page._on_selection_changed()
        page.content_edit.setPlainText("改过的弹幕")
        page._on_update()
        self.app.processEvents()
        self.assertEqual(page._items()[1].text, "改过的弹幕")
        self.controller.save_library_now("t1")
        saved = json.loads(self.msg_a.read_text(encoding="utf-8"))
        self.assertEqual([entry["msg"] for entry in saved], ["任务一弹幕", "改过的弹幕"])

    def test_source_switch_updates_visible_stack(self) -> None:
        page = self.window.send_page
        page.source_buttons["novel"].click()
        self.app.processEvents()
        self.assertEqual(self.controller.task("t1").source, "novel")
        self.assertEqual(page.source_stack.currentIndex(), 1)
        page.source_buttons["repeat"].click()
        self.app.processEvents()
        self.assertEqual(self.controller.task("t1").source, "repeat")
        self.assertEqual(page.source_stack.currentIndex(), 2)
        page.source_buttons["pool"].click()
        self.app.processEvents()
        self.assertEqual(page.source_stack.currentIndex(), 0)

    def test_qr_render(self) -> None:
        from biligo.ui.dialogs.qr_login import render_qr

        pix = render_qr("https://account.bilibili.com/h5/account-h5/scan-web?qrcode_key=abc123")
        self.assertFalse(pix.isNull())
        self.assertGreater(pix.width(), 100)

    def test_live_placeholder_and_navigation(self) -> None:
        self.window._switch_page(4)
        self.app.processEvents()
        self.assertEqual(self.window.stack.currentIndex(), 4)
        self.assertIn("播放直播", self.window.live_page.play_btn.text())
        self.window._switch_page(0)
        self.app.processEvents()
        self.assertEqual(self.window.stack.currentIndex(), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
