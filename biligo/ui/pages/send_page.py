"""发送页：内容来源、发送设置、Cookie、直播间信息、单条弹幕和实时状态。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import QTimer, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ...client import DanmakuConfig, DanmakuOption, Emoticon
from ...config import (
    APP_DIR,
    MAX_FONT_SIZE,
    MAX_INTERVAL_SECONDS,
    MAX_NOVEL_CHUNK,
    MIN_FONT_SIZE,
    MIN_INTERVAL_SECONDS,
    MIN_NOVEL_CHUNK,
    MODE_LABELS,
    MODE_UNIFORM,
    MODE_WEIGHTED,
    SOURCE_LABELS,
    SOURCE_NOVEL,
    SOURCE_POOL,
    SOURCE_REPEAT,
    TaskConfig,
    resolve_path,
    store_path,
)
from ...controller import AppController
from ...messages import MAX_DANMAKU_LENGTH, STANDARD_DANMAKU_LENGTH
from ...novel import NovelError, load_book
from .. import theme
from ..dialogs.emoticon_picker import EmoticonPickerDialog
from ..dialogs.qr_login import QrLoginDialog
from ..widgets import (
    Badge,
    Card,
    MutedLabel,
    button,
    cookie_badge_text,
    divider,
    fill_color_combo,
    fill_position_combo,
    form_row,
    load_emoticon_pixmap,
    make_color_combo,
    make_combo,
    make_spin,
    set_invalid,
)

SOURCE_ITEMS = [(SOURCE_POOL, "弹幕池"), (SOURCE_NOVEL, "说书人"), (SOURCE_REPEAT, "复读机")]


class SendPage(QWidget):
    navigate_library = Signal()

    def __init__(self, controller: AppController, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self.task_id = ""
        self._loading = False
        self._suppress_sync = False
        self._single_emo: Emoticon | None = None
        self._novel_total = 0
        self._novel_title = ""
        self._novel_cache_key: tuple[str, int, float] | None = None
        self._novel_cache_book = None
        self._lock_widgets: list[QWidget] = []
        self._cookie_timer = QTimer(self)
        self._cookie_timer.setSingleShot(True)
        self._cookie_timer.setInterval(700)
        self._cookie_timer.timeout.connect(self._verify_after_pause)
        self._build_ui()

    # ------------------------------------------------------------------ 构建
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        columns = QHBoxLayout(content)
        columns.setContentsMargins(20, 16, 20, 18)
        columns.setSpacing(16)
        left = QVBoxLayout()
        left.setSpacing(14)
        right = QVBoxLayout()
        right.setSpacing(14)
        right_wrap = QWidget()
        right_wrap.setFixedWidth(350)
        right_wrap.setLayout(right)
        right.setContentsMargins(0, 0, 0, 0)
        left.setContentsMargins(0, 0, 0, 0)
        columns.addLayout(left, 1)
        columns.addWidget(right_wrap, 0)
        scroll.setWidget(content)
        root.addWidget(scroll)

        self._build_source_card(left)
        self._build_settings_card(left)
        self._build_cookie_card(left)
        left.addStretch(1)
        self._build_room_card(right)
        self._build_single_card(right)
        self._build_status_card(right)
        right.addStretch(1)

    def _build_source_card(self, parent_layout: QVBoxLayout) -> None:
        card = Card("内容来源", "每个任务独立配置")
        self._lock_widgets.append(card)
        seg = QHBoxLayout()
        seg.setSpacing(8)
        self.source_group = QButtonGroup(self)
        self.source_group.setExclusive(True)
        self.source_buttons: dict[str, QPushButton] = {}
        for value, label in SOURCE_ITEMS:
            btn = QPushButton(label)
            btn.setObjectName("segmentButton")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _checked=False, v=value: self._apply_field("source", v))
            self.source_group.addButton(btn)
            self.source_buttons[value] = btn
            self._lock_widgets.append(btn)
            seg.addWidget(btn)
        seg.addStretch(1)
        card.body.addLayout(seg)

        self.source_stack = QStackedWidget()
        card.body.addWidget(self.source_stack)

        # 弹幕池
        pool = QWidget()
        pool_layout = QVBoxLayout(pool)
        pool_layout.setContentsMargins(0, 2, 0, 0)
        pool_layout.setSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.messages_edit = QLineEdit()
        self.messages_edit.setPlaceholderText("消息 JSON 文件路径")
        self.messages_edit.editingFinished.connect(self._on_messages_path_finished)
        self.messages_browse = button("浏览…")
        self.messages_browse.clicked.connect(self._browse_messages)
        self.messages_open = button("打开消息库", "outlinePinkButton")
        self.messages_open.clicked.connect(self.navigate_library.emit)
        row.addWidget(self.messages_edit, 1)
        row.addWidget(self.messages_browse)
        row.addWidget(self.messages_open)
        pool_layout.addLayout(row)
        self.pool_summary = MutedLabel("")
        pool_layout.addWidget(self.pool_summary)
        self.pool_error = QLabel("")
        self.pool_error.setObjectName("errorLabel")
        self.pool_error.setWordWrap(True)
        self.pool_error.hide()
        pool_layout.addWidget(self.pool_error)
        self.source_stack.addWidget(pool)
        self._lock_widgets.extend([self.messages_edit, self.messages_browse])

        # 说书人
        novel = QWidget()
        novel_layout = QVBoxLayout(novel)
        novel_layout.setContentsMargins(0, 2, 0, 0)
        novel_layout.setSpacing(8)
        nrow = QHBoxLayout()
        nrow.setSpacing(6)
        self.novel_edit = QLineEdit()
        self.novel_edit.setPlaceholderText("选择或输入小说 TXT 文件路径")
        self.novel_edit.editingFinished.connect(self._on_novel_path_finished)
        self.novel_browse = button("选择…")
        self.novel_browse.clicked.connect(self._browse_novel)
        self.novel_load = button("加载 / 切分", "outlineBlueButton")
        self.novel_load.clicked.connect(self._load_novel)
        nrow.addWidget(self.novel_edit, 1)
        nrow.addWidget(self.novel_browse)
        nrow.addWidget(self.novel_load)
        novel_layout.addLayout(nrow)
        nrow2 = QHBoxLayout()
        nrow2.setSpacing(10)
        nrow2.addWidget(QLabel("每段字数"))
        self.novel_chunk_spin = make_spin(MIN_NOVEL_CHUNK, MAX_NOVEL_CHUNK, " 字", 96)
        self.novel_chunk_spin.valueChanged.connect(
            lambda v: self._apply_field("novel_chunk_size", int(v))
        )
        nrow2.addWidget(self.novel_chunk_spin)
        self.novel_reset_btn = button("重置进度", "ghostButton")
        self.novel_reset_btn.clicked.connect(self._reset_novel)
        nrow2.addWidget(self.novel_reset_btn)
        nrow2.addStretch(1)
        novel_layout.addLayout(nrow2)
        self.novel_progress = QProgressBar()
        self.novel_progress.setRange(0, 100)
        self.novel_progress.setFixedHeight(10)
        novel_layout.addWidget(self.novel_progress)
        self.novel_summary = MutedLabel("尚未加载小说")
        novel_layout.addWidget(self.novel_summary)
        self.novel_preview = QLabel("")
        self.novel_preview.setWordWrap(True)
        self.novel_preview.setStyleSheet(
            f"background: #FAFBFC; border: 1px solid {theme.BORDER_LIGHT}; border-radius: 8px;"
            f" padding: 8px 10px; color: {theme.TEXT_SECONDARY}; font-size: 12px;"
        )
        self.novel_preview.hide()
        novel_layout.addWidget(self.novel_preview)
        self.novel_error = QLabel("")
        self.novel_error.setObjectName("errorLabel")
        self.novel_error.setWordWrap(True)
        self.novel_error.hide()
        novel_layout.addWidget(self.novel_error)
        self.source_stack.addWidget(novel)
        self._lock_widgets.extend(
            [self.novel_edit, self.novel_browse, self.novel_load, self.novel_chunk_spin, self.novel_reset_btn]
        )

        # 复读机
        repeat = QWidget()
        repeat_layout = QVBoxLayout(repeat)
        repeat_layout.setContentsMargins(0, 4, 0, 0)
        repeat_layout.addWidget(
            MutedLabel(
                "复读机：每个「发送间隔」内统计直播间弹幕，自动复读出现次数最高的一条；"
                "没有合适弹幕时本轮跳过，需要当前任务的 Cookie。"
            )
        )
        self.source_stack.addWidget(repeat)
        parent_layout.addWidget(card)

    def _build_settings_card(self, parent_layout: QVBoxLayout) -> None:
        card = Card("发送节奏与样式")
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(10)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)

        grid.addWidget(self._field_label("发送间隔"), 0, 0)
        self.interval_spin = make_spin(int(MIN_INTERVAL_SECONDS), int(MAX_INTERVAL_SECONDS), " 秒", 120)
        self.interval_spin.setSingleStep(1)
        self.interval_spin.valueChanged.connect(self._on_interval_changed)
        grid.addWidget(self.interval_spin, 0, 1)

        grid.addWidget(self._field_label("抽取方式"), 0, 2)
        self.mode_combo = make_combo(150)
        self.mode_combo.addItem(MODE_LABELS[MODE_WEIGHTED], MODE_WEIGHTED)
        self.mode_combo.addItem(MODE_LABELS[MODE_UNIFORM], MODE_UNIFORM)
        self.mode_combo.currentIndexChanged.connect(
            lambda _i: self._apply_field("mode", self.mode_combo.currentData())
        )
        grid.addWidget(self.mode_combo, 0, 3)

        grid.addWidget(self._field_label("弹幕颜色"), 1, 0)
        self.color_combo = make_color_combo()
        self.color_combo.currentIndexChanged.connect(self._on_color_changed)
        grid.addWidget(self.color_combo, 1, 1)

        grid.addWidget(self._field_label("字号"), 1, 2)
        self.font_spin = make_spin(MIN_FONT_SIZE, MAX_FONT_SIZE, " px", 100)
        self.font_spin.valueChanged.connect(lambda v: self._apply_field("fontsize", int(v)))
        grid.addWidget(self.font_spin, 1, 3)

        grid.addWidget(self._field_label("弹幕位置"), 2, 0)
        self.position_combo = make_combo(150)
        self.position_combo.currentIndexChanged.connect(self._on_position_changed)
        grid.addWidget(self.position_combo, 2, 1)

        self.avoid_repeat_check = QCheckBox("避免连续两条相同弹幕")
        self.avoid_repeat_check.toggled.connect(
            lambda checked: self._apply_field("avoid_repeat", bool(checked))
        )
        grid.addWidget(self.avoid_repeat_check, 2, 2, 1, 2)
        card.body.addLayout(grid)

        self.permission_label = MutedLabel("权限：尚未检测直播间，发送前会自动按账号可用项回退。")
        card.body.addWidget(self.permission_label)
        self.settings_error = QLabel("")
        self.settings_error.setObjectName("errorLabel")
        self.settings_error.hide()
        card.body.addWidget(self.settings_error)
        self._lock_widgets.extend(
            [self.interval_spin, self.mode_combo, self.color_combo, self.font_spin,
             self.position_combo, self.avoid_repeat_check]
        )
        parent_layout.addWidget(card)

    def _build_cookie_card(self, parent_layout: QVBoxLayout) -> None:
        card = Card("账号 Cookie", "当前任务独立")
        self.cookie_edit = QLineEdit()
        self.cookie_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.cookie_edit.setPlaceholderText("粘贴浏览器 Cookie（含 SESSDATA 与 bili_jct），或点击「扫码登录」")
        self.cookie_edit.setClearButtonEnabled(False)
        self.cookie_edit.textEdited.connect(self._on_cookie_edited)
        self.cookie_edit.returnPressed.connect(self._verify_cookie_now)
        card.body.addWidget(self.cookie_edit)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.cookie_show_btn = button("显示", "ghostButton")
        self.cookie_show_btn.clicked.connect(self._toggle_cookie_visibility)
        self.cookie_paste_btn = button("粘贴", "")
        self.cookie_paste_btn.clicked.connect(self._paste_cookie)
        self.cookie_clear_btn = button("清空", "ghostButton")
        self.cookie_clear_btn.clicked.connect(self._clear_cookie)
        self.cookie_verify_btn = button("验证登录", "outlineBlueButton")
        self.cookie_verify_btn.clicked.connect(self._verify_cookie_now)
        self.cookie_qr_btn = button("扫码登录", "outlinePinkButton")
        self.cookie_qr_btn.clicked.connect(self._qr_login)
        row.addWidget(self.cookie_show_btn)
        row.addWidget(self.cookie_paste_btn)
        row.addWidget(self.cookie_clear_btn)
        row.addStretch(1)
        row.addWidget(self.cookie_verify_btn)
        row.addWidget(self.cookie_qr_btn)
        card.body.addLayout(row)

        state_row = QHBoxLayout()
        state_row.setSpacing(8)
        self.cookie_badge = Badge("○ 未填写 Cookie", "gray")
        state_row.addWidget(self.cookie_badge)
        self.cookie_detail = MutedLabel("")
        state_row.addWidget(self.cookie_detail, 1)
        card.body.addLayout(state_row)
        self.cookie_save_check = QCheckBox("保存所有任务 Cookie 到 config.json（明文，仅本机使用）")
        self.cookie_save_check.toggled.connect(self._on_save_cookie_toggled)
        card.body.addWidget(self.cookie_save_check)
        self._lock_widgets.extend(
            [self.cookie_edit, self.cookie_paste_btn, self.cookie_clear_btn,
             self.cookie_verify_btn, self.cookie_qr_btn]
        )
        parent_layout.addWidget(card)

    def _build_room_card(self, parent_layout: QVBoxLayout) -> None:
        card = Card("直播间信息")
        top = QHBoxLayout()
        top.setSpacing(8)
        self.live_badge = Badge("未检测", "gray")
        top.addWidget(self.live_badge)
        top.addStretch(1)
        self.open_live_btn = button("打开直播间", "linkButton")
        self.open_live_btn.clicked.connect(self._open_live)
        top.addWidget(self.open_live_btn)
        card.body.addLayout(top)
        self.room_title_label = QLabel("尚未检测直播间")
        self.room_title_label.setWordWrap(True)
        self.room_title_label.setStyleSheet(f"font-size: 15px; font-weight: 700; color: {theme.TEXT};")
        card.body.addWidget(self.room_title_label)
        self.room_meta_label = MutedLabel("点击顶部「检测直播间 / 权限」获取主播、分区和人气。")
        card.body.addWidget(self.room_meta_label)
        self.room_id_label = MutedLabel("")
        card.body.addWidget(self.room_id_label)
        parent_layout.addWidget(card)

    def _build_single_card(self, parent_layout: QVBoxLayout) -> None:
        card = Card("单条弹幕", "不影响消息库")
        self.single_edit = QLineEdit()
        self.single_edit.setPlaceholderText("输入要发送的弹幕内容…")
        self.single_edit.textChanged.connect(self._on_single_text_changed)
        card.body.addWidget(self.single_edit)
        meta = QHBoxLayout()
        self.single_count = QLabel(f"0/{MAX_DANMAKU_LENGTH}")
        self.single_count.setObjectName("mutedLabel")
        meta.addWidget(self.single_count)
        meta.addStretch(1)
        card.body.addLayout(meta)

        emo_row = QHBoxLayout()
        emo_row.setSpacing(8)
        self.single_emo_thumb = QLabel()
        self.single_emo_thumb.setFixedSize(36, 36)
        self.single_emo_thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.single_emo_thumb.setStyleSheet(
            f"background: #FAFBFC; border: 1px solid {theme.BORDER_LIGHT}; border-radius: 8px;"
        )
        emo_row.addWidget(self.single_emo_thumb)
        self.single_emo_label = QLabel("未选择表情")
        self.single_emo_label.setObjectName("mutedLabel")
        emo_row.addWidget(self.single_emo_label, 1)
        self.single_emo_choose = button("选择表情", "ghostButton")
        self.single_emo_choose.clicked.connect(self._choose_single_emoji)
        emo_row.addWidget(self.single_emo_choose)
        self.single_emo_remove = button("移除", "ghostButton")
        self.single_emo_remove.clicked.connect(lambda: self._set_single_emoji(None))
        self.single_emo_remove.hide()
        emo_row.addWidget(self.single_emo_remove)
        card.body.addLayout(emo_row)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.single_send_btn = button("发送弹幕", "primaryButton")
        self.single_send_btn.clicked.connect(self._send_single)
        self.single_test_btn = button("发送一条测试", "")
        self.single_test_btn.clicked.connect(self._send_test)
        btn_row.addWidget(self.single_send_btn, 1)
        btn_row.addWidget(self.single_test_btn, 1)
        card.body.addLayout(btn_row)
        self.single_status = QLabel("")
        self.single_status.setObjectName("hintLabel")
        self.single_status.setWordWrap(True)
        card.body.addWidget(self.single_status)
        parent_layout.addWidget(card)

    def _build_status_card(self, parent_layout: QVBoxLayout) -> None:
        card = Card("当前任务状态")
        top = QHBoxLayout()
        self.state_badge = Badge("已停止", "gray")
        top.addWidget(self.state_badge)
        top.addStretch(1)
        self.countdown_label = QLabel("下次发送：—")
        self.countdown_label.setObjectName("mutedLabel")
        top.addWidget(self.countdown_label)
        card.body.addLayout(top)
        self.progress_label = MutedLabel("等待开始")
        card.body.addWidget(self.progress_label)
        stats = QHBoxLayout()
        stats.setSpacing(8)
        self.stat_values: dict[str, QLabel] = {}
        for key, title in (("total", "已发送"), ("ok", "成功"), ("failed", "失败")):
            box = QFrame()
            box.setObjectName("subtleCard")
            box_layout = QVBoxLayout(box)
            box_layout.setContentsMargins(10, 8, 10, 8)
            box_layout.setSpacing(2)
            value_label = QLabel("0")
            value_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            value_label.setStyleSheet(f"font-size: 20px; font-weight: 800; color: {theme.TEXT};")
            title_label = QLabel(title)
            title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            title_label.setObjectName("mutedLabel")
            box_layout.addWidget(value_label)
            box_layout.addWidget(title_label)
            stats.addWidget(box, 1)
            self.stat_values[key] = value_label
        card.body.addLayout(stats)
        parent_layout.addWidget(card)

    @staticmethod
    def _field_label(text: str) -> QLabel:
        label = QLabel(text)
        label.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: 13px;")
        return label

    # ------------------------------------------------------------------ 任务载入
    def set_task(self, task_id: str) -> None:
        self.task_id = task_id
        task = self.controller.task(task_id)
        if task is None:
            return
        self._loading = True
        try:
            self._load_widgets(task)
            self._set_single_emoji(None)
            self.single_edit.clear()
            self.single_status.clear()
        finally:
            self._loading = False
        self._refresh_cookie_widgets()
        self._update_running()
        self._update_status_card()

    def _load_widgets(self, task: TaskConfig) -> None:
        for value, btn in self.source_buttons.items():
            btn.setChecked(value == task.source)
        index = {SOURCE_POOL: 0, SOURCE_NOVEL: 1, SOURCE_REPEAT: 2}.get(task.source, 0)
        self.source_stack.setCurrentIndex(index)
        self.messages_edit.setText(task.messages_file)
        self.messages_open.setEnabled(task.source == SOURCE_POOL)
        self._refresh_library_summary()
        self.novel_edit.setText(task.novel_path)
        self.novel_chunk_spin.setValue(task.novel_chunk_size)
        self._refresh_novel_summary(task, load_preview=True)
        self.interval_spin.setValue(int(round(task.interval_seconds)))
        self.mode_combo.setCurrentIndex(0 if task.mode == MODE_WEIGHTED else 1)
        self.font_spin.setValue(task.fontsize)
        self.avoid_repeat_check.setChecked(task.avoid_repeat)
        self._apply_permission_options(self.controller.permissions_for(task.id))
        self.cookie_save_check.setChecked(self.controller.cfg.save_cookie)
        self._refresh_room_card(task)
        self._refresh_cookie_widgets()

    def _refresh_library_summary(self) -> None:
        if not self.task_id:
            return
        state = self.controller.library_state(self.task_id)
        total = 0
        count = 0
        if not state.error:
            total = len(state.items)
            count = sum(1 for item in state.items if item.usable)
        self.pool_summary.setText(
            f"共 {total} 条，其中 {count} 条参与抽取 · 文件：{self.messages_edit.text().strip() or '—'}"
        )
        if state.error:
            self.pool_error.setText(state.error)
            self.pool_error.show()
        else:
            self.pool_error.hide()

    def _refresh_novel_summary(self, task: TaskConfig, load_preview: bool = False) -> None:
        if task.source == SOURCE_NOVEL and task.novel_path:
            self.novel_edit.setText(task.novel_path)
        if not task.novel_path:
            self._novel_total = 0
            self._novel_title = ""
            self.novel_progress.setValue(0)
            self.novel_summary.setText("尚未选择小说")
            self.novel_preview.hide()
            self.novel_error.hide()
            return
        path = resolve_path(task.novel_path)
        try:
            mtime = path.stat().st_mtime if path.exists() else 0.0
            cache_key = (str(path), int(task.novel_chunk_size), float(mtime))
            if self._novel_cache_key == cache_key and self._novel_cache_book is not None:
                book = self._novel_cache_book
            else:
                book = load_book(path, task.novel_chunk_size)
                self._novel_cache_key = cache_key
                self._novel_cache_book = book
            self._novel_total = len(book)
            self._novel_title = book.title
            index = min(max(0, task.novel_index), max(0, len(book) - 1))
            percent = int(min(task.novel_index, len(book)) * 100 / max(1, len(book)))
            self.novel_progress.setValue(percent)
            self.novel_summary.setText(
                f"《{book.title}》 · 第 {min(task.novel_index + 1, len(book))}/{len(book)} 段（{percent}%）"
            )
            chunk = book.chunks[index] if book.chunks else ""
            self.novel_preview.setText(f"下一段预览：{chunk}")
            self.novel_preview.setVisible(bool(chunk))
            self.novel_error.hide()
        except (NovelError, OSError) as exc:
            self._novel_total = 0
            self._novel_cache_key = None
            self._novel_cache_book = None
            self.novel_progress.setValue(0)
            self.novel_summary.setText("小说尚未加载或文件不可用")
            self.novel_error.setText(str(exc))
            self.novel_error.show()
            self.novel_preview.hide()

    def _apply_permission_options(self, dm: DanmakuConfig | None) -> None:
        task = self.controller.task(self.task_id)
        if task is None:
            return
        colors: list[tuple[str, int]] = list(theme.COLOR_PRESETS)
        positions: list[tuple[str, int]] = list(theme.POSITION_PRESETS)
        if dm is not None and dm.fetched:
            if dm.enabled_colors:
                colors = [(item.name, item.value) for item in dm.enabled_colors]
            if dm.enabled_modes:
                positions = [(item.name, item.value) for item in dm.enabled_modes]
            modes = "、".join(item.name for item in dm.enabled_modes) or "滚动"
            self.permission_label.setText(
                f"权限：{dm.guard_text}｜可用位置：{modes}｜可用颜色：{len(dm.enabled_colors)} 种"
                "（顶部/底部与彩色弹幕通常需要舰长或房管身份）"
            )
            if task.danmaku_mode not in [item.value for item in dm.enabled_modes]:
                self.permission_label.setText(
                    self.permission_label.text() + f"｜当前位置 {task.danmaku_mode} 不可用，发送时自动回退"
                )
        elif dm is not None and not dm.fetched:
            self.permission_label.setText(
                f"权限：获取失败（{dm.message or '网络错误'}），发送时将按账号实际权限自动回退"
            )
        else:
            self.permission_label.setText("权限：尚未检测直播间，发送前会自动按账号可用项回退。")
        fill_color_combo(self.color_combo, colors, task.color)
        fill_position_combo(self.position_combo, positions, task.danmaku_mode)

    def _refresh_cookie_widgets(self) -> None:
        if not self.task_id:
            return
        task = self.controller.task(self.task_id)
        if task is None:
            return
        cookie_state = self.controller.cookie_state(self.task_id)
        if self.cookie_edit.text().strip() != task.cookie and not self.cookie_edit.hasFocus():
            self.cookie_edit.setText(task.cookie)
        text, tone = cookie_badge_text(cookie_state)
        self.cookie_badge.set_state(text, tone)
        detail = cookie_state.message or ""
        if cookie_state.state == "valid":
            detail = f"{cookie_state.detail} · 已验证 {cookie_state.checked_text}"
        self.cookie_detail.setText(detail)
        self.cookie_save_check.blockSignals(True)
        self.cookie_save_check.setChecked(self.controller.cfg.save_cookie)
        self.cookie_save_check.blockSignals(False)

    def _refresh_room_card(self, task: TaskConfig) -> None:
        if task.room_title or task.anchor_name or task.room_live_status:
            if task.room_live_status == 1:
                self.live_badge.set_state("● 直播中", "pink")
            else:
                self.live_badge.set_state("○ 未开播", "gray")
            self.room_title_label.setText(task.room_title or f"直播间 {task.room_id}")
            meta: list[str] = []
            if task.anchor_name:
                meta.append(f"主播 {task.anchor_name}")
            if task.room_area:
                meta.append(task.room_area)
            if task.room_online:
                meta.append(f"人气 {task.room_online}")
            self.room_meta_label.setText(" · ".join(meta) if meta else "暂无更多信息")
            self.room_id_label.setText(f"房间号 {task.room_id}")
        else:
            self.live_badge.set_state("未检测", "gray")
            self.room_title_label.setText("尚未检测直播间")
            self.room_meta_label.setText("点击顶部「检测直播间 / 权限」获取主播、分区和人气。")
            self.room_id_label.setText(f"房间号 {task.room_id}")

    # ------------------------------------------------------------------ 字段应用
    def _apply_field(self, key: str, value: Any) -> None:
        if self._loading or not self.task_id:
            return
        self._suppress_sync = True
        try:
            ok, errors = self.controller.update_task(self.task_id, {key: value})
        finally:
            self._suppress_sync = False
        if errors:
            message = "；".join(errors.values())
            if key in ("messages_file",):
                self.pool_error.setText(message)
                self.pool_error.show()
            elif key in ("novel_path", "novel_chunk_size", "novel_index"):
                self.novel_error.setText(message)
                self.novel_error.show()
            else:
                self.settings_error.setText(message)
                self.settings_error.show()
        elif ok:
            self.settings_error.hide()
            if key == "messages_file":
                self.pool_error.hide()
            if key == "source":
                index = {SOURCE_POOL: 0, SOURCE_NOVEL: 1, SOURCE_REPEAT: 2}.get(str(value), 0)
                self.source_stack.setCurrentIndex(index)
                self.messages_open.setEnabled(
                    str(value) == SOURCE_POOL and not self.controller.is_running(self.task_id)
                )
                task = self.controller.task(self.task_id)
                if task is not None and str(value) == SOURCE_NOVEL:
                    self._refresh_novel_summary(task)

    def _on_messages_path_finished(self) -> None:
        text = self.messages_edit.text().strip()
        if not self.task_id:
            return
        if text:
            self._apply_field("messages_file", text)
        else:
            self._refresh_library_summary()

    def _on_novel_path_finished(self) -> None:
        text = self.novel_edit.text().strip()
        if not self.task_id:
            return
        self._apply_field("novel_path", text)

    def _browse_messages(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择消息 JSON 文件", str(APP_DIR / "messages"), "JSON 文件 (*.json);;所有文件 (*.*)"
        )
        if not path:
            return
        stored = store_path(Path(path))
        self.messages_edit.setText(stored)
        self._apply_field("messages_file", stored)

    def _browse_novel(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择小说文本", str(APP_DIR), "文本文件 (*.txt);;所有文件 (*.*)"
        )
        if not path:
            return
        stored = store_path(Path(path))
        self.novel_edit.setText(stored)
        self._apply_field("novel_path", stored)
        self._load_novel()

    def _load_novel(self) -> None:
        if not self.task_id:
            return
        text = self.novel_edit.text().strip()
        if not text:
            self.novel_error.setText("请先选择小说文件")
            self.novel_error.show()
            return
        self._apply_field("novel_path", text)
        task = self.controller.task(self.task_id)
        if task is None:
            return
        try:
            load_book(resolve_path(task.novel_path), task.novel_chunk_size)
        except NovelError as exc:
            self.novel_error.setText(str(exc))
            self.novel_error.show()
            return
        self.novel_error.hide()
        self._refresh_novel_summary(task, load_preview=True)
        self.controller.notify("toast", level="success", message=f"已加载《{self._novel_title}》：共 {self._novel_total} 段")

    def _reset_novel(self) -> None:
        if not self.task_id:
            return
        self._apply_field("novel_index", 0)
        task = self.controller.task(self.task_id)
        if task:
            self._refresh_novel_summary(task, load_preview=True)

    # ------------------------------------------------------------------ 设置信号
    def _on_interval_changed(self, value: int) -> None:
        # QSpinBox 用整数步进；如果任务设置是小数（如 1.5 秒），保留到最小 1 秒
        self._apply_field("interval_seconds", float(value))

    def _on_color_changed(self, _index: int) -> None:
        value = self.color_combo.currentData()
        if value is not None:
            self._apply_field("color", int(value))

    def _on_position_changed(self, _index: int) -> None:
        value = self.position_combo.currentData()
        if value is not None:
            self._apply_field("danmaku_mode", int(value))

    # ------------------------------------------------------------------ Cookie
    def _on_cookie_edited(self, text: str) -> None:
        if self._loading or not self.task_id:
            return
        self.controller.set_cookie(self.task_id, text, verify=False)
        self._cookie_timer.start()

    def _verify_after_pause(self) -> None:
        if self.task_id and self.cookie_edit.text().strip():
            self.controller.verify_cookie_async(self.task_id, force=True)

    def _verify_cookie_now(self) -> None:
        if not self.task_id:
            return
        self._cookie_timer.stop()
        self.controller.set_cookie(self.task_id, self.cookie_edit.text().strip(), verify=False)
        self.controller.verify_cookie_async(self.task_id, force=True)

    def _toggle_cookie_visibility(self) -> None:
        if self.cookie_edit.echoMode() == QLineEdit.EchoMode.Password:
            self.cookie_edit.setEchoMode(QLineEdit.EchoMode.Normal)
            self.cookie_show_btn.setText("隐藏")
        else:
            self.cookie_edit.setEchoMode(QLineEdit.EchoMode.Password)
            self.cookie_show_btn.setText("显示")

    def _paste_cookie(self) -> None:
        from PySide6.QtWidgets import QApplication

        text = QApplication.clipboard().text().strip()
        if not text:
            self.controller.notify("toast", level="info", message="剪贴板里没有文本内容")
            return
        self.cookie_edit.setText(text)
        self.controller.set_cookie(self.task_id, text, verify=True)
        self.controller.notify("toast", level="info", message="已粘贴 Cookie，正在验证登录状态…")

    def _clear_cookie(self) -> None:
        self._cookie_timer.stop()
        self.cookie_edit.clear()
        if self.task_id:
            self.controller.set_cookie(self.task_id, "", verify=False)

    def _on_save_cookie_toggled(self, checked: bool) -> None:
        if self._loading:
            return
        self.controller.set_save_cookie(bool(checked))

    def _qr_login(self) -> None:
        if not self.task_id:
            return
        dialog = QrLoginDialog(self.controller, self)
        task_id = self.task_id
        dialog.logged_in.connect(lambda cookie: self.controller.set_cookie(task_id, cookie, verify=True))
        dialog.exec()

    # ------------------------------------------------------------------ 单条发送
    def _on_single_text_changed(self, text: str) -> None:
        length = len(text)
        if length > MAX_DANMAKU_LENGTH:
            self.single_count.setText(f"{length}/{MAX_DANMAKU_LENGTH} · 超过上限")
            color = theme.DANGER
        elif length > STANDARD_DANMAKU_LENGTH:
            self.single_count.setText(f"{length}/{MAX_DANMAKU_LENGTH} · 超出普通账号 20 字上限")
            color = "#C77700"
        else:
            self.single_count.setText(f"{length}/{MAX_DANMAKU_LENGTH}")
            color = theme.TEXT_MUTED
        self.single_count.setStyleSheet(f"font-size: 12px; color: {color};")
        self.single_count.setToolTip("普通账号上限 20 字，UL20 及以上账号可到 30 字；超限会被 B 站拒绝。")

    def _choose_single_emoji(self) -> None:
        if not self.task_id:
            return
        dialog = EmoticonPickerDialog(self.controller, self.task_id, self)
        if dialog.exec() and dialog.selected is not None:
            self._set_single_emoji(dialog.selected)

    def _set_single_emoji(self, emo: Emoticon | None) -> None:
        self._single_emo = emo
        if emo is None:
            self.single_emo_thumb.clear()
            self.single_emo_thumb.setText("")
            self.single_emo_label.setText("未选择表情")
            self.single_emo_remove.hide()
            self.single_edit.setEnabled(True)
            self.single_edit.setPlaceholderText("输入要发送的弹幕内容…")
            return
        state = self.controller.emoticon_state(self.task_id) if self.task_id else None
        pix = load_emoticon_pixmap(state.images, emo.unique, 28) if state else None
        if pix is not None:
            self.single_emo_thumb.setPixmap(pix)
        else:
            self.single_emo_thumb.setPixmap(QPixmap())
            self.single_emo_thumb.setText("表情")
        tag = "可拼文字" if emo.combinable else "仅表情"
        self.single_emo_label.setText(f"已选表情：{emo.name}（{tag}）")
        self.single_emo_remove.show()
        if emo.combinable:
            self.single_edit.setEnabled(True)
            self.single_edit.setPlaceholderText("可继续输入要拼接的文字…")
        else:
            self.single_edit.clear()
            self.single_edit.setEnabled(False)
            self.single_edit.setPlaceholderText("该表情仅支持单独发送")

    def _send_single(self) -> None:
        if not self.task_id:
            return
        text = self.single_edit.text().strip()
        emo = self._single_emo
        if emo and not emo.combinable:
            text = ""
        if not text and not emo:
            self.single_status.setText("请输入弹幕内容，或先选择一个表情")
            self.single_status.setStyleSheet(f"color: {theme.DANGER}; font-size: 12px;")
            return
        display = f"表情 {emo.name}" if (emo and not text) else (text or "")
        if emo and text:
            display = f"[{emo.name}] {text}"
        self.single_status.setText("正在发送…")
        self.single_status.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 12px;")
        self.controller.send_single(self.task_id, text, emo, target="single", display=display)

    def _send_test(self) -> None:
        if self.single_edit.text().strip() or self._single_emo is not None:
            self._send_single()
            return
        if not self.task_id:
            return
        state = self.controller.library_state(self.task_id)
        for item in state.items:
            if item.text.strip():
                self.single_edit.setText(item.text)
                self._send_single()
                return
        self.single_status.setText("消息库里没有可用文字弹幕，请先输入内容或选择表情")
        self.single_status.setStyleSheet(f"color: {theme.WARNING}; font-size: 12px;")

    # ------------------------------------------------------------------ 运行状态
    def _update_running(self) -> None:
        running = self.controller.is_running(self.task_id) if self.task_id else False
        for widget in self._lock_widgets:
            try:
                widget.setEnabled(not running)
            except Exception:  # noqa: BLE001
                pass
        if hasattr(self, "messages_open"):
            self.messages_open.setEnabled(not running and self.source_stack.currentIndex() == 0)
        if running and self.task_id:
            task = self.controller.task(self.task_id)
            if task is not None and task.source == SOURCE_NOVEL:
                self.novel_reset_btn.setEnabled(False)

    def _update_status_card(self) -> None:
        if not self.task_id:
            return
        runtime = self.controller.runtime(self.task_id)
        if runtime:
            status_map = {"starting": "启动中", "running": "运行中", "stopped": "已停止"}
            state = status_map.get(runtime.status, runtime.status)
            if runtime.runner.running:
                tone = "pink" if runtime.status == "running" else "blue"
            elif runtime.status == "stopped" and runtime.error:
                tone = "red"
                state = "异常停止"
            elif runtime.status == "stopped" and runtime.completed:
                tone = "green"
                state = "已播完"
            else:
                tone = "gray"
            self.state_badge.set_state(state, tone)
            self.stat_values["total"].setText(str(runtime.total))
            self.stat_values["ok"].setText(str(runtime.ok))
            self.stat_values["failed"].setText(str(runtime.failed))
            self.progress_label.setText(runtime.progress or "等待第一条发送…")
            if runtime.next_at and runtime.runner.running:
                import time

                remaining = max(0.0, runtime.next_at - time.monotonic())
                self.countdown_label.setText(f"下次发送：{remaining:.0f} 秒后")
            else:
                self.countdown_label.setText("下次发送：—")
        else:
            task = self.controller.task(self.task_id)
            self.state_badge.set_state("已停止", "gray")
            self.stat_values["total"].setText("0")
            self.stat_values["ok"].setText("0")
            self.stat_values["failed"].setText("0")
            self.countdown_label.setText("下次发送：—")
            if task and task.source == SOURCE_NOVEL and task.novel_path:
                self.progress_label.setText(
                    f"《{self._novel_title or Path(task.novel_path).stem}》进度：第 {task.novel_index + 1} 段"
                )
            elif task and task.source == SOURCE_POOL:
                self.progress_label.setText("等待开始")
            elif task and task.source == SOURCE_REPEAT:
                self.progress_label.setText("等待开始 · 每轮统计直播间弹幕")
            else:
                self.progress_label.setText("等待开始")
        self._update_running()

    def refresh_countdown(self) -> None:
        if not self.task_id:
            return
        runtime = self.controller.runtime(self.task_id)
        if runtime and runtime.runner.running and runtime.next_at:
            import time

            remaining = max(0.0, runtime.next_at - time.monotonic())
            self.countdown_label.setText(f"下次发送：{remaining:.0f} 秒后")

    def _open_live(self) -> None:
        task = self.controller.task(self.task_id) if self.task_id else None
        room = task.room_id if task else ""
        if room:
            QDesktopServices.openUrl(QUrl(f"https://live.bilibili.com/{room}"))

    # ------------------------------------------------------------------ 事件
    def on_event(self, event: str, payload: dict[str, Any]) -> None:
        task_id = str(payload.get("task_id") or "")
        active = self.task_id
        if event == "task_selected":
            self.set_task(str(payload.get("task_id") or ""))
            return
        if event == "task_changed" and task_id == active and not self._suppress_sync:
            fields = payload.get("fields") or []
            task = self.controller.task(active)
            if task is None:
                return
            self._loading = True
            try:
                if any(f in fields for f in ("source", "messages_file", "novel_path")):
                    for value, btn in self.source_buttons.items():
                        btn.setChecked(value == task.source)
                    self.source_stack.setCurrentIndex({SOURCE_POOL: 0, SOURCE_NOVEL: 1, SOURCE_REPEAT: 2}.get(task.source, 0))
                    self.messages_edit.setText(task.messages_file)
                    self.novel_edit.setText(task.novel_path)
                    self._refresh_library_summary()
                    self._refresh_novel_summary(task)
                elif "novel_index" in fields:
                    self._refresh_novel_summary(task)
                elif "novel_chunk_size" in fields:
                    self.novel_chunk_spin.setValue(task.novel_chunk_size)
                    self._refresh_novel_summary(task)
                elif "messages_file" in fields:
                    self.messages_edit.setText(task.messages_file)
                    self._refresh_library_summary()
                if "room_id" in fields:
                    self._refresh_room_card(task)
                if "interval_seconds" in fields and not self.interval_spin.hasFocus():
                    self.interval_spin.setValue(int(round(task.interval_seconds)))
                if "fontsize" in fields:
                    self.font_spin.setValue(task.fontsize)
                if any(f in fields for f in ("room_title", "anchor_name", "room_live_status", "room_area", "room_online")):
                    self._refresh_room_card(task)
                if "cookie" in fields:
                    self._refresh_cookie_widgets()
            finally:
                self._loading = False
            if any(f in fields for f in ("source", "mode", "messages_file")):
                self._update_running()
            return
        if event == "cookie_changed" and task_id == active:
            self._refresh_cookie_widgets()
        elif event == "detect_state" and task_id == active:
            state = payload.get("state")
            if state == "checking":
                self.room_title_label.setText("正在查询直播间与权限…")
                self.room_meta_label.setText("正在连接 B 站接口…")
            elif state == "error":
                self.room_title_label.setText("检测失败")
                self.room_meta_label.setText(str(payload.get("message") or ""))
        elif event == "detected" and task_id == active:
            task = self.controller.task(active)
            if task:
                self._refresh_room_card(task)
            self._apply_permission_options(payload.get("dm"))
            self._refresh_novel_summary(task) if task else None
        elif event == "permissions" and task_id == active:
            self._apply_permission_options(payload.get("config"))
        elif event == "room_changed" and task_id == active:
            task = self.controller.task(active)
            if task:
                self._refresh_room_card(task)
        elif event == "runtime_changed" and task_id == active:
            self._update_status_card()
        elif event == "novel_progress" and task_id == active:
            task = self.controller.task(active)
            if task:
                self._refresh_novel_summary(task)
            self._update_status_card()
        elif event == "library_changed" and task_id == active:
            self._refresh_library_summary()
        elif event == "library_saved" and task_id == active:
            self._refresh_library_summary()
        elif event == "validation_error" and task_id == active:
            field_name = str(payload.get("field") or "")
            message = str(payload.get("message") or "")
            if field_name in ("room_id", "name"):
                return
            if field_name == "messages_file":
                self.pool_error.setText(message)
                self.pool_error.show()
                set_invalid(self.messages_edit, True)
            elif field_name in ("novel_path", "novel_chunk_size", "novel_index"):
                self.novel_error.setText(message)
                self.novel_error.show()
                set_invalid(self.novel_edit, True)
            else:
                self.settings_error.setText(message)
                self.settings_error.show()
        elif event == "single_pending" and task_id == active:
            pending = bool(payload.get("pending"))
            self.single_send_btn.setEnabled(not pending and not self.controller.single_pending(active))
            self.single_send_btn.setText("发送中…" if pending else "发送弹幕")
        elif event == "single_result" and task_id == active:
            ok = bool(payload.get("ok"))
            message = str(payload.get("message") or "")
            if ok:
                self.single_status.setText(f"发送成功：{payload.get('text', '')}")
                self.single_status.setStyleSheet(f"color: {theme.SUCCESS}; font-size: 12px;")
                if payload.get("target") == "single":
                    self.single_edit.clear()
                    self._set_single_emoji(None)
            else:
                self.single_status.setText(f"发送失败：{message}")
                self.single_status.setStyleSheet(f"color: {theme.DANGER}; font-size: 12px;")
            self.single_send_btn.setEnabled(True)
            self.single_send_btn.setText("发送弹幕")
        elif event == "message_clear_single_emoji":
            self._set_single_emoji(None)
        elif event == "source_clear_error":
            self.pool_error.hide()
            self.novel_error.hide()
            self.settings_error.hide()
