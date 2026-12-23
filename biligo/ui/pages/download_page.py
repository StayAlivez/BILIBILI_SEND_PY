"""B 站视频下载页：内置 yt-dlp + ffmpeg，支持画质选择与实时进度。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ...config import DOWNLOAD_DIR
from ...controller import AppController, DownloadState
from .. import theme
from ..widgets import Badge, Card, MutedLabel, button, clear_layout

QUALITIES: list[tuple[str, str]] = [
    ("best", "最高画质（自动合并）"),
    ("1080p", "1080P"),
    ("720p", "720P"),
    ("480p", "480P"),
    ("audio", "仅音频 MP3"),
]


class DownloadCard(QFrame):
    def __init__(
        self,
        state: DownloadState,
        on_cancel: Callable[[str], None],
        on_remove: Callable[[str], None],
    ) -> None:
        super().__init__()
        self.download_id = state.id
        self._on_cancel = on_cancel
        self._on_remove = on_remove
        self.setObjectName("card")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(8)
        head = QHBoxLayout()
        head.setSpacing(8)
        self.title_label = QLabel()
        self.title_label.setStyleSheet(f"font-size: 14px; font-weight: 700; color: {theme.TEXT};")
        self.title_label.setWordWrap(True)
        head.addWidget(self.title_label, 1)
        self.badge = Badge("等待中", "gray")
        head.addWidget(self.badge)
        layout.addLayout(head)
        self.url_label = QLabel()
        self.url_label.setObjectName("hintLabel")
        self.url_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.url_label)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self.progress.setFixedHeight(10)
        layout.addWidget(self.progress)
        foot = QHBoxLayout()
        foot.setSpacing(8)
        self.status_label = QLabel("")
        self.status_label.setObjectName("mutedLabel")
        foot.addWidget(self.status_label, 1)
        self.open_file_btn = button("打开文件", "outlineBlueButton")
        self.open_file_btn.clicked.connect(self._open_file)
        self.open_folder_btn = button("打开目录", "ghostButton")
        self.open_folder_btn.clicked.connect(self._open_folder)
        self.cancel_btn = button("取消", "dangerButton")
        self.cancel_btn.clicked.connect(lambda: self._on_cancel(self.download_id))
        self.remove_btn = button("移除", "ghostButton")
        self.remove_btn.clicked.connect(lambda: self._on_remove(self.download_id))
        for btn in (self.open_file_btn, self.open_folder_btn, self.cancel_btn, self.remove_btn):
            foot.addWidget(btn)
        layout.addLayout(foot)
        self.update_state(state)

    def _open_file(self) -> None:
        text = self.title_label.property("filename") or ""
        if text and Path(text).exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(text))

    def _open_folder(self) -> None:
        text = self.title_label.property("filename") or ""
        folder = Path(text).parent if text else Path(self.title_label.property("out_dir") or DOWNLOAD_DIR)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def update_state(self, state: DownloadState) -> None:
        title = state.title if state.title and state.title != "等待开始…" else state.url
        if state.status == "done" and state.filename:
            title = Path(state.filename).name
        self.title_label.setText(title)
        self.title_label.setToolTip(state.filename or state.url)
        self.title_label.setProperty("filename", state.filename)
        self.title_label.setProperty("out_dir", state.out_dir)
        self.url_label.setText(f"{state.url} · {state.out_dir}")
        self.progress.setValue(int(max(0.0, min(1.0, state.progress)) * 1000))
        mapping = {
            "queued": ("排队中", "gray"),
            "running": ("下载中", "blue"),
            "done": ("已完成", "green"),
            "cancelled": ("已取消", "gray"),
            "error": ("失败", "red"),
        }
        label, tone = mapping.get(state.status, (state.status, "gray"))
        if state.status == "running":
            self.badge.set_state(f"● {label}", tone)
            self.progress.setObjectName("blueProgress")
            self.progress.style().unpolish(self.progress)
            self.progress.style().polish(self.progress)
        else:
            self.badge.set_state(label, tone)
            if state.status == "done":
                self.progress.setObjectName("greenProgress")
                self.progress.style().unpolish(self.progress)
                self.progress.style().polish(self.progress)
        if state.status == "running":
            parts = []
            if state.speed:
                parts.append(state.speed)
            if state.eta:
                parts.append(f"剩余 {state.eta}")
            if not parts and state.progress > 0:
                parts.append(f"{state.progress * 100:.1f}%")
            self.status_label.setText(" · ".join(parts) or "正在处理…")
        elif state.status == "done":
            self.status_label.setText(f"已保存到：{state.filename or state.out_dir}")
        elif state.status == "error":
            self.status_label.setText(f"下载失败：{state.error}")
        elif state.status == "cancelled":
            self.status_label.setText("已取消下载")
        else:
            self.status_label.setText("准备开始…")
        self.open_file_btn.setVisible(state.status == "done" and bool(state.filename))
        self.open_folder_btn.setVisible(state.status in ("done", "error", "cancelled"))
        self.cancel_btn.setVisible(state.status in ("queued", "running"))
        self.remove_btn.setVisible(state.status in ("done", "cancelled", "error"))


class DownloadPage(QWidget):
    def __init__(self, controller: AppController, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self._cards: dict[str, DownloadCard] = {}
        self._notice_timer = QTimer(self)
        self._notice_timer.setSingleShot(True)
        self._notice_timer.timeout.connect(lambda: self.notice_label.setText(""))
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(12)
        head = QHBoxLayout()
        title = QLabel("B 站视频下载")
        title.setObjectName("pageTitle")
        head.addWidget(title)
        sub = QLabel("内置 yt-dlp 与 ffmpeg，开箱即用；支持 BV / av / 分享短链")
        sub.setObjectName("mutedLabel")
        head.addWidget(sub)
        head.addStretch(1)
        root.addLayout(head)

        input_card = Card("下载链接与选项")
        url_row = QHBoxLayout()
        url_row.setSpacing(8)
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("粘贴 B 站视频链接，例如 https://www.bilibili.com/video/BV... 或 b23.tv 短链")
        self.url_edit.returnPressed.connect(self._start_download)
        self.paste_btn = button("粘贴", "")
        self.paste_btn.clicked.connect(self._paste)
        url_row.addWidget(self.url_edit, 1)
        url_row.addWidget(self.paste_btn)
        input_card.body.addLayout(url_row)

        opt_row = QHBoxLayout()
        opt_row.setSpacing(8)
        lbl = QLabel("画质")
        lbl.setStyleSheet(f"color: {theme.TEXT_SECONDARY};")
        opt_row.addWidget(lbl)
        self.quality_combo = QComboBox()
        for key, label in QUALITIES:
            self.quality_combo.addItem(label, key)
        self.quality_combo.setFixedWidth(190)
        opt_row.addWidget(self.quality_combo)
        opt_row.addSpacing(8)
        lbl2 = QLabel("保存到")
        lbl2.setStyleSheet(f"color: {theme.TEXT_SECONDARY};")
        opt_row.addWidget(lbl2)
        self.dir_edit = QLineEdit(str(DOWNLOAD_DIR))
        opt_row.addWidget(self.dir_edit, 1)
        self.browse_btn = button("浏览…", "")
        self.browse_btn.clicked.connect(self._browse_dir)
        opt_row.addWidget(self.browse_btn)
        self.start_btn = button("开始下载", "primaryButton")
        self.start_btn.clicked.connect(self._start_download)
        opt_row.addWidget(self.start_btn)
        input_card.body.addLayout(opt_row)
        hints = QHBoxLayout()
        self.notice_label = QLabel("")
        self.notice_label.setObjectName("errorLabel")
        hints.addWidget(self.notice_label)
        hint = QLabel("下载会自动使用当前任务的 Cookie 尝试解锁更高清晰度；1080P 以上通常需要大会员。")
        hint.setObjectName("hintLabel")
        hints.addWidget(hint, 1)
        input_card.body.addLayout(hints)
        root.addWidget(input_card)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.container = QWidget()
        self.vbox = QVBoxLayout(self.container)
        self.vbox.setContentsMargins(0, 0, 4, 0)
        self.vbox.setSpacing(10)
        self.scroll.setWidget(self.container)
        root.addWidget(self.scroll, 1)
        self._sync_cards()

    # ------------------------------------------------------------------ 操作
    def _paste(self) -> None:
        from PySide6.QtWidgets import QApplication

        text = QApplication.clipboard().text().strip()
        if text:
            self.url_edit.setText(text)
        else:
            self._notice("剪贴板里没有文本内容")

    def _notice(self, message: str, duration: int = 4000) -> None:
        self.notice_label.setText(message)
        self._notice_timer.start(duration)

    def _browse_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择下载保存目录", self.dir_edit.text().strip() or str(DOWNLOAD_DIR))
        if path:
            self.dir_edit.setText(path)

    def _start_download(self) -> None:
        url = self.url_edit.text().strip()
        if not url:
            self._notice("请先输入视频链接")
            return
        out_dir = self.dir_edit.text().strip() or str(DOWNLOAD_DIR)
        quality = self.quality_combo.currentData() or "best"
        try:
            self.controller.start_video_download(url, quality, out_dir)
        except ValueError as exc:
            self._notice(str(exc))
            return
        except OSError as exc:
            self._notice(f"无法使用保存目录：{exc}")
            return
        self._notice("")
        self.url_edit.clear()

    # ------------------------------------------------------------------ 列表
    def _sync_cards(self) -> None:
        downloads = list(self.controller.downloads.values())
        existing_ids = set(self._cards)
        wanted_ids = {d.id for d in downloads}
        for stale in existing_ids - wanted_ids:
            card = self._cards.pop(stale)
            self.vbox.removeWidget(card)
            card.deleteLater()
        if not downloads:
            if self.vbox.count() == 0:
                empty = QLabel("还没有下载任务\n\n粘贴 B 站视频链接，选择画质后点击「开始下载」。")
                empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
                empty.setStyleSheet(
                    f"color: {theme.TEXT_MUTED}; font-size: 13px; border: 1px dashed {theme.BORDER};"
                    " border-radius: 12px; padding: 54px; background: transparent;"
                )
                empty.setObjectName("downloadEmpty")
                self.vbox.addWidget(empty)
            return
        if self.vbox.count() and self.vbox.itemAt(self.vbox.count() - 1).widget() is not None:
            last = self.vbox.itemAt(self.vbox.count() - 1).widget()
            if last.objectName() == "downloadEmpty":
                self.vbox.removeWidget(last)
                last.deleteLater()
        for download in downloads:
            card = self._cards.get(download.id)
            if card is None:
                card = DownloadCard(download, self.controller.cancel_video_download, self._remove)
                self._cards[download.id] = card
                self.vbox.addWidget(card)
            else:
                card.update_state(download)

    def _remove(self, download_id: str) -> None:
        self.controller.remove_video_download(download_id)
        self._sync_cards()

    def on_event(self, event: str, payload: dict[str, Any]) -> None:
        if event in ("download_changed", "downloads_changed"):
            self._sync_cards()
