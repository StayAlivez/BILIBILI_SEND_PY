"""BiliGo 视觉主题：B 站粉 / 天蓝配色、圆角卡片与统一控件样式。"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QLinearGradient, QPainter, QPainterPath, QPixmap

# Bilibili 品牌色系
PINK = "#FB7299"
PINK_HOVER = "#FC8CAB"
PINK_PRESSED = "#E85C86"
PINK_SOFT = "#FFF1F5"
PINK_BORDER = "#FFD3E0"
BLUE = "#00AEEC"
BLUE_HOVER = "#22BCFF"
BLUE_PRESSED = "#0099D0"
BLUE_SOFT = "#EAF8FF"
BG = "#F4F5F7"
CARD = "#FFFFFF"
TEXT = "#18191C"
TEXT_SECONDARY = "#61666D"
TEXT_MUTED = "#9499A0"
BORDER = "#E3E5E7"
BORDER_LIGHT = "#EEF0F2"
SUCCESS = "#16A34A"
SUCCESS_SOFT = "#EAF8EF"
WARNING = "#F59E0B"
WARNING_SOFT = "#FFF7E6"
DANGER = "#F04438"
DANGER_SOFT = "#FEF0EF"
PURPLE = "#7C5CFF"

FONT_FAMILY = "Microsoft YaHei UI"

COLOR_PRESETS: list[tuple[str, int]] = [
    ("默认青绿", 5566168),
    ("白色", 16777215),
    ("红色", 16711680),
    ("橙色", 16744192),
    ("黄色", 16776960),
    ("绿色", 65280),
    ("青色", 65535),
    ("蓝色", 255),
    ("紫色", 10499184),
    ("粉色", 16740540),
]

POSITION_PRESETS: list[tuple[str, int]] = [
    ("滚动", 1),
    ("顶部", 5),
    ("底部", 4),
]


def color_display(value: int) -> str:
    return f"#{int(value):06x}"


def color_swatch_icon(value: int, size: int = 14) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(QColor("#D0D4D9"))
    painter.setBrush(QColor(int(value)))
    painter.drawRoundedRect(QRectF(1, 1, size - 2, size - 2), 4, 4)
    painter.end()
    return QIcon(pix)


def app_logo(size: int = 56) -> QPixmap:
    """绘制 BiliGo 品牌图标：粉蓝渐变圆角方块 + 白色弹幕气泡。"""
    scale = 2
    pix = QPixmap(size * scale, size * scale)
    pix.setDevicePixelRatio(scale)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    rect = QRectF(1, 1, size - 2, size - 2)
    grad = QLinearGradient(0, 0, size, size)
    grad.setColorAt(0.0, QColor(PINK))
    grad.setColorAt(1.0, QColor(BLUE))
    path = QPainterPath()
    path.addRoundedRect(rect, size * 0.28, size * 0.28)
    p.fillPath(path, grad)
    # 弹幕气泡
    bubble = QPainterPath()
    bw, bh = size * 0.56, size * 0.40
    bx, by = (size - bw) / 2, (size - bh) / 2 - size * 0.04
    bubble.addRoundedRect(QRectF(bx, by, bw, bh), bh * 0.35, bh * 0.35)
    tail = QPainterPath()
    tail.moveTo(bx + bw * 0.28, by + bh - 1)
    tail.lineTo(bx + bw * 0.24, by + bh + size * 0.12)
    tail.lineTo(bx + bw * 0.46, by + bh - 1)
    tail.closeSubpath()
    p.fillPath(bubble.united(tail), QColor("#FFFFFF"))
    # 三条弹幕短线
    pen = p.pen()
    pen.setColor(QColor(PINK))
    pen.setWidthF(max(1.6, size * 0.07))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    for i in range(3):
        w = bw * (0.46 - i * 0.08)
        y = by + bh * 0.30 + i * bh * 0.20
        p.drawLine(QPointF(bx + bw * 0.20, y), QPointF(bx + bw * 0.20 + w, y))
    p.end()
    return pix


def make_font(size: int = 10, weight: QFont.Weight = QFont.Weight.Normal, bold: bool = False) -> QFont:
    font = QFont(FONT_FAMILY, size)
    font.setBold(bold or weight.value >= QFont.Weight.DemiBold.value)
    if weight != QFont.Weight.Normal and not bold:
        font.setWeight(weight)
    return font


def repolish(widget) -> None:  # type: ignore[no-untyped-def]
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)
    widget.update()


QSS = f"""
* {{
    font-family: "{FONT_FAMILY}";
    outline: none;
}}
QMainWindow, QDialog {{
    background: {BG};
}}
QWidget#centralRoot {{
    background: {BG};
}}
QWidget {{
    color: {TEXT};
    font-size: 13px;
}}
QLabel#mutedLabel {{ color: {TEXT_MUTED}; font-size: 12px; }}
QLabel#secondaryLabel {{ color: {TEXT_SECONDARY}; }}
QLabel#sectionTitle {{ font-size: 15px; font-weight: 700; color: {TEXT}; }}
QLabel#pageTitle {{ font-size: 20px; font-weight: 700; color: {TEXT}; }}
QLabel#errorLabel {{ color: {DANGER}; font-size: 12px; }}
QLabel#hintLabel {{ color: {TEXT_MUTED}; font-size: 12px; }}
QLabel#brandTitle {{ font-size: 19px; font-weight: 800; color: {TEXT}; letter-spacing: 0.5px; }}
QLabel#brandSubtitle {{ font-size: 11px; color: {TEXT_MUTED}; }}

