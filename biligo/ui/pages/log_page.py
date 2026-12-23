"""运行日志页：按级别着色、时间戳、导出与清空。"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QFont, QTextCharFormat, QTextCursor, QTextImageFormat
from PySide6.QtWidgets import QCheckBox, QFileDialog, QHBoxLayout, QLabel, QTextEdit, QVBoxLayout, QWidget

from ...config import APP_DIR, CACHE_DIR
from ...controller import AppController
from .. import theme
from ..widgets import button

LEVEL_COLORS = {
    "debug": theme.TEXT_MUTED,
    "info": theme.TEXT,
    "success": theme.SUCCESS,
    "warning": "#C77700",
    "warn": "#C77700",
    "error": theme.DANGER,
    "critical": theme.DANGER,
}


class LogPage(QWidget):
    def __init__(self, controller: AppController, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(10)
        head = QHBoxLayout()
        title = QLabel("运行日志")
        title.setObjectName("pageTitle")
        head.addWidget(title)
        hint = QLabel(f"日志同时写入 logs/biligo.log · 共 {self._line_count_hint()}")
        hint.setObjectName("mutedLabel")
        head.addWidget(hint, 1)
        self.autoscroll_check = QCheckBox("自动滚动")
        self.autoscroll_check.setChecked(True)
        head.addWidget(self.autoscroll_check)
        clear_btn = button("清空", "")
        clear_btn.clicked.connect(self._clear)
        head.addWidget(clear_btn)
        export_btn = button("导出…", "outlineBlueButton")
        export_btn.clicked.connect(self._export)
        head.addWidget(export_btn)
        root.addLayout(head)

        self.text = QTextEdit()
        self.text.setReadOnly(True)
        self.text.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth)
        font = QFont("Microsoft YaHei UI", 9)
        font.setStyleHint(QFont.StyleHint.Monospace)
        self.text.setFont(font)
        self.text.setStyleSheet(
            f"QTextEdit {{ background: #FFFFFF; border: 1px solid {theme.BORDER}; border-radius: 12px;"
            " padding: 10px; }"
        )
        root.addWidget(self.text, 1)

    @staticmethod
    def _line_count_hint() -> str:
        try:
            path = APP_DIR / "logs" / "biligo.log"
            return f"{path.stat().st_size // 1024} KB" if path.exists() else "尚无文件"
        except OSError:
            return ""

    def append_record(self, level: str, message: str, emote_unique: str = "") -> None:
        color = LEVEL_COLORS.get(level, theme.TEXT)
        cursor = self.text.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        if self.text.document().blockCount() > 1:
            time_fmt = QTextCharFormat()
            time_fmt.setForeground(QColor(theme.TEXT_MUTED))
            cursor.insertText(f"[{time.strftime('%H:%M:%S')}] ", time_fmt)
        else:
            time_fmt = QTextCharFormat()
            time_fmt.setForeground(QColor(theme.TEXT_MUTED))
            cursor.insertText(f"[{time.strftime('%H:%M:%S')}] ", time_fmt)
        msg_fmt = QTextCharFormat()
        msg_fmt.setForeground(QColor(color))
        if level in ("success",):
            msg_fmt.setFontWeight(QFont.Weight.DemiBold)
        cursor.insertText(message, msg_fmt)
        if emote_unique:
            path = self._find_emote_image(emote_unique)
            if path is not None:
                cursor.insertText("  ")
                image_fmt = QTextImageFormat()
                image_fmt.setName(str(path))
                image_fmt.setWidth(18)
                image_fmt.setHeight(18)
                cursor.insertImage(image_fmt)
        cursor.insertText("\n")
        doc = self.text.document()
        if doc.blockCount() > 2500:
            trim = QTextCursor(doc)
            trim.movePosition(QTextCursor.MoveOperation.Start)
            trim.movePosition(QTextCursor.MoveOperation.Down, QTextCursor.MoveMode.KeepAnchor, 400)
            trim.removeSelectedText()
        if self.autoscroll_check.isChecked():
            self.text.setTextCursor(cursor)
            self.text.ensureCursorVisible()

    def _find_emote_image(self, unique: str) -> Path | None:
        for state in self.controller._emoticons.values():  # noqa: SLF001 - 仅查询缓存路径
            path = state.images.get(unique)
            if path and path.exists():
                return path
        base = CACHE_DIR / "emoticons"
        if not base.exists():
            return None
        safe = "".join(ch if ch.isalnum() or ch in "_.-" else "_" for ch in unique).strip("._")[:80]
        for folder in base.glob("*/images"):
            for ext in (".png", ".gif", ".jpg", ".jpeg", ".webp"):
                candidate = folder / f"{safe}{ext}"
                if candidate.exists():
                    return candidate
        return None

    def _clear(self) -> None:
        self.text.clear()

    def _export(self) -> None:
        default = str(APP_DIR / f"biligo_{time.strftime('%Y%m%d_%H%M%S')}.log")
        path, _ = QFileDialog.getSaveFileName(self, "导出运行日志", default, "日志文件 (*.log);;文本文件 (*.txt)")
        if not path:
            return
        try:
            Path(path).write_text(self.text.toPlainText(), encoding="utf-8")
        except OSError as exc:
            self.controller.notify("toast", level="error", message=f"导出失败：{exc}")
            return
        self.controller.notify("toast", level="success", message="日志已导出")

    def on_event(self, event: str, payload: dict[str, Any]) -> None:
        return None
