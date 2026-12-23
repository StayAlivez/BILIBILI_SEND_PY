"""直播观看页：内置 QtMultimedia 播放器，直接在 BiliGo 内看当前任务直播间。"""

from __future__ import annotations

import logging
from typing import Any

from PySide6.QtCore import QThread, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QKeyEvent
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QSlider,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ...client import BilibiliClient, LivePlayInfo, RoomInfo
from ...config import SOURCE_LABELS
from ...controller import AppController
from .. import theme
from ..widgets import Badge, button

log = logging.getLogger(__name__)


class _VideoWidget(QVideoWidget):
    def keyPressEvent(self, event: QKeyEvent) -> None:  # type: ignore[override]
        if event.key() == Qt.Key.Key_Escape and self.isFullScreen():
            self.setFullScreen(False)
            return
        super().keyPressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # type: ignore[override]
        self.setFullScreen(not self.isFullScreen())
        super().mouseDoubleClickEvent(event)


class _LiveInfoThread(QThread):
    done = Signal(int, object, object)
    failed = Signal(int, str)

    def __init__(self, request_id: int, task, timeout: float) -> None:
        super().__init__()
        self.request_id = request_id
        self.task = task
        self.timeout = timeout

    def run(self) -> None:
        try:
            client = BilibiliClient(self.task.cookie or "", timeout=max(self.timeout, 6.0))
            room: RoomInfo | None = None
            try:
                room = client.resolve_room(self.task.room_id)
            except Exception:  # noqa: BLE001
                room = None
            real_id = room.room_id if room else self.task.room_id
            info = client.get_live_play_info(real_id)
            self.done.emit(self.request_id, room, info)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(self.request_id, str(exc))