/* ---------- 卡片 ---------- */
QFrame#card {{
    background: {CARD};
    border: 1px solid {BORDER};
    border-radius: 14px;
}}
QFrame#subtleCard {{
    background: #FAFBFC;
    border: 1px solid {BORDER_LIGHT};
    border-radius: 10px;
}}
QFrame#headerBar {{
    background: {CARD};
    border: none;
    border-bottom: 1px solid {BORDER};
}}
QFrame#sidebar {{
    background: {CARD};
    border: none;
    border-right: 1px solid {BORDER};
}}
QFrame#statusbar {{
    background: {CARD};
    border: none;
    border-top: 1px solid {BORDER};
}}

/* ---------- 按钮 ---------- */
QPushButton {{
    border-radius: 9px;
    padding: 7px 14px;
    background: {CARD};
    border: 1px solid {BORDER};
    color: {TEXT};
    font-size: 13px;
    min-height: 18px;
}}
QPushButton:hover {{ background: #F7F8FA; border-color: #CBD0D6; }}
QPushButton:pressed {{ background: #EEF0F3; }}
QPushButton:disabled {{ color: {TEXT_MUTED}; background: #F5F6F7; border-color: {BORDER_LIGHT}; }}
QPushButton#primaryButton {{
    background: {PINK};
    border: 1px solid {PINK};
    color: #FFFFFF;
    font-weight: 700;
    padding: 8px 18px;
}}
QPushButton#primaryButton:hover {{ background: {PINK_HOVER}; border-color: {PINK_HOVER}; }}
QPushButton#primaryButton:pressed {{ background: {PINK_PRESSED}; border-color: {PINK_PRESSED}; }}
QPushButton#primaryButton:disabled {{ background: #F9C3D3; border-color: #F9C3D3; color: #FFFFFF; }}
QPushButton#blueButton {{
    background: {BLUE};
    border: 1px solid {BLUE};
    color: #FFFFFF;
    font-weight: 700;
}}
QPushButton#blueButton:hover {{ background: {BLUE_HOVER}; border-color: {BLUE_HOVER}; }}
QPushButton#blueButton:pressed {{ background: {BLUE_PRESSED}; }}
QPushButton#blueButton:disabled {{ background: #A9E4F8; border-color: #A9E4F8; color: #FFFFFF; }}
QPushButton#outlinePinkButton {{
    background: {PINK_SOFT};
    border: 1px solid {PINK_BORDER};
    color: {PINK_PRESSED};
    font-weight: 600;
}}
QPushButton#outlinePinkButton:hover {{ background: #FFE4EC; border-color: {PINK}; }}
QPushButton#outlineBlueButton {{
    background: {BLUE_SOFT};
    border: 1px solid #BDE9FA;
    color: {BLUE_PRESSED};
    font-weight: 600;
}}
QPushButton#outlineBlueButton:hover {{ background: #D9F3FD; border-color: {BLUE}; }}
QPushButton#dangerButton {{
    background: {DANGER_SOFT};
    border: 1px solid #FBD3CE;
    color: {DANGER};
    font-weight: 600;
}}
QPushButton#dangerButton:hover {{ background: #FDE3E0; border-color: {DANGER}; }}
QPushButton#successButton {{
    background: {SUCCESS};
    border: 1px solid {SUCCESS};
    color: #FFFFFF;
    font-weight: 700;
}}
QPushButton#successButton:hover {{ background: #1DB954; border-color: #1DB954; }}
QPushButton#ghostButton {{
    background: transparent;
    border: 1px solid transparent;
    color: {TEXT_SECONDARY};
    padding: 6px 10px;
}}
QPushButton#ghostButton:hover {{ background: #F2F3F5; color: {TEXT}; }}
QPushButton#linkButton {{
    background: transparent;
    border: none;
    color: {BLUE};
    padding: 2px 4px;
    font-weight: 600;
}}
QPushButton#linkButton:hover {{ color: {BLUE_PRESSED}; text-decoration: underline; }}
QPushButton#segmentButton {{
    background: {CARD};
    border: 1px solid {BORDER};
    border-radius: 9px;
    padding: 7px 16px;
    color: {TEXT_SECONDARY};
    font-weight: 600;
}}
QPushButton#segmentButton:hover {{ border-color: #CBD0D6; color: {TEXT}; }}
QPushButton#segmentButton:checked {{
    background: {PINK_SOFT};
    border: 1px solid {PINK};
    color: {PINK_PRESSED};
}}
QPushButton#segmentButton:disabled {{ color: {TEXT_MUTED}; background: #FAFAFB; }}
QPushButton#navButton {{
    background: transparent;
    border: none;
    border-bottom: 3px solid transparent;
    border-radius: 0;
    padding: 10px 16px 9px 16px;
    color: {TEXT_SECONDARY};
    font-size: 14px;
    font-weight: 600;
}}
QPushButton#navButton:hover {{ color: {TEXT}; background: #FAFAFB; }}
QPushButton#navButton:checked {{
    color: {PINK_PRESSED};
    border-bottom: 3px solid {PINK};
}}

