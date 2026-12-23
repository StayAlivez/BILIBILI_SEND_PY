"""BiliGo 主窗口：侧边任务栏 + 顶部任务栏 + 六个功能页。"""

from __future__ import annotations

import logging
import os
import sys
import time
from typing import Any

from PySide6.QtCore import QObject, QTimer, Qt, Signal
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..config import APP_NAME, SOURCE_LABELS, ensure_runtime_dirs
from ..controller import AppController, RuntimeInfo
from ..logbus import LOG_QUEUE
from . import theme
from .dialogs.qr_login import QrLoginDialog
from .pages.download_page import DownloadPage
from .pages.emoticon_page import EmoticonPage
from .pages.history_page import HistoryPage
from .pages.library_page import LibraryPage
from .pages.live_page import LivePage
from .pages.log_page import LogPage
from .pages.send_page import SendPage
from .widgets import Badge, TaskCard, account_short_text, button, clear_layout, cookie_badge_text, set_invalid

log = logging.getLogger(__name__)

PAGE_NAMES = ["发送", "消息库", "表情", "直播弹幕", "直播观看", "视频下载", "运行日志"]


class _Bridge(QObject):
    event = Signal(str, dict)


class ToastLabel(QLabel):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setWordWrap(False)
        self.hide()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)

    def popup(self, message: str, level: str = "info") -> None:
        colors = {
            "success": ("#ECFDF3", "#067647", "#ABEFC6"),
            "warning": ("#FFFAEB", "#B54708", "#FEDF89"),
            "error": ("#FEF3F2", "#B42318", "#FECDCA"),
            "info": ("#1F2329", "#FFFFFF", "#1F2329"),
        }
        bg, fg, border = colors.get(level, colors["info"])
        self.setStyleSheet(
            f"QLabel {{ background: {bg}; color: {fg}; border: 1px solid {border};"
            " border-radius: 10px; padding: 9px 16px; font-size: 13px; font-weight: 600; }"
        )
        self.setText(message)
        self.adjustSize()
        self.reposition()
        self.show()
        self.raise_()
        self._timer.start(2800)

    def reposition(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        self.move(max(16, parent.width() - self.width() - 28), 86)


class MainWindow(QMainWindow):
    def __init__(self, controller: AppController | None = None) -> None:
        super().__init__()
        self._loading_header = False
        self._header_error = ""
        self._detecting = ""
        self._closing = False
        self.bridge = _Bridge()
        self.bridge.event.connect(self._on_event)
        if controller is None:
            controller = AppController(notify=lambda event, payload: self.bridge.event.emit(event, payload))
        self.controller = controller
        self.controller._notify = lambda event, payload: self.bridge.event.emit(event, payload)  # noqa: SLF001

        self._task_cards: dict[str, TaskCard] = {}
        self._nav_buttons: list[QPushButton] = []

        self.setWindowTitle("BiliGo · 直播弹幕助手")
        self.setWindowIcon(QIcon(theme.app_logo(64)))
        self.resize(1360, 880)
        self.setMinimumSize(1140, 740)
        self._build_ui()
        self._rebuild_task_cards()
        self._select_initial()

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(80)
        self._poll_timer.timeout.connect(self._poll)
        self._poll_timer.start()
        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(250)
        self._tick_timer.timeout.connect(self._tick)
        self._tick_timer.start()
        self.toast = ToastLabel(self.centralWidget())
        if os.environ.get("BILI_SEND_SMOKE") != "1":
            QTimer.singleShot(250, self.controller.verify_all_cookies)

    # ------------------------------------------------------------------ 构建
    def _build_ui(self) -> None:
        central = QWidget()
        central.setObjectName("centralRoot")
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        sidebar = self._build_sidebar()
        root.addWidget(sidebar)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)
        right_layout.addWidget(self._build_header())
        right_layout.addWidget(self._build_nav())
        self.stack = QStackedWidget()
        self.send_page = SendPage(self.controller)
        self.send_page.navigate_library.connect(lambda: self._switch_page(1))
        self.library_page = LibraryPage(self.controller)
        self.emoticon_page = EmoticonPage(self.controller)
        self.history_page = HistoryPage(self.controller)
        self.live_page = LivePage(self.controller)
        self.download_page = DownloadPage(self.controller)
        self.log_page = LogPage(self.controller)
        self.pages = [
            self.send_page,
            self.library_page,
            self.emoticon_page,
            self.history_page,
            self.live_page,
            self.download_page,
            self.log_page,
        ]
        for page in self.pages:
            self.stack.addWidget(page)
        right_layout.addWidget(self.stack, 1)
        right_layout.addWidget(self._build_footer())
        root.addWidget(right, 1)
        self._switch_page(0, initial=True)

    def _build_sidebar(self) -> QFrame:
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(268)
        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(14, 16, 14, 12)
        layout.setSpacing(10)

        brand = QHBoxLayout()
        brand.setSpacing(10)
        logo = QLabel()
        logo.setPixmap(theme.app_logo(38))
        logo.setFixedSize(38, 38)
        brand.addWidget(logo)
        brand_text = QVBoxLayout()
        brand_text.setSpacing(0)
        title = QLabel("BiliGo")
        title.setObjectName("brandTitle")
        subtitle = QLabel("B 站直播弹幕工作台")
        subtitle.setObjectName("brandSubtitle")
        brand_text.addWidget(title)
        brand_text.addWidget(subtitle)
        brand.addLayout(brand_text)
        brand.addStretch(1)
        layout.addLayout(brand)

        self.search_edit = QLineEdit()
        self.search_edit.setObjectName("searchEdit")
        self.search_edit.setPlaceholderText("搜索任务名称 / 房间号…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(lambda _t: self._rebuild_task_cards())
        layout.addWidget(self.search_edit)

        label_row = QHBoxLayout()
        lbl = QLabel("直播任务")
        lbl.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: 12px; font-weight: 700;")
        label_row.addWidget(lbl)
        label_row.addStretch(1)
        self.task_count_label = QLabel("")
        self.task_count_label.setObjectName("hintLabel")
        label_row.addWidget(self.task_count_label)
        layout.addLayout(label_row)

        self.task_scroll = QScrollArea()
        self.task_scroll.setWidgetResizable(True)
        self.task_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.task_scroll.setObjectName("taskScroll")
        self.task_container = QWidget()
        self.task_vbox = QVBoxLayout(self.task_container)
        self.task_vbox.setContentsMargins(0, 0, 2, 0)
        self.task_vbox.setSpacing(4)
        self.task_vbox.addStretch(1)
        self.task_scroll.setWidget(self.task_container)
        layout.addWidget(self.task_scroll, 1)

        self.new_task_btn = button("＋  新建任务", "primaryButton")
        self.new_task_btn.clicked.connect(self._new_task)
        layout.addWidget(self.new_task_btn)
        small_row = QHBoxLayout()
        small_row.setSpacing(8)
        self.copy_task_btn = button("复制当前", "ghostButton")
        self.copy_task_btn.clicked.connect(self._copy_task)
        self.delete_task_btn = button("删除当前", "ghostButton")
        self.delete_task_btn.clicked.connect(self._delete_task)
        small_row.addWidget(self.copy_task_btn, 1)
        small_row.addWidget(self.delete_task_btn, 1)
        layout.addLayout(small_row)
        return sidebar

    def _build_header(self) -> QFrame:
        header = QFrame()
        header.setObjectName("headerBar")
        layout = QVBoxLayout(header)
        layout.setContentsMargins(22, 12, 22, 10)
        layout.setSpacing(6)
        row1 = QHBoxLayout()
        row1.setSpacing(8)
        self.name_edit = QLineEdit()
        self.name_edit.setObjectName("titleEdit")
        self.name_edit.setPlaceholderText("任务名（留空用房间号）")
        self.name_edit.setMaxLength(40)
        self.name_edit.setFixedWidth(250)
        self.name_edit.textEdited.connect(self._on_name_edited)
        row1.addWidget(self.name_edit)
        self.live_badge = Badge("未检测", "gray")
        row1.addWidget(self.live_badge)
        self.room_title_mini = QLabel("")
        self.room_title_mini.setObjectName("mutedLabel")
        row1.addWidget(self.room_title_mini, 1)
        self.all_stop_btn = button("全部停止", "ghostButton")
        self.all_stop_btn.clicked.connect(self._stop_all)
        row1.addWidget(self.all_stop_btn)
        self.all_start_btn = button("全部启动", "ghostButton")
        self.all_start_btn.clicked.connect(self._start_all)
        row1.addWidget(self.all_start_btn)
        self.start_btn = button("▶  开始发送", "primaryButton")
        self.start_btn.clicked.connect(self._start_active)
        row1.addWidget(self.start_btn)
        self.stop_btn = button("■  停止", "dangerButton")
        self.stop_btn.clicked.connect(self._stop_active)
        row1.addWidget(self.stop_btn)
        layout.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(8)
        room_lbl = QLabel("房间号")
        room_lbl.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: 13px;")
        row2.addWidget(room_lbl)
        self.room_edit = QLineEdit()
        self.room_edit.setFixedWidth(105)
        self.room_edit.setPlaceholderText("直播间号")
        self.room_edit.textEdited.connect(self._on_room_edited)
        self.room_edit.returnPressed.connect(self._detect)
        row2.addWidget(self.room_edit)
        self.detect_btn = button("检测直播间 / 权限", "outlineBlueButton")
        self.detect_btn.clicked.connect(self._detect)
        row2.addWidget(self.detect_btn)
        sep = QFrame()
        sep.setFixedSize(1, 22)
        sep.setStyleSheet(f"background: {theme.BORDER};")
        row2.addWidget(sep)
        self.cookie_badge = Badge("○ 未填写 Cookie", "gray")
        row2.addWidget(self.cookie_badge)
        self.cookie_detail = QLabel("")
        self.cookie_detail.setObjectName("mutedLabel")
        row2.addWidget(self.cookie_detail, 1)
        self.verify_btn = button("验证", "ghostButton")
        self.verify_btn.clicked.connect(self._verify_cookie)
        row2.addWidget(self.verify_btn)
        self.qr_btn = button("扫码登录", "outlinePinkButton")
        self.qr_btn.clicked.connect(self._qr_login)
        row2.addWidget(self.qr_btn)
        layout.addLayout(row2)

        self.header_error = QLabel("")
        self.header_error.setObjectName("errorLabel")
        self.header_error.hide()
        layout.addWidget(self.header_error)
        return header

    def _build_nav(self) -> QFrame:
        nav = QFrame()
        nav.setStyleSheet(f"QFrame {{ background: {theme.CARD}; border-bottom: 1px solid {theme.BORDER}; }}")
        layout = QHBoxLayout(nav)
        layout.setContentsMargins(16, 0, 16, 0)
        layout.setSpacing(2)
        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        for index, name in enumerate(PAGE_NAMES):
            btn = QPushButton(name)
            btn.setObjectName("navButton")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _checked=False, i=index: self._switch_page(i))
            self.nav_group.addButton(btn)
            self._nav_buttons.append(btn)
            layout.addWidget(btn)
        layout.addStretch(1)
        self.nav_hint = QLabel("")
        self.nav_hint.setObjectName("hintLabel")
        layout.addWidget(self.nav_hint)
        return nav

    def _build_footer(self) -> QFrame:
        footer = QFrame()
        footer.setObjectName("statusbar")
        footer.setFixedHeight(34)
        layout = QHBoxLayout(footer)
        layout.setContentsMargins(18, 0, 18, 0)
        layout.setSpacing(10)
        self.footer_state = QLabel("○ 已停止")
        self.footer_state.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 12px; font-weight: 600;")
        layout.addWidget(self.footer_state)
        self.footer_stats = QLabel("已发送 0 · 成功 0 · 失败 0")
        self.footer_stats.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: 12px;")
        layout.addWidget(self.footer_stats)
        self.footer_countdown = QLabel("下次发送：—")
        self.footer_countdown.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: 12px;")
        layout.addWidget(self.footer_countdown)
        self.footer_running = QLabel("")
        self.footer_running.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 12px;")
        layout.addWidget(self.footer_running)
        layout.addStretch(1)
        version = QLabel(f"BiliGo v{__version__} · 内置 Python {sys.version.split()[0]} · PySide6")
        version.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 11px;")
        layout.addWidget(version)
        return footer

    # ------------------------------------------------------------------ 侧边任务
    def _filtered_tasks(self):
        keyword = self.search_edit.text().strip().lower()
        tasks = self.controller.tasks()
        if not keyword:
            return tasks
        return [
            task
            for task in tasks
            if keyword in task.display_name.lower()
            or keyword in str(task.room_id)
            or keyword in task.room_title.lower()
            or keyword in task.anchor_name.lower()
        ]

    def _rebuild_task_cards(self) -> None:
        while self.task_vbox.count():
            item = self.task_vbox.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._task_cards.clear()
        tasks = self._filtered_tasks()
        active_id = self.controller.active_task_id()
        for task in tasks:
            card = TaskCard(task)
            card.clicked.connect(self._select_task)
            card.set_selected(task.id == active_id)
            self._task_cards[task.id] = card
            self.task_vbox.addWidget(card)
        if not tasks:
            empty = QLabel("没有匹配的任务")
            empty.setObjectName("mutedLabel")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setStyleSheet(f"color: {theme.TEXT_MUTED}; padding: 24px;")
            self.task_vbox.addWidget(empty)
        self.task_vbox.addStretch(1)
        self.task_count_label.setText(f"{len(self.controller.tasks())} 个")
        self._update_all_cards()

    def _update_card(self, task_id: str) -> None:
        card = self._task_cards.get(task_id)
        task = self.controller.task(task_id)
        if card is None or task is None:
            return
        runtime = self.controller.runtime(task_id)
        status_text = "已停止"
        running = False
        if runtime:
            if runtime.runner.running:
                running = True
                status_text = "运行中"
            elif runtime.status == "stopped" and runtime.error:
                status_text = "异常停止"
            elif runtime.status == "stopped" and runtime.completed:
                status_text = "已播完"
        cookie = self.controller.cookie_state(task_id)
        account = account_short_text(cookie, bool(task.cookie))
        card.set_data(task, cookie, running, status_text, account)

    def _update_all_cards(self) -> None:
        for task_id in list(self._task_cards):
            self._update_card(task_id)
        active = self.controller.active_task_id()
        for task_id, card in self._task_cards.items():
            card.set_selected(task_id == active)

    def _select_task(self, task_id: str) -> None:
        if not self.controller.set_active_task(task_id):
            return
        self._update_all_cards()

    def _select_initial(self) -> None:
        task = self.controller.active_task()
        self._refresh_header()
        self._apply_task_to_pages(task.id)
        self._update_footer()

    def _apply_task_to_pages(self, task_id: str) -> None:
        for page in self.pages:
            page.on_event("task_selected", {"task_id": task_id})

    # ------------------------------------------------------------------ 顶栏操作
    def _refresh_header(self) -> None:
        task = self.controller.active_task()
        self._loading_header = True
        try:
            if self.name_edit.text() != task.name:
                self.name_edit.setText(task.name)
            if not self.room_edit.hasFocus() and self.room_edit.text() != str(task.room_id):
                self.room_edit.setText(str(task.room_id))
            if task.room_title or task.anchor_name or task.room_live_status:
                if task.room_live_status == 1:
                    self.live_badge.set_state("● 直播中", "pink")
                else:
                    self.live_badge.set_state("○ 未开播", "gray")
                parts = []
                if task.room_title:
                    parts.append(task.room_title)
                if task.anchor_name:
                    parts.append(f"UP {task.anchor_name}")
                text = " · ".join(parts)
                self.room_title_mini.setText(text[:24] + ("…" if len(text) > 24 else ""))
                self.room_title_mini.setToolTip(text)
            else:
                self.live_badge.set_state("未检测", "gray")
                self.room_title_mini.setText("")
            cookie = self.controller.cookie_state(task.id)
            label, tone = cookie_badge_text(cookie)
            self.cookie_badge.set_state(label, tone)
            detail = cookie.short_detail
            if cookie.state == "valid" and cookie.checked_at:
                detail = f"{detail} · 已验证 {cookie.checked_text}"
            self.cookie_detail.setText(detail)
            self.cookie_detail.setToolTip(cookie.message)
            running = self.controller.is_running(task.id)
            self.start_btn.setEnabled(not running)
            self.stop_btn.setEnabled(running)
            self.start_btn.setText("▶  开始发送" if not running else "●  运行中")
            self.all_stop_btn.setEnabled(self.controller.any_running())
            detecting = self._detecting == task.id
            self.detect_btn.setEnabled(not detecting and not running)
            self.detect_btn.setText("检测中…" if detecting else "检测直播间 / 权限")
            self.verify_btn.setEnabled(cookie.state not in ("empty",) and not running)
            self.qr_btn.setEnabled(not running)
            self.delete_task_btn.setEnabled(len(self.controller.tasks()) > 1)
            self.header_error.setText(self._header_error)
            self.header_error.setVisible(bool(self._header_error))
        finally:
            self._loading_header = False

    def _set_header_error(self, message: str, field: str = "") -> None:
        self._header_error = message
        self.header_error.setText(message)
        self.header_error.setVisible(bool(message))
        if field == "room_id":
            set_invalid(self.room_edit, bool(message))
        if field == "name":
            set_invalid(self.name_edit, bool(message))

    def _on_name_edited(self, text: str) -> None:
        if self._loading_header:
            return
        task_id = self.controller.active_task_id()
        ok, errors = self.controller.update_task(task_id, {"name": text})
        if errors:
            self._set_header_error("；".join(errors.values()), "name")
        else:
            self._set_header_error("")

    def _on_room_edited(self, text: str) -> None:
        if self._loading_header:
            return
        task_id = self.controller.active_task_id()
        ok, errors = self.controller.update_task(task_id, {"room_id": text})
        if errors:
            self._set_header_error("；".join(errors.values()), "room_id")
        else:
            self._set_header_error("")
            self._update_footer()

    def _detect(self) -> None:
        task_id = self.controller.active_task_id()
        if self.controller.detect_room(task_id):
            self._set_header_error("")

    def _verify_cookie(self) -> None:
        task_id = self.controller.active_task_id()
        if self.controller.cookie_state(task_id).state in ("empty", "malformed"):
            self.show_toast("请先填写 Cookie 或使用扫码登录", "warning")
            return
        self.controller.verify_cookie_async(task_id, force=True)

    def _qr_login(self) -> None:
        task_id = self.controller.active_task_id()
        dialog = QrLoginDialog(self.controller, self)
        dialog.logged_in.connect(lambda cookie, tid=task_id: self._on_qr_success(tid, cookie))
        dialog.exec()

    def _on_qr_success(self, task_id: str, cookie: str) -> None:
        self.controller.set_cookie(task_id, cookie, verify=True)
        self.show_toast("扫码登录成功，已写入当前任务 Cookie", "success")

    def _start_active(self) -> None:
        task = self.controller.active_task()
        restart_novel = False
        if self.controller.novel_needs_restart(task.id):
            answer = QMessageBox.question(
                self,
                "说书人进度",
                f"任务「{task.display_name}」的说书人内容已经播完，要从头重新开始吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            restart_novel = True
        ok, message = self.controller.start_task(task.id, restart_novel=restart_novel)
        if not ok:
            self._set_header_error(message)
            self.show_toast(message, "warning")
        else:
            self._set_header_error("")

    def _stop_active(self) -> None:
        self.controller.stop_task(self.controller.active_task_id())

    def _start_all(self) -> None:
        started, total = self.controller.start_all()
        self.show_toast(f"已启动 {started} 个任务（共 {total} 个）", "info")

    def _stop_all(self) -> None:
        self.controller.stop_all()
        self.show_toast("正在停止所有任务…", "info")

    def _new_task(self) -> None:
        task = self.controller.add_task()
        self.show_toast(f"已新建任务：{task.display_name}", "success")

    def _copy_task(self) -> None:
        task = self.controller.copy_task(self.controller.active_task_id())
        if task:
            self.show_toast(f"已复制为：{task.display_name}", "success")

    def _delete_task(self) -> None:
        task = self.controller.active_task()
        if len(self.controller.tasks()) <= 1:
            self.show_toast("至少要保留一个任务", "warning")
            return
        if self.controller.is_running(task.id):
            self.show_toast("任务正在运行，请先停止再删除", "warning")
            return
        answer = QMessageBox.question(
            self,
            "删除任务",
            f"确定删除任务「{task.display_name}」吗？\n此操作不会删除消息文件或日志。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.controller.delete_task(task.id)

    # ------------------------------------------------------------------ 页面切换
    def _switch_page(self, index: int, initial: bool = False) -> None:
        if not initial and index == self.stack.currentIndex():
            return
        previous = self.stack.currentIndex()
        if not initial and previous == 3 and index != 3:
            self.history_page.on_hidden()
        if not initial and previous == 4 and index != 4:
            self.live_page.on_hidden()
        self.stack.setCurrentIndex(index)
        self._nav_buttons[index].setChecked(True)
        if index == 3 and not initial:
            QTimer.singleShot(20, self.history_page.on_shown)
        if index == 4 and not initial:
            QTimer.singleShot(20, self.live_page.on_shown)

    # ------------------------------------------------------------------ 事件
    def _on_event(self, event: str, payload: dict[str, Any]) -> None:
        task_id = str(payload.get("task_id") or "")
        if event == "toast":
            self.show_toast(str(payload.get("message") or ""), str(payload.get("level") or "info"))
            return
        if event == "task_selected":
            self._header_error = ""
            self._refresh_header()
            self._update_all_cards()
            self._update_footer()
        elif event == "tasks_changed":
            self._rebuild_task_cards()
            self._refresh_header()
            self._update_footer()
        elif event == "task_changed":
            self._update_card(task_id)
            if task_id == self.controller.active_task_id():
                self._refresh_header()
                self._update_footer()
        elif event == "cookie_changed":
            self._update_card(task_id)
            if task_id == self.controller.active_task_id():
                self._refresh_header()
        elif event == "detect_state":
            state = payload.get("state")
            if state == "checking":
                self._detecting = task_id
            elif self._detecting == task_id:
                self._detecting = ""
            if state == "error":
                self.show_toast(f"检测失败：{payload.get('message')}", "error")
            self._refresh_header()
        elif event == "detected":
            room = payload.get("room")
            if room is not None:
                self.show_toast(f"检测完成：{room.title or '直播间'} · {room.live_text}", "success")
            self._update_card(task_id)
            self._refresh_header()
        elif event == "runner_error":
            message = str(payload.get("message") or "")
            if message:
                self.show_toast(f"任务已停止：{message}", "error")
            self._update_card(task_id)
            self._refresh_header()
        elif event in ("runtime_changed", "novel_progress", "room_changed"):
            self._update_card(task_id)
            if task_id == self.controller.active_task_id():
                self._refresh_header()
                self._update_footer()
        elif event == "validation_error":
            field_name = str(payload.get("field") or "")
            message = str(payload.get("message") or "")
            if task_id == self.controller.active_task_id() and field_name in ("room_id", "name"):
                self._set_header_error(message, field_name)
        elif event == "single_result":
            ok = bool(payload.get("ok"))
            message = str(payload.get("message") or "")
            if ok:
                self.show_toast(f"弹幕发送成功：{payload.get('text', '')}", "success")
            else:
                self.show_toast(f"发送失败：{message}", "error")
        elif event == "history_changed":
            pass
        elif event == "downloads_changed":
            pass

        for page in self.pages:
            try:
                page.on_event(event, payload)
            except Exception:  # noqa: BLE001
                log.exception("页面处理事件 %s 时出错", event)

    # ------------------------------------------------------------------ 定时器
    def _poll(self) -> None:
        try:
            self.controller.poll_events()
        except Exception:  # noqa: BLE001
            log.exception("处理后台事件失败")
        while True:
            try:
                record = LOG_QUEUE.get_nowait()
            except Exception:  # queue.Empty
                break
            self.log_page.append_record(
                str(record.get("level") or "info"),
                str(record.get("message") or ""),
                str(record.get("emote_unique") or ""),
            )

    def _tick(self) -> None:
        self._update_footer()
        self.send_page.refresh_countdown()

    def _update_footer(self) -> None:
        task_id = self.controller.active_task_id()
        runtime = self.controller.runtime(task_id)
        running = self.controller.is_running(task_id)
        if running and runtime:
            self.footer_state.setText("● 运行中")
            self.footer_state.setStyleSheet(f"color: {theme.PINK_PRESSED}; font-size: 12px; font-weight: 700;")
            self.footer_stats.setText(f"已发送 {runtime.total} · 成功 {runtime.ok} · 失败 {runtime.failed}")
            if runtime.next_at:
                remaining = max(0.0, runtime.next_at - time.monotonic())
                self.footer_countdown.setText(f"下次发送：{remaining:.0f} 秒后")
            else:
                self.footer_countdown.setText("下次发送：发送中…")
        else:
            self.footer_state.setText("○ 已停止")
            self.footer_state.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 12px; font-weight: 600;")
            self.footer_stats.setText("已发送 0 · 成功 0 · 失败 0")
            self.footer_countdown.setText("下次发送：—")
        running_count = sum(1 for tid in self.controller.runtimes if self.controller.is_running(tid))
        total_tasks = len(self.controller.tasks())
        if running_count:
            self.footer_running.setText(f"· 运行中任务 {running_count}/{total_tasks}")
        else:
            self.footer_running.setText("")

    # ------------------------------------------------------------------ 其它
    def show_toast(self, message: str, level: str = "info") -> None:
        if hasattr(self, "toast"):
            self.toast.popup(message, level)

    def resizeEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().resizeEvent(event)
        if hasattr(self, "toast") and self.toast.isVisible():
            self.toast.reposition()

    def closeEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        if self._closing:
            event.accept()
            return
        if self.controller.any_running():
            if os.environ.get("BILI_SEND_SMOKE") != "1":
                answer = QMessageBox.question(
                    self,
                    "退出 BiliGo",
                    "还有任务正在运行，确定要停止并退出吗？",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                )
                if answer != QMessageBox.StandardButton.Yes:
                    event.ignore()
                    return
        self._closing = True
        self._poll_timer.stop()
        self._tick_timer.stop()
        try:
            self.live_page.shutdown()
        except Exception:  # noqa: BLE001
            pass
        self.controller.shutdown()
        event.accept()
