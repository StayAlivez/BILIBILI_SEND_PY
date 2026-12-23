"""通用界面组件：卡片、徽标、任务卡、表单辅助。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..auth import (
    STATE_CHECKING,
    STATE_EMPTY,
    STATE_EXPIRED,
    STATE_MALFORMED,
    STATE_NETWORK_ERROR,
    STATE_UNVERIFIED,
    STATE_VALID,
    CookieState,
)
from ..config import SOURCE_LABELS, SOURCE_POOL, TaskConfig
from . import theme

TONE_STYLES = {
    "pink": ("#FFF1F5", "#E85C86", "#FFD3E0"),
    "blue": ("#EAF8FF", "#0099D0", "#BDE9FA"),
    "green": ("#EAF8EF", "#15803D", "#C8EBD5"),
    "gray": ("#F2F3F5", "#61666D", "#E3E5E7"),
    "red": ("#FEF0EF", "#D92D20", "#FBD3CE"),
    "orange": ("#FFF7E6", "#C77700", "#FFE3B0"),
    "purple": ("#F3F0FF", "#6B4EFF", "#DDD4FF"),
}


def apply_shadow(widget: QWidget, blur: int = 24, alpha: int = 16, y_offset: int = 4) -> None:
    effect = QGraphicsDropShadowEffect(widget)
    effect.setBlurRadius(blur)
    effect.setColor(QColor(17, 24, 39, alpha))
    effect.setOffset(0, y_offset)
    widget.setGraphicsEffect(effect)


class Card(QFrame):
    """白色圆角卡片，可选标题行。"""

    def __init__(self, title: str = "", subtitle: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("card")
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(16, 14, 16, 16)
        self.body.setSpacing(10)
        self.header: QHBoxLayout | None = None
        self.title_label: QLabel | None = None
        self.subtitle_label: QLabel | None = None
        if title:
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(8)
            self.title_label = QLabel(title)
            self.title_label.setObjectName("sectionTitle")
            row.addWidget(self.title_label)
            if subtitle:
                self.subtitle_label = QLabel(subtitle)
                self.subtitle_label.setObjectName("hintLabel")
                row.addWidget(self.subtitle_label)
            row.addStretch(1)
            self.header = row
            self.body.addLayout(row)

    def add_heading_widget(self, widget: QWidget) -> None:
        if self.header is not None:
            self.header.addWidget(widget)


class Badge(QLabel):
    """圆角状态徽标。"""

    def __init__(self, text: str = "", tone: str = "gray", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.set_state(text, tone)

    def set_state(self, text: str, tone: str = "gray") -> None:
        bg, fg, border = TONE_STYLES.get(tone, TONE_STYLES["gray"])
        self.setText(text)
        self.setStyleSheet(
            f"QLabel {{ background: {bg}; color: {fg}; border: 1px solid {border};"
            " border-radius: 10px; padding: 2px 9px; font-size: 12px; font-weight: 600; }"
        )


class SectionLabel(QLabel):
    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setObjectName("sectionTitle")


class MutedLabel(QLabel):
    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setObjectName("mutedLabel")
        self.setWordWrap(True)


def button(text: str, object_name: str = "", tooltip: str = "", parent: QWidget | None = None) -> QPushButton:
    btn = QPushButton(text, parent)
    if object_name:
        btn.setObjectName(object_name)
    if tooltip:
        btn.setToolTip(tooltip)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    return btn


def divider() -> QFrame:
    line = QFrame()
    line.setFixedHeight(1)
    line.setStyleSheet(f"background: {theme.BORDER_LIGHT}; border: none;")
    return line


def clear_layout(layout: QLayout | None) -> None:
    if layout is None:
        return
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        child = item.layout()
        if widget is not None:
            widget.deleteLater()
        elif child is not None:
            clear_layout(child)


def set_invalid(widget: QWidget, invalid: bool) -> None:
    widget.setProperty("invalid", "true" if invalid else "false")
    theme.repolish(widget)


def make_spin(minimum: int, maximum: int, suffix: str = "", width: int = 110) -> QSpinBox:
    spin = QSpinBox()
    spin.setRange(minimum, maximum)
    if suffix:
        spin.setSuffix(suffix)
    spin.setFixedWidth(width)
    spin.setButtonSymbols(QSpinBox.ButtonSymbols.UpDownArrows)
    return spin


def make_combo(width: int = 160) -> QComboBox:
    combo = QComboBox()
    combo.setFixedWidth(width)
    combo.setMaxVisibleItems(12)
    return combo


def form_row(label: str, widget: QWidget, hint: str = "") -> QWidget:
    row = QWidget()
    layout = QHBoxLayout(row)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(10)
    lbl = QLabel(label)
    lbl.setFixedWidth(92)
    lbl.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: 13px;")
    layout.addWidget(lbl)
    layout.addWidget(widget)
    if hint:
        hint_lbl = QLabel(hint)
        hint_lbl.setObjectName("hintLabel")
        layout.addWidget(hint_lbl, 1)
    else:
        layout.addStretch(1)
    return row


class TaskCard(QFrame):
    """侧边栏里的任务卡片。"""

    clicked = Signal(str)

    def __init__(self, task: TaskConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.task_id = task.id
        self.setObjectName("taskCard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(74)
        self._selected = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 9, 12, 8)
        layout.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(6)
        self.title_label = QLabel()
        self.title_label.setStyleSheet(f"font-size: 13px; font-weight: 700; color: {theme.TEXT};")
        self.title_label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        top.addWidget(self.title_label, 1)
        self.status_label = QLabel()
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(self.status_label)
        layout.addLayout(top)
        bottom = QHBoxLayout()
        bottom.setSpacing(6)
        self.sub_label = QLabel()
        self.sub_label.setStyleSheet(f"font-size: 11px; color: {theme.TEXT_MUTED};")
        bottom.addWidget(self.sub_label, 1)
        self.account_label = QLabel()
        self.account_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        bottom.addWidget(self.account_label)
        layout.addLayout(bottom)
        self._apply_style()

    def _apply_style(self) -> None:
        if self._selected:
            self.setStyleSheet(
                f"QFrame#taskCard {{ background: {theme.PINK_SOFT}; border: 1.5px solid {theme.PINK};"
                " border-radius: 11px; }"
            )
        else:
            self.setStyleSheet(
                "QFrame#taskCard { background: transparent; border: 1px solid transparent; border-radius: 11px; }"
                f"QFrame#taskCard:hover {{ background: #F7F8FA; border: 1px solid {theme.BORDER}; }}"
            )

    def set_selected(self, selected: bool) -> None:
        if self._selected != selected:
            self._selected = selected
            self._apply_style()

    def set_data(self, task: TaskConfig, cookie: CookieState, running: bool, status_text: str, account_text: str) -> None:
        self.title_label.setText(task.display_name)
        self.sub_label.setText(f"房间 {task.room_id} · {SOURCE_LABELS.get(task.source, task.source)}")
        if running:
            self.status_label.setText(f"● {status_text}")
            self.status_label.setStyleSheet(f"color: {theme.PINK_PRESSED}; font-size: 11px; font-weight: 600;")
        else:
            self.status_label.setText(status_text)
            self.status_label.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 11px;")
        self.account_label.setText(account_text)
        if cookie.state == STATE_VALID:
            color = theme.SUCCESS
        elif cookie.state in (STATE_EXPIRED, STATE_MALFORMED):
            color = theme.DANGER
        elif cookie.state == STATE_CHECKING:
            color = theme.BLUE
        elif cookie.state == STATE_NETWORK_ERROR:
            color = theme.WARNING
        elif cookie.state == STATE_UNVERIFIED:
            color = theme.TEXT_SECONDARY
        else:
            color = theme.TEXT_MUTED
        self.account_label.setStyleSheet(f"color: {color}; font-size: 11px; font-weight: 600;")
        self.setToolTip(
            f"{task.display_name}\n房间：{task.room_id}\n来源：{SOURCE_LABELS.get(task.source, task.source)}"
            f"\n账号：{account_text}\nCookie：{cookie.short_detail}"
        )

    def mousePressEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.task_id)
        super().mousePressEvent(event)


def cookie_badge_text(cookie: CookieState) -> tuple[str, str]:
    """Cookie 状态 -> (Badge 文案, tone)。"""
    if cookie.state == STATE_VALID:
        text = f"● 已登录 · {cookie.uname or ('UID ' + cookie.uid if cookie.uid else '账号有效')}"
        return text, "green"
    if cookie.state == STATE_CHECKING:
        return "◌ 正在验证登录…", "blue"
    if cookie.state == STATE_EXPIRED:
        return "● Cookie 已失效", "red"
    if cookie.state == STATE_MALFORMED:
        return "● Cookie 格式不完整", "red"
    if cookie.state == STATE_NETWORK_ERROR:
        return "● 验证失败（网络）", "orange"
    if cookie.state == STATE_UNVERIFIED:
        return "● 未验证", "gray"
    return "○ 未填写 Cookie", "gray"


def account_short_text(cookie: CookieState, has_cookie: bool) -> str:
    if not has_cookie and cookie.state == STATE_EMPTY:
        return "未配置"
    if cookie.state == STATE_VALID:
        return cookie.uname or (f"UID {cookie.uid}" if cookie.uid else "已登录")
    if cookie.state == STATE_CHECKING:
        return "验证中"
    if cookie.state == STATE_EXPIRED:
        return "已失效"
    if cookie.state == STATE_MALFORMED:
        return "格式错误"
    if cookie.state == STATE_NETWORK_ERROR:
        return "未验证"
    if cookie.state == STATE_UNVERIFIED:
        return "未验证"
    return "未配置"


def load_emoticon_pixmap(images: dict[str, Path], unique: str, size: int = 44) -> QPixmap | None:
    path = images.get(unique)
    if path is None or not Path(path).exists():
        return None
    pix = QPixmap(str(path))
    if pix.isNull():
        return None
    return pix.scaled(
        QSize(size, size),
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )


def make_color_combo() -> QComboBox:
    combo = make_combo(190)
    return combo


def fill_color_combo(combo: QComboBox, options: list[tuple[str, int]], selected: int) -> None:
    from .theme import color_swatch_icon

    combo.blockSignals(True)
    combo.clear()
    found = False
    for name, value in options:
        combo.addItem(color_swatch_icon(value), f"{name} ({value})", value)
        if value == selected:
            found = True
    if not found:
        combo.addItem(color_swatch_icon(selected), f"当前颜色 ({selected})", selected)
    for index in range(combo.count()):
        if combo.itemData(index) == selected:
            combo.setCurrentIndex(index)
            break
    combo.blockSignals(False)


def fill_position_combo(combo: QComboBox, options: list[tuple[str, int]], selected: int) -> None:
    combo.blockSignals(True)
    combo.clear()
    for name, value in options:
        combo.addItem(name, value)
    for index in range(combo.count()):
        if combo.itemData(index) == selected:
            combo.setCurrentIndex(index)
            break
    if combo.count() and combo.currentData() != selected:
        combo.addItem(f"当前位置 ({selected})", selected)
        combo.setCurrentIndex(combo.count() - 1)
    combo.blockSignals(False)
