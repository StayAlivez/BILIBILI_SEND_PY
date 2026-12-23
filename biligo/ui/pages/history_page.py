"""直播间实时弹幕页：自动刷新、搜索、复读（+1）、导出 CSV。"""

from __future__ import annotations

import csv
import time
from typing import Any

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...client import HistoryDanmaku
from ...config import APP_DIR, EXPORT_DIR, MAX_HISTORY_INTERVAL, MIN_HISTORY_INTERVAL
from ...controller import AppController
from .. import theme
from ..widgets import Badge, button


class HistoryPage(QWidget):
    def __init__(self, controller: AppController, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self.task_id = ""
        self._items: list[HistoryDanmaku] = []
        self._loading = False
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(10)
        head = QHBoxLayout()
        head.setSpacing(8)
        title = QLabel("直播间弹幕")
        title.setObjectName("pageTitle")
        head.addWidget(title)
        self.task_label = QLabel("当前任务：—")
        self.task_label.setObjectName("mutedLabel")
        head.addWidget(self.task_label)
        self.live_badge = Badge("未开始", "gray")
        head.addWidget(self.live_badge)
        head.addStretch(1)
        self.live_btn = button("开始实时", "outlinePinkButton")
        self.live_btn.clicked.connect(self._toggle_live)
        head.addWidget(self.live_btn)
        root.addLayout(head)

        tools = QHBoxLayout()
        tools.setSpacing(8)
        self.status_label = QLabel("打开此页会自动开始实时滚动。")
        self.status_label.setObjectName("mutedLabel")
        tools.addWidget(self.status_label, 1)
        tools.addWidget(QLabel("刷新间隔"))
        self.interval_spin = QSpinBox()
        self.interval_spin.setRange(int(MIN_HISTORY_INTERVAL), int(MAX_HISTORY_INTERVAL))
        self.interval_spin.setSuffix(" 秒")
        self.interval_spin.setFixedWidth(86)
        self.interval_spin.valueChanged.connect(self._on_interval_changed)
        tools.addWidget(self.interval_spin)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索弹幕或用户…")
        self.search_edit.setFixedWidth(190)
        self.search_edit.textChanged.connect(lambda _t: self._render_table())
        tools.addWidget(self.search_edit)
        self.autoscroll_check = QCheckBox("自动滚动")
        self.autoscroll_check.setChecked(True)
        tools.addWidget(self.autoscroll_check)
        root.addLayout(tools)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.repeat_btn = button("复读选中 (+1)", "primaryButton")
        self.repeat_btn.clicked.connect(self._repeat_selected)
        self.repeat_btn.setEnabled(False)
        actions.addWidget(self.repeat_btn)
        self.export_btn = button("导出 CSV", "")
        self.export_btn.clicked.connect(self._export_csv)
        actions.addWidget(self.export_btn)
        self.clear_btn = button("清空列表", "")
        self.clear_btn.clicked.connect(self._clear)
        actions.addWidget(self.clear_btn)
        hint = QLabel("双击任意弹幕也可以直接复读；实时数据来自 B 站直播间历史弹幕接口。")
        hint.setObjectName("hintLabel")
        actions.addWidget(hint, 1)
        root.addLayout(actions)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["时间", "用户", "弹幕内容", "类型"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.verticalHeader().setDefaultSectionSize(34)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, 170)
        self.table.setColumnWidth(1, 160)
        self.table.setColumnWidth(3, 80)
        self.table.itemSelectionChanged.connect(self._on_selection)
        self.table.cellDoubleClicked.connect(lambda _r, _c: self._repeat_selected())
        root.addWidget(self.table, 1)
        self._loading = True
        self.interval_spin.setValue(int(controller_interval(self.controller)))
        self._loading = False

    # ------------------------------------------------------------------ 任务
    def set_task(self, task_id: str) -> None:
        self.task_id = task_id
        task = self.controller.task(task_id)
        self.task_label.setText(f"当前任务：{task.display_name if task else '—'} · 房间 {task.room_id if task else '—'}")
        self.controller.switch_history_task(task_id)
        self._loading = True
        self.interval_spin.setValue(int(round(self.controller.cfg.history_interval_seconds)))
        self._loading = False
        self._render_table()
        if self.isVisible() and task_id:
            QTimer.singleShot(80, self.on_shown)

    def on_shown(self) -> None:
        if not self.task_id:
            return
        task = self.controller.task(self.task_id)
        if task is None:
            return
        import os

        if os.environ.get("BILI_SEND_SMOKE") == "1":
            self._render_table()
            return
        if self.controller.history_task_id != self.task_id:
            self.controller.switch_history_task(self.task_id)
        if not self.controller.history_live:
            self.controller.start_history(self.task_id, interval=float(self.interval_spin.value()))

    def on_hidden(self) -> None:
        if self.controller.history_live:
            self.controller.stop_history()
        self._update_header()

    # ------------------------------------------------------------------ 工具条
    def _toggle_live(self) -> None:
        if self.controller.history_live:
            self.controller.stop_history()
        else:
            self.on_shown()

    def _on_interval_changed(self, value: int) -> None:
        if self._loading:
            return
        self.controller.set_history_interval(float(value))

    def _clear(self) -> None:
        self.controller.clear_history()
        self._update_header()

    def _on_selection(self) -> None:
        has = bool(self.table.selectionModel().selectedRows())
        self.repeat_btn.setEnabled(has)

    def _repeat_selected(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            self.controller.notify("toast", level="info", message="请先选中一条弹幕")
            return
        row = rows[0].row()
        if 0 <= row < len(self._items):
            item = self._items[row]
            if self.controller.repeat_history(item):
                self.controller.notify("toast", level="info", message=f"正在复读：{item.text}")

    def _export_csv(self) -> None:
        if not self._items:
            self.controller.notify("toast", level="info", message="当前没有可导出的弹幕")
            return
        default = str(EXPORT_DIR / f"live_history_{time.strftime('%Y%m%d_%H%M%S')}.csv")
        path, _ = QFileDialog.getSaveFileName(self, "导出直播间弹幕", default, "CSV 文件 (*.csv)")
        if not path:
            return
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as handle:
                writer = csv.writer(handle)
                writer.writerow(["时间", "用户", "弹幕内容", "类型"])
                for item in self._items:
                    kind = "表情" if item.dm_type == 1 else ("房管" if item.is_admin else "弹幕")
                    writer.writerow([item.timeline, item.nickname or item.uid, item.text, kind])
        except OSError as exc:
            self.controller.notify("toast", level="error", message=f"导出失败：{exc}")
            return
        self.controller.notify("toast", level="success", message=f"已导出 {len(self._items)} 条弹幕")

    # ------------------------------------------------------------------ 渲染
    def _update_header(self) -> None:
        live = self.controller.history_live
        if live:
            self.live_badge.set_state("● 实时中", "pink")
            self.live_btn.setText("停止实时")
        else:
            self.live_badge.set_state("○ 已停止", "gray")
            self.live_btn.setText("开始实时")
        self.status_label.setText(self.controller.history_status or "")
        self.live_btn.setEnabled(bool(self.task_id) and bool(self.controller.task(self.task_id).cookie if self.controller.task(self.task_id) else False))

    def _render_table(self) -> None:
        if not self.task_id:
            self._items = []
            self.table.setRowCount(0)
            return
        keyword = self.search_edit.text().strip().lower()
        selected_key = None
        rows = self.table.selectionModel().selectedRows() if self.table.rowCount() else []
        if rows:
            row = rows[0].row()
            if 0 <= row < len(self._items):
                prev = self._items[row]
                selected_key = (prev.uid, prev.timeline, prev.text)
        items = list(self.controller.history_items)
        if keyword:
            items = [
                item
                for item in items
                if keyword in item.text.lower() or keyword in (item.nickname or "").lower() or keyword in item.timeline.lower()
            ]
        self._items = items
        self.table.blockSignals(True)
        self.table.setRowCount(len(items))
        for row, item in enumerate(items):
            kind = "表情" if item.dm_type == 1 else ("房管" if item.is_admin else "弹幕")
            values = [item.timeline, item.nickname or item.uid, item.text, kind]
            for col, value in enumerate(values):
                cell = QTableWidgetItem(value)
                if col in (0, 3):
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if col == 0:
                    cell.setForeground(QColor(theme.TEXT_MUTED))
                if col == 1:
                    cell.setForeground(QColor(theme.TEXT_SECONDARY))
                if col == 3 and kind == "房管":
                    cell.setForeground(QColor(theme.BLUE))
                self.table.setItem(row, col, cell)
        if selected_key is not None:
            for row, item in enumerate(items):
                if (item.uid, item.timeline, item.text) == selected_key:
                    self.table.selectRow(row)
                    break
        self.table.blockSignals(False)
        if self.autoscroll_check.isChecked() and self.controller.history_live and items:
            self.table.scrollToBottom()
        self._update_header()
        self._on_selection()

    # ------------------------------------------------------------------ 事件
    def on_event(self, event: str, payload: dict[str, Any]) -> None:
        task_id = str(payload.get("task_id") or "")
        if event == "task_selected":
            self.set_task(str(payload.get("task_id") or ""))
        elif event == "history_changed":
            if not self.task_id:
                self.task_id = self.controller.active_task_id()
            self._render_table()
        elif event == "cookie_changed" and task_id == self.task_id:
            self._update_header()
        elif event == "task_changed" and task_id == self.task_id:
            fields = payload.get("fields") or []
            if "room_id" in fields:
                task = self.controller.task(task_id)
                self.task_label.setText(
                    f"当前任务：{task.display_name if task else '—'} · 房间 {task.room_id if task else '—'}"
                )


def controller_interval(controller: AppController) -> float:
    return controller.cfg.history_interval_seconds
