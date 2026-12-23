"""直播间表情页：按账号权限展示、缓存图片、加入消息库或保存表情包。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import QSize, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ...client import Emoticon, EmoticonPackage
from ...controller import AppController
from .. import theme
from ..widgets import Badge, Card, MutedLabel, button, clear_layout, load_emoticon_pixmap


class EmoticonPage(QWidget):
    def __init__(self, controller: AppController, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self.task_id = ""
        self._only_perm = False
        self._collapsed: set[int] = set()
        self._pix_cache: dict[str, Any] = {}
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(12)
        head = QHBoxLayout()
        head.setSpacing(8)
        title = QLabel("直播间表情")
        title.setObjectName("pageTitle")
        head.addWidget(title)
        self.task_label = QLabel("当前任务：—")
        self.task_label.setObjectName("mutedLabel")
        head.addWidget(self.task_label)
        head.addStretch(1)
        self.only_perm_check = QCheckBox("只看可用")
        self.only_perm_check.toggled.connect(self._on_only_perm)
        head.addWidget(self.only_perm_check)
        self.fetch_btn = button("拉取表情", "outlineBlueButton")
        self.fetch_btn.clicked.connect(lambda: self._fetch(False))
        head.addWidget(self.fetch_btn)
        self.force_btn = button("强制刷新", "")
        self.force_btn.clicked.connect(lambda: self._fetch(True))
        head.addWidget(self.force_btn)
        root.addLayout(head)
        self.status_label = QLabel("")
        self.status_label.setObjectName("mutedLabel")
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.container = QWidget()
        self.vbox = QVBoxLayout(self.container)
        self.vbox.setContentsMargins(0, 0, 4, 0)
        self.vbox.setSpacing(12)
        self.scroll.setWidget(self.container)
        root.addWidget(self.scroll, 1)

        self.hint_label = QLabel("")
        self.hint_label.setObjectName("hintLabel")
        self.hint_label.setWordWrap(True)
        root.addWidget(self.hint_label)

    # ------------------------------------------------------------------ 任务
    def set_task(self, task_id: str) -> None:
        self.task_id = task_id
        task = self.controller.task(task_id)
        self.task_label.setText(f"当前任务：{task.display_name if task else '—'} · 房间 {task.room_id if task else '—'}")
        self._render()

    def _fetch(self, force: bool) -> None:
        if not self.task_id:
            return
        if self.controller.fetch_emoticons(self.task_id, force=force):
            self.fetch_btn.setEnabled(False)
            self.force_btn.setEnabled(False)
            self._render()

    def _on_only_perm(self, checked: bool) -> None:
        self._only_perm = bool(checked)
        self._render()

    def _pixmap(self, unique: str, state_images: dict[str, Path]):
        if unique in self._pix_cache:
            return self._pix_cache[unique]
        pix = load_emoticon_pixmap(state_images, unique, 48)
        self._pix_cache[unique] = pix
        return pix

    # ------------------------------------------------------------------ 渲染
    def _render(self) -> None:
        clear_layout(self.vbox)
        if not self.task_id:
            self.status_label.setText("")
            return
        state = self.controller.emoticon_state(self.task_id)
        self.status_label.setText(state.status)
        self.hint_label.setText("点击可用表情会加入当前任务的消息库；锁定表情会显示解锁条件。")
        self.fetch_btn.setEnabled(not state.loading)
        self.force_btn.setEnabled(not state.loading)
        self.fetch_btn.setText("拉取中…" if state.loading else ("拉取表情" if not state.loaded else "重新拉取"))
        if not state.loaded and not state.loading:
            self._render_empty(state)
            return
        if state.loading and not state.loaded:
            self._render_loading()
            return
        packages = [
            pkg
            for pkg in state.packages
            if not self._only_perm or any(emo.perm for emo in pkg.emoticons)
        ]
        if not packages:
            self._render_empty(state, message="直播间没有可用表情，或当前账号没有可用权限。")
            return
        for pkg in packages:
            self.vbox.addWidget(self._build_package(pkg, state.images))
        self.vbox.addStretch(1)

    def _render_loading(self) -> None:
        label = QLabel("正在拉取直播间表情，请稍候…")
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 14px; padding: 60px;")
        self.vbox.addWidget(label)
        self.vbox.addStretch(1)

    def _render_empty(self, state, message: str = "") -> None:
        holder = QFrame()
        holder.setObjectName("card")
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(30, 54, 30, 54)
        layout.setSpacing(10)
        title = QLabel("还没有拉取直播间表情")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setStyleSheet(f"font-size: 17px; font-weight: 700; color: {theme.TEXT};")
        layout.addWidget(title)
        desc = QLabel(
            message
            or "表情按直播间和当前账号权限拉取并缓存到本地；可一键加入弹幕消息库，或把整个表情包保存到本地。"
        )
        desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        desc.setObjectName("mutedLabel")
        desc.setWordWrap(True)
        layout.addWidget(desc)
        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        fetch = button("拉取当前直播间表情", "primaryButton")
        fetch.clicked.connect(lambda: self._fetch(False))
        fetch.setEnabled(not state.loading)
        btn_row.addWidget(fetch)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)
        self.vbox.addWidget(holder)
        self.vbox.addStretch(1)

    def _build_package(self, pkg: EmoticonPackage, images: dict[str, Path]) -> QWidget:
        card = Card()
        usable = sum(1 for emo in pkg.emoticons if emo.perm)
        head = QHBoxLayout()
        head.setSpacing(8)
        name = QLabel(pkg.name or "未命名表情包")
        name.setStyleSheet(f"font-size: 14px; font-weight: 700; color: {theme.TEXT};")
        head.addWidget(name)
        head.addWidget(Badge(f"可用 {usable}/{len(pkg.emoticons)}", "green" if usable else "gray"))
        head.addWidget(Badge("可拼文字" if pkg.pkg_type == 3 else "仅表情", "blue" if pkg.pkg_type == 3 else "gray"))
        head.addStretch(1)
        save_btn = button("保存到本地", "ghostButton")
        save_btn.clicked.connect(lambda _c=False, p=pkg: self._save_package(p))
        head.addWidget(save_btn)
        collapsed = pkg.pkg_id in self._collapsed
        collapse_btn = button("展开" if collapsed else "收起", "ghostButton")
        head.addWidget(collapse_btn)
        card.body.addLayout(head)

        grid_widget = QWidget()
        grid = QGridLayout(grid_widget)
        grid.setContentsMargins(0, 4, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)
        emoticons = [emo for emo in pkg.emoticons if not self._only_perm or emo.perm]
        columns = 7
        for index, emo in enumerate(emoticons):
            grid.addWidget(self._build_tile(emo, pkg, images), index // columns, index % columns)
        for col in range(columns):
            grid.setColumnStretch(col, 1)
        grid_widget.setVisible(not collapsed)

        def toggle(_checked: bool = False) -> None:
            visible = grid_widget.isVisible()
            grid_widget.setVisible(not visible)
            if visible:
                self._collapsed.add(pkg.pkg_id)
                collapse_btn.setText("展开")
            else:
                self._collapsed.discard(pkg.pkg_id)
                collapse_btn.setText("收起")

        collapse_btn.clicked.connect(toggle)
        card.body.addWidget(grid_widget)
        return card

    def _build_tile(self, emo: Emoticon, pkg: EmoticonPackage, images: dict[str, Path]) -> QToolButton:
        btn = QToolButton()
        btn.setFixedSize(98, 106)
        btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        btn.setIconSize(QSize(48, 48))
        btn.setCursor(Qt.CursorShape.PointingHandCursor if emo.perm else Qt.CursorShape.ArrowCursor)
        if emo.perm:
            btn.setStyleSheet(
                "QToolButton { background: #FAFBFC; border: 1px solid #EEF0F2; border-radius: 11px;"
                " padding: 4px 2px; font-size: 11px; color: #61666D; }"
                f"QToolButton:hover {{ background: {theme.PINK_SOFT}; border-color: {theme.PINK}; color: {theme.PINK_PRESSED}; }}"
            )
        else:
            btn.setStyleSheet(
                "QToolButton { background: #F7F8FA; border: 1px solid #EEF0F2; border-radius: 11px;"
                " padding: 4px 2px; font-size: 11px; color: #B0B5BB; }"
            )
        pix = self._pixmap(emo.unique, images)
        if pix is not None:
            icon = QIcon(pix)
            if not emo.perm:
                # 锁定表情用半透明图标区分
                disabled = pix.copy()
                from PySide6.QtGui import QPainter

                painter = QPainter(disabled)
                painter.setOpacity(0.35)
                painter.fillRect(disabled.rect(), Qt.GlobalColor.transparent)
                painter.end()
                icon = QIcon(pix)
            btn.setIcon(icon)
        name = emo.name if len(emo.name) <= 8 else emo.name[:7] + "…"
        btn.setText(name + ("" if emo.perm else " 🔒"))
        tooltip = f"{pkg.name} / {emo.name}\n"
        tooltip += "可拼文字" if emo.combinable else "仅表情"
        if not emo.perm:
            tooltip += f"\n未解锁：{emo.unlock_text or '需要对应身份或礼物'}"
        btn.setToolTip(tooltip)
        btn.clicked.connect(lambda _c=False, e=emo: self._click_emoticon(e))
        return btn

    def _click_emoticon(self, emo: Emoticon) -> None:
        if not self.task_id:
            return
        if not emo.perm:
            message = f"「{emo.name}」不可用：{emo.unlock_text or '未解锁'}"
            self.hint_label.setText(message)
            self.controller.notify("toast", level="info", message=message)
            return
        ok, message = self.controller.add_emoticon_to_library(self.task_id, emo)
        self.hint_label.setText(message)
        self.controller.notify("toast", level="success" if ok else "info", message=message)

    def _save_package(self, pkg: EmoticonPackage) -> None:
        if not self.task_id:
            return
        ok, message, folder = self.controller.save_emoticon_package(self.task_id, pkg)
        self.hint_label.setText(message)
        self.controller.notify("toast", level="success" if ok else "warning", message=message)
        if ok and folder is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    # ------------------------------------------------------------------ 事件
    def on_event(self, event: str, payload: dict[str, Any]) -> None:
        task_id = str(payload.get("task_id") or "")
        if event == "task_selected":
            self._pix_cache.clear()
            self.set_task(str(payload.get("task_id") or ""))
        elif event in ("emoticons_changed", "emoticon_progress") and task_id == self.task_id:
            if event == "emoticon_progress":
                state = self.controller.emoticon_state(self.task_id)
                self.status_label.setText(state.status)
                if state.loading:
                    self.fetch_btn.setEnabled(False)
                    self.force_btn.setEnabled(False)
                if state.loaded:
                    self._pix_cache.clear()
                    self._render()
            else:
                self._pix_cache.clear()
                self._render()
