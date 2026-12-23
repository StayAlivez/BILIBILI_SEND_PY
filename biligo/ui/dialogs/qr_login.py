"""B 站扫码登录对话框。"""

from __future__ import annotations

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap
from PySide6.QtWidgets import QDialog, QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ...controller import AppController
from .. import theme
from ..widgets import button


class _GenerateThread(QThread):
    ok = Signal(str, str)
    fail = Signal(str)

    def __init__(self, controller: AppController) -> None:
        super().__init__()
        self.controller = controller

    def run(self) -> None:
        try:
            key, url = self.controller.qr_generate()
            self.ok.emit(key, url)
        except Exception as exc:  # noqa: BLE001
            self.fail.emit(str(exc))


class _PollThread(QThread):
    polled = Signal(object)

    def __init__(self, controller: AppController, key: str) -> None:
        super().__init__()
        self.controller = controller
        self.key = key

    def run(self) -> None:
        try:
            self.polled.emit(self.controller.qr_poll(self.key))
        except Exception as exc:  # noqa: BLE001
            self.polled.emit(exc)


def render_qr(url: str, target: int = 232) -> QPixmap:
    import qrcode

    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=1,
        border=2,
    )
    qr.add_data(url)
    qr.make(fit=True)
    matrix = qr.get_matrix()
    n = len(matrix)
    scale = max(3, target // max(1, n))
    size = n * scale
    image = QImage(size, size, QImage.Format.Format_RGB32)
    image.fill(QColor("#FFFFFF"))
    painter = QPainter(image)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#18191C"))
    for row, cells in enumerate(matrix):
        for col, dark in enumerate(cells):
            if dark:
                painter.drawRect(col * scale, row * scale, scale, scale)
    painter.end()
    return QPixmap.fromImage(image)


class QrLoginDialog(QDialog):
    """展示二维码并轮询扫码状态，成功后通过 ``logged_in`` 返回 Cookie。"""

    logged_in = Signal(str)

    def __init__(self, controller: AppController, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self._key = ""
        self._polling = False
        self._threads: list[QThread] = []
        self._timer = QTimer(self)
        self._timer.setInterval(1600)
        self._timer.timeout.connect(self._poll)
        self._closed = False
        self.setWindowTitle("扫码登录 B 站")
        self.setFixedSize(392, 510)
        self.setStyleSheet(f"QDialog {{ background: {theme.CARD}; }}")

        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 22)
        root.setSpacing(10)

        title = QLabel("扫码登录 B 站")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setStyleSheet(f"font-size: 20px; font-weight: 800; color: {theme.TEXT};")
        root.addWidget(title)
        subtitle = QLabel("使用哔哩哔哩手机客户端扫描二维码")
        subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        subtitle.setObjectName("mutedLabel")
        root.addWidget(subtitle)

        holder = QFrame()
        holder.setFixedSize(256, 256)
        holder.setStyleSheet(
            f"QFrame {{ background: #FFFFFF; border: 1px solid {theme.BORDER}; border-radius: 16px; }}"
        )
        holder_layout = QVBoxLayout(holder)
        holder_layout.setContentsMargins(10, 10, 10, 10)
        self.qr_label = QLabel()
        self.qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        holder_layout.addWidget(self.qr_label)
        holder_row = QHBoxLayout()
        holder_row.addStretch(1)
        holder_row.addWidget(holder)
        holder_row.addStretch(1)
        root.addLayout(holder_row)

        self.status_label = QLabel("正在生成二维码…")
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_label.setStyleSheet(f"font-size: 13px; font-weight: 600; color: {theme.TEXT_SECONDARY};")
        self.status_label.setWordWrap(True)
        self.status_label.setMinimumHeight(38)
        root.addWidget(self.status_label)

        hint = QLabel("登录成功后将自动写入当前任务的 Cookie，并验证登录状态。")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint.setObjectName("hintLabel")
        hint.setWordWrap(True)
        root.addWidget(hint)

        btns = QHBoxLayout()
        btns.setSpacing(10)
        self.refresh_btn = button("刷新二维码", "outlineBlueButton")
        self.refresh_btn.clicked.connect(self.start_generate)
        self.cancel_btn = button("取消", "ghostButton")
        self.cancel_btn.clicked.connect(self.reject)
        btns.addWidget(self.refresh_btn, 1)
        btns.addWidget(self.cancel_btn, 1)
        root.addLayout(btns)
        QTimer.singleShot(60, self.start_generate)

    def _set_status(self, text: str, color: str) -> None:
        self.status_label.setText(text)
        self.status_label.setStyleSheet(f"font-size: 13px; font-weight: 600; color: {color};")

    def start_generate(self) -> None:
        self._timer.stop()
        self._key = ""
        self._polling = False
        self.refresh_btn.setEnabled(False)
        self._set_status("正在生成二维码…", theme.TEXT_SECONDARY)
        self.qr_label.clear()
        thread = _GenerateThread(self.controller)
        thread.ok.connect(self._on_generated)
        thread.fail.connect(self._on_generate_failed)
        thread.finished.connect(lambda t=thread: self._cleanup_thread(t))
        self._threads.append(thread)
        thread.start()

    def _cleanup_thread(self, thread: QThread) -> None:
        if thread in self._threads:
            self._threads.remove(thread)
        thread.deleteLater()

    def _on_generated(self, key: str, url: str) -> None:
        if self._closed:
            return
        self._key = key
        self.refresh_btn.setEnabled(True)
        try:
            pix = render_qr(url)
            self.qr_label.setPixmap(pix)
        except Exception as exc:  # noqa: BLE001
            self._set_status(f"二维码生成失败：{exc}", theme.DANGER)
            return
        self._set_status("请使用哔哩哔哩 App 扫码", theme.TEXT)
        self._timer.start()

    def _on_generate_failed(self, message: str) -> None:
        if self._closed:
            return
        self.refresh_btn.setEnabled(True)
        self._set_status(f"获取二维码失败：{message}", theme.DANGER)

    def _poll(self) -> None:
        if self._closed or not self._key or self._polling:
            return
        self._polling = True
        thread = _PollThread(self.controller, self._key)
        thread.polled.connect(self._on_polled)
        thread.finished.connect(lambda t=thread: self._cleanup_thread(t))
        self._threads.append(thread)
        thread.start()

    def _on_polled(self, status) -> None:  # type: ignore[no-untyped-def]
        self._polling = False
        if self._closed:
            return
        if isinstance(status, Exception):
            self._set_status(f"网络异常：{status}", theme.WARNING)
            return
        state = status.state
        if state == "waiting":
            self._set_status("等待扫码…", theme.TEXT_SECONDARY)
        elif state == "scanned":
            self._set_status("已扫码，请在手机上确认登录", theme.BLUE)
        elif state == "expired":
            self._timer.stop()
            self._set_status("二维码已过期，请点击「刷新二维码」", theme.DANGER)
        elif state == "success":
            self._timer.stop()
            self.qr_label.clear()
            self._set_status("登录成功，正在写入 Cookie…", theme.SUCCESS)
            QTimer.singleShot(320, lambda cookie=status.cookie: self._finish_success(cookie))
        else:
            self._set_status(status.message or "扫码登录失败", theme.DANGER)

    def _finish_success(self, cookie: str) -> None:
        if self._closed:
            return
        self.logged_in.emit(cookie)
        self.accept()

    def _stop_threads(self) -> None:
        for thread in list(self._threads):
            try:
                if thread.isRunning() and not thread.wait(300):
                    thread.terminate()
                    thread.wait(150)
            except Exception:  # noqa: BLE001
                pass

    def done(self, result: int) -> None:  # type: ignore[override]
        self._closed = True
        self._timer.stop()
        self._stop_threads()
        super().done(result)

    def closeEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        self._closed = True
        self._timer.stop()
        self._stop_threads()
        super().closeEvent(event)