class LivePage(QWidget):
    def __init__(self, controller: AppController, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self.task_id = ""
        self._request_id = 0
        self._threads: list[QThread] = []
        self._playing = False
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(8)
        title = QLabel("直播观看")
        title.setObjectName("pageTitle")
        head.addWidget(title)
        self.task_label = QLabel("当前任务：—")
        self.task_label.setObjectName("mutedLabel")
        head.addWidget(self.task_label)
        self.live_badge = Badge("未检测", "gray")
        head.addWidget(self.live_badge)
        head.addStretch(1)
        self.open_browser_btn = button("在浏览器打开", "linkButton")
        self.open_browser_btn.clicked.connect(self._open_browser)
        head.addWidget(self.open_browser_btn)
        root.addLayout(head)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.play_btn = button("▶  播放直播", "primaryButton")
        self.play_btn.clicked.connect(self.play_stream)
        bar.addWidget(self.play_btn)
        self.stop_btn = button("■  停止", "dangerButton")
        self.stop_btn.clicked.connect(self.stop_stream)
        self.stop_btn.setEnabled(False)
        bar.addWidget(self.stop_btn)
        bar.addSpacing(8)
        self.volume_label = QLabel("音量")
        self.volume_label.setObjectName("mutedLabel")
        bar.addWidget(self.volume_label)
        self.volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(65)
        self.volume_slider.setFixedWidth(130)
        self.volume_slider.valueChanged.connect(self._on_volume)
        bar.addWidget(self.volume_slider)
        self.fullscreen_btn = button("全屏", "ghostButton")
        self.fullscreen_btn.clicked.connect(self._toggle_fullscreen)
        self.fullscreen_btn.setEnabled(False)
        bar.addWidget(self.fullscreen_btn)
        bar.addStretch(1)
        self.status_label = QLabel("")
        self.status_label.setObjectName("mutedLabel")
        bar.addWidget(self.status_label)
        self.quality_label = QLabel("")
        self.quality_label.setObjectName("mutedLabel")
        bar.addWidget(self.quality_label)
        root.addLayout(bar)

        self.stack = QStackedWidget()
        self.stack.setStyleSheet("QStackedWidget { background: transparent; }")
        self.placeholder = QFrame()
        self.placeholder.setObjectName("videoPlaceholder")
        self.placeholder.setStyleSheet(
            "QFrame#videoPlaceholder { background: #101116; border-radius: 14px; border: 1px solid #1E2028; }"
        )
        pl = QVBoxLayout(self.placeholder)
        pl.setContentsMargins(28, 28, 28, 28)
        pl.setSpacing(8)
        pl.addStretch(1)
        logo = QLabel()
        logo.setPixmap(theme.app_logo(64))
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pl.addWidget(logo)
        self.placeholder_title = QLabel("选择任务后点击播放")
        self.placeholder_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.placeholder_title.setStyleSheet("color: #FFFFFF; font-size: 20px; font-weight: 800;")
        pl.addWidget(self.placeholder_title)
        self.placeholder_meta = QLabel("")
        self.placeholder_meta.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.placeholder_meta.setStyleSheet("color: #A6ADB8; font-size: 13px;")
        self.placeholder_meta.setWordWrap(True)
        pl.addWidget(self.placeholder_meta)
        self.placeholder_status = QLabel("")
        self.placeholder_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.placeholder_status.setStyleSheet("color: #FF9BB6; font-size: 13px; font-weight: 600;")
        self.placeholder_status.setWordWrap(True)
        pl.addWidget(self.placeholder_status)
        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.big_play_btn = button("▶  播放直播", "primaryButton")
        self.big_play_btn.setMinimumWidth(180)
        self.big_play_btn.clicked.connect(self.play_stream)
        btn_row.addWidget(self.big_play_btn)
        btn_row.addStretch(1)
        pl.addLayout(btn_row)
        pl.addStretch(1)
        self.stack.addWidget(self.placeholder)

        self.video_widget = _VideoWidget()
        self.video_widget.setStyleSheet("background: #000000;")
        self.video_widget.setMinimumHeight(340)
        self.video_widget.fullScreenChanged.connect(self._on_fullscreen_changed)
        self.stack.addWidget(self.video_widget)
        root.addWidget(self.stack, 1)

        self.hint_label = QLabel("提示：双击视频或点击「全屏」可全屏观看，按 Esc 退出；离开本页会自动停止播放。")
        self.hint_label.setObjectName("hintLabel")
        root.addWidget(self.hint_label)

        self.audio = QAudioOutput(self)
        self.audio.setVolume(0.65)
        self.player = QMediaPlayer(self)
        self.player.setAudioOutput(self.audio)
        self.player.setVideoOutput(self.video_widget)
        self.player.mediaStatusChanged.connect(self._on_media_status)
        self.player.errorOccurred.connect(self._on_player_error)

    # ------------------------------------------------------------------ 任务
    def set_task(self, task_id: str) -> None:
        if task_id == self.task_id:
            self._refresh_labels()
            return
        self.stop_stream()
        self.task_id = task_id
        self._refresh_labels()
        task = self.controller.task(task_id)
        if task and task.room_live_status == 1:
            self._set_placeholder("点击「播放直播」开始观看", "将拉取当前直播间的公开直播流（HLS / H.264）。")
        else:
            self._set_placeholder("点击「播放直播」查看直播", "若主播尚未开播，开播后再次点击播放即可。")

    def _refresh_labels(self) -> None:
        task = self.controller.task(self.task_id) if self.task_id else None
        if task is None:
            self.task_label.setText("当前任务：—")
            self.live_badge.set_state("未检测", "gray")
            return
        self.task_label.setText(f"当前任务：{task.display_name} · 房间 {task.room_id}")
        if task.room_live_status == 1:
            self.live_badge.set_state("● 直播中", "pink")
        elif task.room_title:
            self.live_badge.set_state("○ 未开播", "gray")
        else:
            self.live_badge.set_state("未检测", "gray")
        if not self._playing:
            title = task.room_title or f"直播间 {task.room_id}"
            meta_parts = [f"主播 {task.anchor_name}" if task.anchor_name else "", SOURCE_LABELS.get(task.source, "")]
            if task.room_area:
                meta_parts.append(task.room_area)
            if task.room_online:
                meta_parts.append(f"人气 {task.room_online}")
            self.placeholder_title.setText(title)
            self.placeholder_meta.setText("  ·  ".join(part for part in meta_parts if part))

    def _set_placeholder(self, status: str, meta: str = "") -> None:
        self.placeholder_status.setText(status)
        if hasattr(self, "status_label"):
            self.status_label.setText(status)
        if meta:
            self.placeholder_meta.setText(meta)

    # ------------------------------------------------------------------ 播放控制
    def play_stream(self) -> None:
        if not self.task_id:
            return
        task = self.controller.task(self.task_id)
        if task is None:
            return
        self._request_id += 1
        request_id = self._request_id
        self._stop_player_only()
        self.play_btn.setEnabled(False)
        self.big_play_btn.setEnabled(False)
        self.play_btn.setText("正在获取直播流…")
        self.big_play_btn.setText("正在获取直播流…")
        self._set_placeholder("正在检查开播状态并获取直播流…", "")
        thread = _LiveInfoThread(request_id, task.copy(), self.controller.cfg.timeout_seconds)
        thread.done.connect(self._on_info_ready)
        thread.failed.connect(self._on_info_failed)
        thread.finished.connect(lambda t=thread: self._cleanup_thread(t))
        self._threads.append(thread)
        thread.start()

    def _cleanup_thread(self, thread: QThread) -> None:
        if thread in self._threads:
            self._threads.remove(thread)
        thread.deleteLater()

    def _on_info_ready(self, request_id: int, room: Any, info: Any) -> None:
        if request_id != self._request_id:
            return
        self.play_btn.setEnabled(True)
        self.big_play_btn.setEnabled(True)
        self.play_btn.setText("▶  重新连接")
        self.big_play_btn.setText("▶  播放直播")
        if isinstance(room, RoomInfo) and self.task_id:
            self.controller.update_task(
                self.task_id,
                {
                    "room_title": room.title,
                    "anchor_name": room.anchor,
                    "room_area": room.area,
                    "room_live_status": room.live_status,
                    "room_online": room.online,
                },
            )
            self._refresh_labels()
        if isinstance(info, LivePlayInfo) and info.available:
            self._start_playback(info)
        else:
            message = info.message if isinstance(info, LivePlayInfo) else "无法获取直播流"
            task = self.controller.task(self.task_id)
            if isinstance(room, RoomInfo) and room.live_status != 1:
                message = "主播当前未开播，开播后再点击「播放直播」。"
            self._set_placeholder(message, "可以点击右上角「在浏览器打开」查看直播间页面。")
            self.placeholder_status.setStyleSheet("color: #FF9BB6; font-size: 13px; font-weight: 600;")
            self.quality_label.setText("")

    def _on_info_failed(self, request_id: int, message: str) -> None:
        if request_id != self._request_id:
            return
        self.play_btn.setEnabled(True)
        self.big_play_btn.setEnabled(True)
        self.play_btn.setText("▶  播放直播")
        self.big_play_btn.setText("▶  播放直播")
        self._set_placeholder(f"获取直播流失败：{message}", "请检查网络，或点击右上角「在浏览器打开」。")
        self.quality_label.setText("")

    def _start_playback(self, info: LivePlayInfo) -> None:
        self._playing = True
        self.stack.setCurrentWidget(self.video_widget)
        self.quality_label.setText(f"清晰度：{info.qn_desc or '原画'} · {info.protocol}/{info.format}")
        self.fullscreen_btn.setEnabled(True)
        self.stop_btn.setEnabled(True)
        self._set_placeholder("正在加载直播流…", "")
        self._on_volume(self.volume_slider.value())
        self.player.setSource(QUrl(info.url))
        self.player.play()

    def _stop_player_only(self) -> None:
        self.player.stop()
        try:
            self.player.setSource(QUrl())
        except Exception:  # noqa: BLE001
            pass
        if self.video_widget.isFullScreen():
            self.video_widget.setFullScreen(False)
        self._playing = False
        self.fullscreen_btn.setEnabled(False)
        self.stop_btn.setEnabled(False)

    def stop_stream(self) -> None:
        self._request_id += 1
        self._stop_player_only()
        self.play_btn.setEnabled(True)
        self.big_play_btn.setEnabled(True)
        self.play_btn.setText("▶  播放直播")
        self.big_play_btn.setText("▶  播放直播")
        self.quality_label.setText("")
        self.stack.setCurrentWidget(self.placeholder)
        if self.task_id:
            self._set_placeholder("已停止播放", "")
            self._refresh_labels()

    def _on_volume(self, value: int) -> None:
        self.audio.setVolume(max(0.0, min(1.0, value / 100.0)))

    def _toggle_fullscreen(self) -> None:
        if self.stack.currentWidget() is not self.video_widget:
            return
        self.video_widget.setFullScreen(not self.video_widget.isFullScreen())

    def _on_fullscreen_changed(self, fullscreen: bool) -> None:
        self.fullscreen_btn.setText("退出全屏" if fullscreen else "全屏")

    def _on_media_status(self, status: QMediaPlayer.MediaStatus) -> None:
        if not self._playing:
            return
        if status == QMediaPlayer.MediaStatus.LoadingMedia:
            self._set_placeholder("正在加载直播流…", "")
        elif status == QMediaPlayer.MediaStatus.BufferingMedia:
            self._set_placeholder("缓冲中…", "")
        elif status in (QMediaPlayer.MediaStatus.BufferedMedia, QMediaPlayer.MediaStatus.LoadedMedia):
            self._set_placeholder("正在播放直播", "")
        elif status == QMediaPlayer.MediaStatus.EndOfMedia:
            self._set_placeholder("直播流已结束", "")
        elif status == QMediaPlayer.MediaStatus.InvalidMedia:
            self._set_placeholder("无法播放该直播流，可尝试重新连接或在浏览器打开。", "")

    def _on_player_error(self, _error: QMediaPlayer.Error, message: str) -> None:
        if not self._playing:
            return
        self._set_placeholder(f"播放出错：{message or '未知错误'}", "可以点击「重新连接」或右上角「在浏览器打开」。")
        log.warning("直播播放失败：%s", message)

    def _open_browser(self) -> None:
        task = self.controller.task(self.task_id) if self.task_id else None
        if task:
            QDesktopServices.openUrl(QUrl(f"https://live.bilibili.com/{task.room_id}"))

    def on_shown(self) -> None:
        self._refresh_labels()

    def on_hidden(self) -> None:
        if self._playing or self.stop_btn.isEnabled():
            self.stop_stream()

    def shutdown(self) -> None:
        self._request_id += 1
        self._stop_player_only()
        for thread in list(self._threads):
            try:
                if not thread.wait(600):
                    thread.terminate()
                    thread.wait(200)
            except Exception:  # noqa: BLE001
                pass

    def on_event(self, event: str, payload: dict[str, Any]) -> None:
        task_id = str(payload.get("task_id") or "")
        if event == "task_selected":
            self.set_task(str(payload.get("task_id") or ""))
        elif event == "task_changed" and task_id == self.task_id:
            fields = payload.get("fields") or []
            if any(f in fields for f in ("room_id", "room_title", "anchor_name", "room_live_status", "room_online")):
                self._refresh_labels()
        elif event == "cookie_changed" and task_id == self.task_id:
            pass
