"""消息库页：当前任务独立的消息 JSON 编辑，自动保存。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import QTimer, Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...client import Emoticon
from ...config import APP_DIR, resolve_path, store_path
from ...controller import AppController
from ...messages import MAX_DANMAKU_LENGTH, STANDARD_DANMAKU_LENGTH, MessageFileError, MessageItem, load_messages, save_messages
from .. import theme
from ..dialogs.emoticon_picker import EmoticonPickerDialog
from ..widgets import Card, MutedLabel, button, load_emoticon_pixmap, set_invalid


class LibraryPage(QWidget):
    def __init__(self, controller: AppController, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self.task_id = ""
        self._loading_editor = False
        self._current_index: int | None = None
        self._editor_emo: Emoticon | None = None
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(12)

        head = QHBoxLayout()
        title = QLabel("消息库")
        title.setObjectName("pageTitle")
        head.addWidget(title)
        self.summary_label = QLabel("—")
        self.summary_label.setObjectName("mutedLabel")
        head.addWidget(self.summary_label, 1)
        self.reload_btn = button("重新加载", "")
        self.reload_btn.clicked.connect(self._reload)
        self.save_btn = button("保存", "outlineBlueButton")
        self.save_btn.clicked.connect(self._save_now)
        self.save_as_btn = button("另存为…", "")
        self.save_as_btn.clicked.connect(self._save_as)
        self.import_btn = button("导入 JSON…", "")
        self.import_btn.clicked.connect(self._import)
        self.folder_btn = button("打开目录", "ghostButton")
        self.folder_btn.clicked.connect(self._open_folder)
        for btn in (self.reload_btn, self.save_btn, self.save_as_btn, self.import_btn, self.folder_btn):
            head.addWidget(btn)
        root.addLayout(head)

        body = QHBoxLayout()
        body.setSpacing(14)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["#", "弹幕内容", "权重", "状态"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.verticalHeader().setDefaultSectionSize(36)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, 52)
        self.table.setColumnWidth(2, 72)
        self.table.setColumnWidth(3, 128)
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        body.addWidget(self.table, 1)

        editor = Card("编辑弹幕", "保存自动同步")
        editor.setFixedWidth(336)
        self.content_edit = QPlainTextEdit()
        self.content_edit.setPlaceholderText("输入弹幕内容（普通账号 20 字，UL20+ 可到 30 字）…")
        self.content_edit.setFixedHeight(104)
        self.content_edit.textChanged.connect(self._on_editor_text_changed)
        editor.body.addWidget(self.content_edit)
        meta = QHBoxLayout()
        self.char_label = QLabel(f"0/{MAX_DANMAKU_LENGTH}")
        self.char_label.setObjectName("mutedLabel")
        meta.addWidget(self.char_label)
        meta.addStretch(1)
        meta.addWidget(QLabel("权重"))
        self.weight_spin = QSpinBox()
        self.weight_spin.setRange(0, 999)
        self.weight_spin.setValue(1)
        self.weight_spin.setFixedWidth(74)
        meta.addWidget(self.weight_spin)
        editor.body.addLayout(meta)
        hint = QLabel("权重越大越常出现；0 表示暂不参与抽取")
        hint.setObjectName("hintLabel")
        editor.body.addWidget(hint)

        emo_row = QHBoxLayout()
        emo_row.setSpacing(8)
        self.emo_thumb = QLabel()
        self.emo_thumb.setFixedSize(38, 38)
        self.emo_thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.emo_thumb.setStyleSheet(
            f"background: #FAFBFC; border: 1px solid {theme.BORDER_LIGHT}; border-radius: 9px;"
        )
        emo_row.addWidget(self.emo_thumb)
        self.emo_label = QLabel("未附带表情")
        self.emo_label.setObjectName("mutedLabel")
        self.emo_label.setWordWrap(True)
        emo_row.addWidget(self.emo_label, 1)
        self.emo_pick_btn = button("选择表情", "ghostButton")
        self.emo_pick_btn.clicked.connect(self._choose_emoticon)
        emo_row.addWidget(self.emo_pick_btn)
        self.emo_remove_btn = button("移除", "ghostButton")
        self.emo_remove_btn.clicked.connect(lambda: self._set_editor_emoticon(None))
        self.emo_remove_btn.hide()
        emo_row.addWidget(self.emo_remove_btn)
        editor.body.addLayout(emo_row)

        btn_grid = QGridLayout()
        btn_grid.setHorizontalSpacing(8)
        btn_grid.setVerticalSpacing(8)
        self.add_btn = button("新增", "primaryButton")
        self.add_btn.clicked.connect(self._on_add)
        self.update_btn = button("更新选中", "blueButton")
        self.update_btn.clicked.connect(self._on_update)
        self.delete_btn = button("删除选中", "dangerButton")
        self.delete_btn.clicked.connect(self._on_delete)
        self.send_btn = button("发送选中", "outlinePinkButton")
        self.send_btn.clicked.connect(self._on_send)
        self.clear_btn = button("清空输入", "ghostButton")
        self.clear_btn.clicked.connect(self._clear_editor)
        btn_grid.addWidget(self.add_btn, 0, 0)
        btn_grid.addWidget(self.update_btn, 0, 1)
        btn_grid.addWidget(self.delete_btn, 1, 0)
        btn_grid.addWidget(self.send_btn, 1, 1)
        btn_grid.addWidget(self.clear_btn, 2, 0, 1, 2)
        editor.body.addLayout(btn_grid)
        self.error_label = QLabel("")
        self.error_label.setObjectName("errorLabel")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        editor.body.addWidget(self.error_label)
        self.editor_status = QLabel("")
        self.editor_status.setObjectName("hintLabel")
        self.editor_status.setWordWrap(True)
        editor.body.addWidget(self.editor_status)
        editor.body.addStretch(1)
        body.addWidget(editor, 0)
        root.addLayout(body, 1)
        self._update_buttons()

    # ------------------------------------------------------------------ 数据同步
    def set_task(self, task_id: str) -> None:
        self.task_id = task_id
        self.controller.load_library(task_id)
        self._current_index = None
        self._clear_editor()
        self._refresh_table()
        self._refresh_summary()

    def _items(self) -> list[MessageItem]:
        if not self.task_id:
            return []
        return list(self.controller.library_state(self.task_id).items)

    def _refresh_summary(self) -> None:
        if not self.task_id:
            self.summary_label.setText("未选择任务")
            return
        task = self.controller.task(self.task_id)
        state = self.controller.library_state(self.task_id)
        items = state.items
        usable = sum(1 for item in items if item.usable)
        file_text = task.messages_file if task else ""
        self.summary_label.setText(
            f"任务：{task.display_name if task else '—'} · 共 {len(items)} 条，可用 {usable} 条 · 文件：{file_text}"
        )
        self.summary_label.setToolTip(str(task.messages_path if task else ""))
        if state.error:
            self.editor_status.setText(f"读取失败：{state.error}")
            self.editor_status.setStyleSheet(f"color: {theme.DANGER}; font-size: 12px;")
        else:
            dirty = " · 保存中…" if state.dirty else " · 已自动保存"
            self.editor_status.setText(f"消息库就绪{dirty}")
            self.editor_status.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 12px;")

    def _refresh_table(self, select_index: int | None = None) -> None:
        items = self._items()
        self.table.blockSignals(True)
        self.table.setRowCount(len(items))
        for row, item in enumerate(items):
            index_item = QTableWidgetItem(str(row + 1))
            index_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(row, 0, index_item)
            display = item.display_text
            content_item = QTableWidgetItem(display)
            content_item.setToolTip(display)
            self.table.setItem(row, 1, content_item)
            weight_item = QTableWidgetItem(str(item.weight))
            weight_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(row, 2, weight_item)
            if item.is_emoticon:
                state_text = "表情 · " + ("可用" if item.usable else "权重 0")
            else:
                state_text = "可用" if item.usable else "权重 0（不参与）"
            if len(item.text) > MAX_DANMAKU_LENGTH:
                state_text += " · 超长"
            elif len(item.text) > STANDARD_DANMAKU_LENGTH:
                state_text += " · 超20字"
            state_item = QTableWidgetItem(state_text)
            state_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if not item.usable:
                state_item.setForeground(QColor(theme.TEXT_MUTED))
            elif len(item.text) > MAX_DANMAKU_LENGTH:
                state_item.setForeground(QColor(theme.DANGER))
            elif len(item.text) > STANDARD_DANMAKU_LENGTH:
                state_item.setForeground(QColor("#C77700"))
            self.table.setItem(row, 3, state_item)
        self.table.blockSignals(False)
        target = select_index if select_index is not None else self._current_index
        if target is not None and 0 <= target < len(items):
            self._current_index = target
            self.table.selectRow(target)
        else:
            self._current_index = None
            self.table.clearSelection()
        self._refresh_summary()
        self._update_buttons()

    def _refresh_from_controller(self, select_index: int | None = None) -> None:
        self._refresh_table(select_index=select_index)

    # ------------------------------------------------------------------ 编辑器
    def _on_editor_text_changed(self) -> None:
        text = self._editor_text()
        combined = len(text)
        if self._editor_emo is not None:
            combined += len(self._editor_emo.name) + 2
        suffix = ""
        if combined > MAX_DANMAKU_LENGTH:
            suffix = " · 超过上限"
        elif combined > STANDARD_DANMAKU_LENGTH:
            suffix = " · 超出普通账号 20 字上限"
        self.char_label.setText(f"{combined}/{MAX_DANMAKU_LENGTH}{suffix}")
        if combined > MAX_DANMAKU_LENGTH:
            color = theme.DANGER
        elif combined > STANDARD_DANMAKU_LENGTH:
            color = "#C77700"
        else:
            color = theme.TEXT_MUTED
        self.char_label.setStyleSheet(f"font-size: 12px; color: {color};")

    def _editor_text(self) -> str:
        return " ".join(self.content_edit.toPlainText().split())

    def _set_editor_emoticon(self, emo: Emoticon | None) -> None:
        self._editor_emo = emo
        if emo is None:
            self.emo_thumb.clear()
            self.emo_label.setText("未附带表情")
            self.emo_remove_btn.hide()
            self.content_edit.setEnabled(True)
            return
        state = self.controller.emoticon_state(self.task_id) if self.task_id else None
        pix = load_emoticon_pixmap(state.images, emo.unique, 28) if state else None
        if pix is not None:
            self.emo_thumb.setPixmap(pix)
        else:
            self.emo_thumb.setPixmap(QPixmap())
            self.emo_thumb.setText("表情")
        tag = "可拼文字" if emo.combinable else "仅表情，不能拼文字"
        self.emo_label.setText(f"{emo.name}（{tag}）")
        self.emo_remove_btn.show()
        if not emo.combinable:
            self.content_edit.blockSignals(True)
            self.content_edit.clear()
            self.content_edit.blockSignals(False)
            self._on_editor_text_changed()
            self.content_edit.setEnabled(False)
        else:
            self.content_edit.setEnabled(True)

    def _choose_emoticon(self) -> None:
        if not self.task_id:
            return
        dialog = EmoticonPickerDialog(self.controller, self.task_id, self)
        if dialog.exec() and dialog.selected is not None:
            self._set_editor_emoticon(dialog.selected)

    def _on_selection_changed(self) -> None:
        if self._loading_editor:
            return
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            self._current_index = None
            self._update_buttons()
            return
        index = rows[0].row()
        items = self._items()
        if not 0 <= index < len(items):
            return
        self._current_index = index
        item = items[index]
        self._loading_editor = True
        try:
            self.content_edit.blockSignals(True)
            self.content_edit.setPlainText(item.text)
            self.content_edit.blockSignals(False)
            self._on_editor_text_changed()
            self.weight_spin.setValue(max(0, min(999, item.weight)))
            if item.is_emoticon:
                emo = Emoticon(
                    unique=item.emoticon_unique,
                    name=item.emoticon_name or item.emoticon_unique,
                    emoji=item.emoticon_name,
                    url=item.emoticon_url,
                    perm=True,
                    combinable=item.emoticon_combinable,
                )
                self._set_editor_emoticon(emo)
            else:
                self._set_editor_emoticon(None)
        finally:
            self._loading_editor = False
        self._show_error("")
        self._update_buttons()

    def _clear_editor(self) -> None:
        self._loading_editor = True
        try:
            self.content_edit.blockSignals(True)
            self.content_edit.clear()
            self.content_edit.blockSignals(False)
            self._on_editor_text_changed()
            self.weight_spin.setValue(1)
            self._set_editor_emoticon(None)
            self.table.clearSelection()
            self._current_index = None
        finally:
            self._loading_editor = False
        self._show_error("")
        self._update_buttons()

    def _show_error(self, message: str) -> None:
        self.error_label.setText(message)
        self.error_label.setVisible(bool(message))

    def _read_editor(self) -> tuple[str, int, str]:
        text = self._editor_text()
        weight = int(self.weight_spin.value())
        emo = self._editor_emo
        if emo and not emo.combinable and text:
            return text, weight, f"表情「{emo.name}」只能单独发送，不能拼接文字"
        combined = text
        if emo:
            trigger = emo.name if emo.name.startswith("[") and emo.name.endswith("]") else f"[{emo.name}]"
            combined = trigger + (f" {text}" if text else "")
        if not combined.strip():
            return text, weight, "请输入弹幕内容，或选择一个表情"
        if len(combined) > MAX_DANMAKU_LENGTH:
            return text, weight, f"内容过长：{len(combined)}/{MAX_DANMAKU_LENGTH} 字（B 站单条上限）"
        return text, weight, ""

    # ------------------------------------------------------------------ 操作
    def _on_add(self) -> None:
        if not self.task_id:
            return
        text, weight, error = self._read_editor()
        if error:
            self._show_error(error)
            return
        emo = self._editor_emo
        item = (
            MessageItem(text, weight, emo.unique, emo.url, emo.name, emo.combinable)
            if emo
            else MessageItem(text, weight)
        )
        items = self._items()
        items.append(item)
        self.controller.set_library_items(self.task_id, items)
        self._clear_editor()
        self._refresh_table(select_index=len(items) - 1)

    def _on_update(self) -> None:
        if not self.task_id or self._current_index is None:
            self._show_error("请先在左侧选中一条弹幕")
            return
        text, weight, error = self._read_editor()
        if error:
            self._show_error(error)
            return
        items = self._items()
        index = self._current_index
        if not 0 <= index < len(items):
            self._show_error("选中的弹幕已经不存在")
            return
        emo = self._editor_emo
        item = (
            MessageItem(text, weight, emo.unique, emo.url, emo.name, emo.combinable)
            if emo
            else MessageItem(text, weight)
        )
        items[index] = item
        self.controller.set_library_items(self.task_id, items)
        self._show_error("")
        self._refresh_table(select_index=index)
        self.controller.notify("toast", level="success", message="已更新弹幕")

    def _on_delete(self) -> None:
        if not self.task_id or self._current_index is None:
            self._show_error("请先在左侧选中一条弹幕")
            return
        items = self._items()
        index = self._current_index
        if not 0 <= index < len(items):
            return
        answer = QMessageBox.question(
            self, "删除弹幕", f"确定删除这条弹幕吗？\n\n{items[index].display_text}", QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        del items[index]
        self.controller.set_library_items(self.task_id, items)
        self._clear_editor()
        if items:
            self._refresh_table(select_index=min(index, len(items) - 1))
        else:
            self._refresh_table(select_index=None)
        self.controller.notify("toast", level="info", message="已删除弹幕")

    def _on_send(self) -> None:
        if not self.task_id or self._current_index is None:
            self._show_error("请先在左侧选中一条弹幕")
            return
        items = self._items()
        if not 0 <= self._current_index < len(items):
            return
        item = items[self._current_index]
        emo = (
            Emoticon(
                unique=item.emoticon_unique,
                name=item.emoticon_name or item.emoticon_unique,
                emoji=item.emoticon_name,
                url=item.emoticon_url,
                perm=True,
                combinable=item.emoticon_combinable,
            )
            if item.is_emoticon
            else None
        )
        text = item.text if (not emo or emo.combinable) else ""
        if self.controller.send_single(self.task_id, text, emo, target="library", display=item.display_text):
            self._show_error("")
            self.editor_status.setText("正在发送选中弹幕…")

    def _reload(self) -> None:
        if not self.task_id:
            return
        self.controller.reload_library(self.task_id)
        self._clear_editor()
        self.controller.notify("toast", level="info", message="已从磁盘重新加载消息库")

    def _save_now(self) -> None:
        if not self.task_id:
            return
        self.controller.save_library_now(self.task_id)
        self.controller.notify("toast", level="success", message="消息库已保存")

    def _save_as(self) -> None:
        if not self.task_id:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "消息库另存为", str(APP_DIR / "messages"), "JSON 文件 (*.json)"
        )
        if not path:
            return
        try:
            save_messages(Path(path), self._items())
        except OSError as exc:
            self._show_error(f"保存失败：{exc}")
            return
        stored = store_path(Path(path))
        self.controller.save_library_now(self.task_id)
        self.controller.update_task(self.task_id, {"messages_file": stored})
        self.controller.notify("toast", level="success", message=f"已另存为 {Path(path).name}")

    def _import(self) -> None:
        if not self.task_id:
            return
        items = self._items()
        if items:
            answer = QMessageBox.question(
                self, "导入消息", "导入会替换当前消息库内容，继续吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        path, _ = QFileDialog.getOpenFileName(
            self, "导入消息 JSON", str(APP_DIR / "messages"), "JSON 文件 (*.json);;所有文件 (*.*)"
        )
        if not path:
            return
        try:
            loaded = load_messages(Path(path))
        except MessageFileError as exc:
            self._show_error(f"导入失败：{exc}")
            return
        self.controller.set_library_items(self.task_id, loaded)
        self._clear_editor()
        self.controller.notify("toast", level="success", message=f"已导入 {len(loaded)} 条弹幕")

    def _open_folder(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(APP_DIR)))

    def _update_buttons(self) -> None:
        has_selection = self._current_index is not None
        pending = bool(self.task_id and self.controller.single_pending(self.task_id))
        self.update_btn.setEnabled(has_selection and not pending)
        self.delete_btn.setEnabled(has_selection)
        self.send_btn.setEnabled(has_selection and not pending)
        self.send_btn.setText("发送中…" if pending and has_selection else "发送选中")
        self.add_btn.setEnabled(True)

    # ------------------------------------------------------------------ 事件
    def on_event(self, event: str, payload: dict[str, Any]) -> None:
        task_id = str(payload.get("task_id") or "")
        if event == "task_selected":
            self.set_task(str(payload.get("task_id") or ""))
        elif event in ("library_changed", "library_saved") and task_id == self.task_id:
            if not self._loading_editor:
                self._refresh_from_controller()
        elif event == "task_changed" and task_id == self.task_id:
            fields = payload.get("fields") or []
            if "messages_file" in fields:
                self._current_index = None
                self._clear_editor()
                self._refresh_table()
        elif event == "single_pending" and task_id == self.task_id:
            pending = bool(payload.get("pending"))
            self.editor_status.setText("正在发送选中弹幕…" if pending else "消息库就绪")
            if not pending:
                self.editor_status.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 12px;")
            self._update_buttons()
        elif event == "single_result" and task_id == self.task_id:
            if payload.get("target") == "library":
                ok = bool(payload.get("ok"))
                message = str(payload.get("message") or "")
                self._show_error("" if ok else f"发送失败：{message}")
                self.editor_status.setText(
                    f"发送成功：{payload.get('text', '')}" if ok else "发送失败，详情见日志"
                )
                self.editor_status.setStyleSheet(
                    f"color: {theme.SUCCESS if ok else theme.DANGER}; font-size: 12px;"
                )
            self._update_buttons()
        elif event == "validation_error" and task_id == self.task_id:
            field_name = str(payload.get("field") or "")
            if field_name == "messages_file":
                self._show_error(str(payload.get("message") or ""))