/* ---------- 输入控件 ---------- */
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit, QTextEdit {{
    background: {CARD};
    border: 1px solid {BORDER};
    border-radius: 8px;
    padding: 6px 9px;
    selection-background-color: {PINK};
    selection-color: #FFFFFF;
    min-height: 18px;
}}
QLineEdit:hover, QSpinBox:hover, QComboBox:hover, QPlainTextEdit:hover, QTextEdit:hover {{
    border-color: #CBD0D6;
}}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus,
QPlainTextEdit:focus, QTextEdit:focus {{
    border: 1px solid {PINK};
}}
QLineEdit[invalid="true"], QSpinBox[invalid="true"], QComboBox[invalid="true"] {{
    border: 1px solid {DANGER};
    background: #FFF8F7;
}}
QLineEdit:disabled, QSpinBox:disabled, QComboBox:disabled, QPlainTextEdit:disabled {{
    background: #F6F7F8;
    color: {TEXT_MUTED};
}}
QLineEdit#titleEdit {{
    border: 1px solid transparent;
    background: transparent;
    font-size: 20px;
    font-weight: 700;
    padding: 2px 6px;
    color: {TEXT};
    border-radius: 8px;
}}
QLineEdit#titleEdit:hover {{ background: #F7F8FA; }}
QLineEdit#titleEdit:focus {{ border: 1px solid {PINK}; background: {CARD}; }}
QLineEdit#searchEdit {{
    background: #F4F5F7;
    border: 1px solid transparent;
    border-radius: 9px;
    padding: 8px 10px;
}}
QLineEdit#searchEdit:focus {{ background: {CARD}; border: 1px solid {PINK}; }}
QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox QAbstractItemView {{
    background: {CARD};
    border: 1px solid {BORDER};
    border-radius: 8px;
    padding: 4px;
    selection-background-color: {PINK_SOFT};
    selection-color: {TEXT};
    outline: none;
}}
QCheckBox {{ spacing: 7px; color: {TEXT_SECONDARY}; }}
QRadioButton {{ spacing: 6px; color: {TEXT}; }}
QRadioButton::indicator {{ width: 15px; height: 15px; }}
QRadioButton::indicator:unchecked {{ border: 1px solid #C9CED4; border-radius: 8px; background: {CARD}; }}
QRadioButton::indicator:checked {{ border: 4px solid {PINK}; border-radius: 8px; background: {CARD}; }}

/* ---------- 表格 ---------- */
QTableWidget, QTableView {{
    background: {CARD};
    border: 1px solid {BORDER};
    border-radius: 12px;
    gridline-color: transparent;
    alternate-background-color: #FAFBFC;
    selection-background-color: {PINK_SOFT};
    selection-color: {TEXT};
    outline: none;
}}
QTableWidget::item {{ padding: 6px 8px; border: none; }}
QHeaderView::section {{
    background: #F7F8FA;
    color: {TEXT_SECONDARY};
    border: none;
    border-bottom: 1px solid {BORDER};
    padding: 8px 8px;
    font-weight: 700;
    font-size: 12px;
}}
QTableCornerButton::section {{ background: #F7F8FA; border: none; }}

/* ---------- 滚动条 ---------- */
QScrollArea {{ border: none; background: transparent; }}
QScrollArea#taskScroll {{ background: transparent; border: none; }}
QScrollBar:vertical {{ background: transparent; width: 8px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: #D5D9DE; border-radius: 4px; min-height: 28px; }}
QScrollBar::handle:vertical:hover {{ background: #B9BFC6; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar:horizontal {{ background: transparent; height: 8px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: #D5D9DE; border-radius: 4px; min-width: 28px; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}

/* ---------- 进度条 ---------- */
QProgressBar {{
    background: #EEF0F3;
    border: none;
    border-radius: 5px;
    height: 10px;
    text-align: center;
    color: transparent;
}}
QProgressBar::chunk {{
    border-radius: 5px;
    background: {PINK};
}}
QProgressBar#blueProgress::chunk {{ background: {BLUE}; }}
QProgressBar#greenProgress::chunk {{ background: {SUCCESS}; }}

QToolTip {{
    background: #1F2329;
    color: #FFFFFF;
    border: none;
    border-radius: 6px;
    padding: 5px 8px;
    font-size: 12px;
}}
QMenu {{
    background: {CARD};
    border: 1px solid {BORDER};
    border-radius: 8px;
    padding: 4px;
}}
QMenu::item {{ padding: 6px 18px; border-radius: 5px; }}
QMenu::item:selected {{ background: {PINK_SOFT}; color: {PINK_PRESSED}; }}
"""
