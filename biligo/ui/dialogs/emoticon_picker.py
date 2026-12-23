"""选择直播间可用表情的弹窗。"""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtWidgets import (
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ...client import Emoticon
from ...controller import AppController
from .. import theme
from ..widgets import button, load_emoticon_pixmap


class EmoticonPickerDialog(QDialog):
    def __init__(self, controller: AppController, task_id: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self.task_id = task_id
        self.selected: Emoticon | None = None
        self.setWindowTitle("选择直播间表情")
        self.resize(600, 500)
        self.setStyleSheet(f"QDialog {{ background: {theme.CARD}; }}")
        self._poll = QTimer(self)
        self._poll.setInterval(300)
        self._poll.timeout.connect(self._refresh_if_ready)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(10)
        head = QHBoxLayout()
        title = QLabel("选择直播间表情")
        title.setObjectName("pageTitle")
        head.addWidget(title)
        head.addStretch(1)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索表情名称…")
        self.search.setFixedWidth(190)
        self.search.textChanged.connect(self._render)
        head.addWidget(self.search)
        root.addLayout(head)
        self.hint = QLabel("")
        self.hint.setObjectName("hintLabel")
        self.hint.setWordWrap(True)
        root.addWidget(self.hint)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setStyleSheet(
            f"QScrollArea {{ background: {theme.CARD}; border: 1px solid {theme.BORDER}; border-radius: 12px; }}"
        )
        self.container = QWidget()
        self.grid = QGridLayout(self.container)
        self.grid.setContentsMargins(12, 12, 12, 12)
        self.grid.setSpacing(8)
        self.scroll.setWidget(self.container)
        root.addWidget(self.scroll, 1)
        foot = QHBoxLayout()
        self.state_label = QLabel("")
        self.state_label.setObjectName("mutedLabel")
        foot.addWidget(self.state_label, 1)
        self.fetch_btn = button("拉取直播间表情", "outlineBlueButton")
        self.fetch_btn.clicked.connect(self._fetch)
        foot.addWidget(self.fetch_btn)
        close_btn = button("取消", "")
        close_btn.clicked.connect(self.reject)
        foot.addWidget(close_btn)
        root.addLayout(foot)
        self._build()

    def _fetch(self) -> None:
        self.controller.fetch_emoticons(self.task_id, force=False)
        self._poll.start()

    def _refresh_if_ready(self) -> None:
        state = self.controller.emoticon_state(self.task_id)
        if not state.loading:
            self._poll.stop()
        self._build()

    def _build(self) -> None:
        state = self.controller.emoticon_state(self.task_id)
        self.state_label.setText(state.status or ("正在拉取表情…" if state.loading else ""))
        if not state.loaded:
            self.hint.setText("当前任务的直播间表情还没有拉取，点击右下角「拉取直播间表情」。")
            self.fetch_btn.setVisible(True)
            self._show_empty()
            return
        self.fetch_btn.setVisible(False)
        self.hint.setText(f"仅显示当前账号可用的表情；点击即可选中。{state.status}")
        self._render()

    def _show_empty(self) -> None:
        self._clear_grid()
        label = QLabel("暂无可选表情")
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setObjectName("mutedLabel")
        self.grid.addWidget(label, 0, 0)
        for col in range(6):
            self.grid.setColumnStretch(col, 1)

    def _clear_grid(self) -> None:
        while self.grid.count():
            item = self.grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _render(self) -> None:
        state = self.controller.emoticon_state(self.task_id)
        if not state.loaded:
            return
        keyword = self.search.text().strip().lower()
        options = [
            (pkg, emo)
            for pkg in state.packages
            for emo in pkg.emoticons
            if emo.perm and (not keyword or keyword in emo.name.lower() or keyword in pkg.name.lower())
        ]
        self._clear_grid()
        if not options:
            label = QLabel("没有匹配的可用表情")
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setObjectName("mutedLabel")
            self.grid.addWidget(label, 0, 0)
            return
        columns = 5
        for index, (pkg, emo) in enumerate(options):
            btn = QToolButton()
            btn.setFixedSize(100, 102)
            btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(
                "QToolButton { background: #FAFBFC; border: 1px solid #EEF0F2; border-radius: 10px;"
                " padding: 3px; font-size: 11px; color: #61666D; }"
                f"QToolButton:hover {{ background: {theme.PINK_SOFT}; border-color: {theme.PINK}; }}"
            )
            pix = load_emoticon_pixmap(state.images, emo.unique, 46)
            if pix is not None:
                from PySide6.QtGui import QIcon

                btn.setIcon(QIcon(pix))
                btn.setIconSize(QSize(46, 46))
            name = emo.name
            if len(name) > 8:
                name = name[:7] + "…"
            btn.setText(name)
            btn.setToolTip(f"{pkg.name} / {emo.name}\n{'可拼文字' if emo.combinable else '仅表情'}")
            btn.clicked.connect(lambda _checked=False, e=emo: self._choose(e))
            self.grid.addWidget(btn, index // columns, index % columns)
        for col in range(columns):
            self.grid.setColumnStretch(col, 1)

    def _choose(self, emo: Emoticon) -> None:
        self.selected = emo
        self.accept()

    def done(self, result: int) -> None:  # type: ignore[override]
        self._poll.stop()
        super().done(result)
