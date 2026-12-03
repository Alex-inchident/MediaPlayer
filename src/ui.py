import os
import re
import shlex
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import (
    Property,
    QAbstractAnimation,
    QEasingCurve,
    QEvent,
    QObject,
    QParallelAnimationGroup,
    QPoint,
    QPropertyAnimation,
    QRect,
    QRunnable,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QCursor,
    QDragEnterEvent,
    QDragMoveEvent,
    QDropEvent,
    QFont,
    QFontDatabase,
    QFontMetrics,
    QGuiApplication,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFileSystemModel,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QProxyStyle,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QStackedLayout,
    QStyle,
    QStyleOptionSlider,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from artwork import find_artwork
from engine import (
    DEFAULT_SUB_STYLE,
    PICTURE_PROPS,
    REPEAT_MODES,
    SUB_SIZE_MAX,
    SUB_SIZE_MIN,
    SUB_STYLE_PRESETS,
    PlayerEngine,
)
from icons import COLOR_ACTIVE, COLOR_DEFAULT, COLOR_MUTED, icon as svg_icon, pixmap as svg_pixmap
from settings import RESUME_MIN_DURATION_S, RESUME_NEAR_END_S, RESUME_REWIND_S, SettingsStore
from video_widget import VideoWidget

RESIZE_MARGIN = 6
DRAG_THRESHOLD_PX = 4
MIN_WIDTH = 640
MIN_HEIGHT = 360
AUTOHIDE_DELAY_MS = 2500
SLIDE_OFFSET_PX = 14
SHOW_ANIM_MS = 180
HIDE_ANIM_MS = 250
FULLSCREEN_REVEAL_MS = 250
ART_MAX_SIZE = 420
ART_RADIUS = 12
QUEUE_PANEL_WIDTH = 320
TRACKS_PANEL_WIDTH = 320
PICTURE_PANEL_WIDTH = 320
STYLE_PANEL_WIDTH = 340
SHORTCUTS_PANEL_WIDTH = 340
SPEED_PRESETS = (0.5, 0.75, 1.0, 1.25, 1.5, 2.0)
SUB_STYLE_COLORS: tuple[tuple[str, str], ...] = (
    ("White", "#ffffff"),
    ("Yellow", "#ffe14d"),
    ("Cyan", "#4de8ff"),
    ("Green", "#5ce65c"),
    ("Orange", "#ff944d"),
    ("Pink", "#ff70b8"),
    ("Light Gray", "#b8b8b8"),
    ("Black", "#000000"),
)
IDLE_BAR_TITLE = "No media loaded"
IDLE_WINDOW_TITLE = "Media Player"

MEDIA_EXTENSIONS = frozenset({
    ".mp4", ".mkv", ".webm", ".avi", ".mov", ".wmv", ".flv", ".m4v",
    ".mpg", ".mpeg", ".ts", ".mts", ".m2ts", ".3gp", ".ogv", ".vob",
    ".mp3", ".flac", ".wav", ".ogg", ".opus", ".m4a", ".aac", ".wma",
    ".alac", ".aiff", ".aif", ".ape", ".wv", ".mka",
})

SUBTITLE_EXTENSIONS = frozenset({".srt", ".ass", ".ssa", ".vtt"})


def _natural_sort_key(name: str) -> list[int | str]:
    return [int(part) if part.isdigit() else part.casefold() for part in re.split(r"(\d+)", name)]


def _is_media_file(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in MEDIA_EXTENSIONS


def _is_subtitle_file(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in SUBTITLE_EXTENSIONS


def _format_speed(speed: float) -> str:
    return f"{round(speed, 2):g}x"


def _format_delay(seconds: float) -> str:
    rounded = round(seconds, 1)
    if abs(rounded) < 0.05:
        return "0.0s"
    return f"{rounded:+.1f}s"


def collect_media_paths(raw_paths: list[str], recursive: bool = False) -> list[str]:
    collected: list[str] = []
    seen_files: set[str] = set()
    visited_dirs: set[str] = set()

    def add_file(path: Path) -> None:
        if not _is_media_file(path):
            return
        norm = os.path.normpath(os.path.abspath(str(path)))
        if norm in seen_files:
            return
        seen_files.add(norm)
        collected.append(str(path))

    def walk_dir(folder: Path) -> None:
        try:
            real_dir = os.path.realpath(str(folder))
        except OSError:
            return
        # Guard against repeated folders or symlink loops while keeping deterministic order.
        if real_dir in visited_dirs:
            return
        visited_dirs.add(real_dir)
        try:
            entries = list(folder.iterdir())
        except OSError:
            return
        files = sorted(
            (entry for entry in entries if _is_media_file(entry)),
            key=lambda entry: _natural_sort_key(entry.name),
        )
        for child in files:
            add_file(child)
        if not recursive:
            return
        subdirs = sorted(
            (entry for entry in entries if entry.is_dir()),
            key=lambda entry: _natural_sort_key(entry.name),
        )
        for subdir in subdirs:
            walk_dir(subdir)

    for raw in raw_paths:
        p = Path(raw)
        if p.is_dir():
            walk_dir(p)
        else:
            add_file(p)
    return collected


TOOLTIP_QSS = """
QToolTip {
    background-color: #000000;
    color: #ffffff;
    border: 1px solid #222222;
    border-radius: 6px;
    padding: 4px 8px;
    font-size: 12px;
}
"""


APP_QSS = TOOLTIP_QSS + """
QMainWindow, QWidget#centralWidget, QWidget#stageWidget, QWidget#audioView {
    background-color: #000000;
    color: #ffffff;
    font-size: 13px;
}

QWidget#titleBar {
    background: qlineargradient(
        x1: 0, y1: 0, x2: 0, y2: 1,
        stop: 0 rgba(0, 0, 0, 0.65),
        stop: 1 rgba(0, 0, 0, 0)
    );
}

QWidget#controlsBar {
    background: qlineargradient(
        x1: 0, y1: 0, x2: 0, y2: 1,
        stop: 0 rgba(0, 0, 0, 0),
        stop: 1 rgba(0, 0, 0, 0.65)
    );
}

QWidget#topDivider {
    background-color: rgba(255, 255, 255, 0.14);
}

QWidget#queuePanel {
    background-color: rgba(0, 0, 0, 0.85);
    border-left: 1px solid rgba(255, 255, 255, 0.08);
}

QLabel {
    background: transparent;
    color: #ffffff;
}

QLabel#titleLabel {
    color: #8a8a8a;
    font-size: 12px;
}

QLabel#timeLabel {
    color: #ffffff;
    font-size: 12px;
}

QLabel#queueHeaderLabel {
    color: #ffffff;
    font-size: 13px;
    font-weight: 600;
}

QLabel#audioTitleLabel {
    color: #ffffff;
    font-size: 18px;
    font-weight: 600;
}

QLabel#audioMetaLabel {
    color: #8a8a8a;
    font-size: 14px;
}

QPushButton {
    background-color: transparent;
    color: #ffffff;
    border: none;
    border-radius: 8px;
    padding: 6px 12px;
}

QPushButton:hover {
    background-color: #151515;
}

QPushButton:pressed {
    background-color: #202020;
}

QPushButton:disabled {
    color: rgba(255, 255, 255, 0.4);
}

QPushButton:disabled:hover {
    background-color: transparent;
}

QPushButton#iconBtn, QPushButton#topIconBtn {
    background-color: transparent;
    border: none;
    border-radius: 8px;
    padding: 0px;
}

QPushButton#iconBtn:hover, QPushButton#topIconBtn:hover {
    background-color: #151515;
}

QPushButton#iconBtn:pressed, QPushButton#topIconBtn:pressed {
    background-color: #202020;
}

QPushButton#iconBtn:disabled, QPushButton#topIconBtn:disabled {
    background-color: transparent;
}

QLabel#toastLabel {
    background-color: rgba(0, 0, 0, 0.78);
    color: #ffffff;
    border: 1px solid rgba(255, 255, 255, 0.10);
    border-radius: 6px;
    padding: 6px 14px;
    font-size: 12px;
}

QPushButton#titleBtn, QPushButton#closeBtn {
    border-radius: 0px;
    padding: 0px;
}

QPushButton#titleBtn:hover {
    background-color: #151515;
}

QPushButton#titleBtn:pressed {
    background-color: #202020;
}

QPushButton#closeBtn:hover {
    background-color: #c42b1c;
}

QPushButton#closeBtn:pressed {
    background-color: #a82417;
}

QPushButton#queueRemoveBtn {
    padding: 0px;
    border-radius: 6px;
}


QPushButton#queueRemoveBtn:hover {
    color: #ffffff;
    background-color: #1a1a1a;
}

QPushButton#queueClearBtn {
    color: #8a8a8a;
    padding: 6px 12px;
    border-radius: 4px;
}

QPushButton#queueClearBtn:hover {
    color: #ffffff;
    background-color: #151515;
}

QListWidget#queueList {
    background: transparent;
    border: none;
    outline: none;
}

QListWidget#queueList::item {
    background: transparent;
    border: none;
    padding: 0px;
}

QListWidget#queueList::item:hover {
    background: rgba(255, 255, 255, 0.06);
}

QScrollBar:vertical {
    background: transparent;
    width: 6px;
    margin: 2px 0px;
}

QScrollBar::handle:vertical {
    background: rgba(255, 255, 255, 0.22);
    border-radius: 3px;
    min-height: 24px;
}

QScrollBar::handle:vertical:hover {
    background: rgba(255, 255, 255, 0.38);
}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: none;
    height: 0px;
}

QSlider {
    background: transparent;
}

QSlider::groove:horizontal {
    background: rgba(255, 255, 255, 0.28);
    height: 3px;
    border-radius: 1px;
}

QSlider::sub-page:horizontal {
    background: #ffffff;
    height: 3px;
    border-radius: 1px;
}

QSlider::add-page:horizontal {
    background: rgba(255, 255, 255, 0.28);
    height: 3px;
    border-radius: 1px;
}

QSlider::handle:horizontal {
    background: #ffffff;
    width: 10px;
    height: 10px;
    margin: -4px 0;
    border-radius: 5px;
}

QSlider::handle:horizontal:hover {
    width: 14px;
    height: 14px;
    margin: -6px 0;
    border-radius: 7px;
}

QSlider::sub-page:horizontal:disabled {
    background: rgba(255, 255, 255, 0.4);
}

QSlider::groove:horizontal:disabled,
QSlider::add-page:horizontal:disabled {
    background: rgba(255, 255, 255, 0.11);
}

QSlider::handle:horizontal:disabled {
    background: rgba(255, 255, 255, 0.4);
}

QWidget#tracksPanel, QWidget#stylePanel, QWidget#picturePanel, QWidget#shortcutsPanel {
    background-color: rgba(0, 0, 0, 0.85);
    border: 1px solid rgba(255, 255, 255, 0.08);
    border-radius: 8px;
}

QScrollArea#tracksScroll, QWidget#tracksContainer,
QScrollArea#styleScroll, QWidget#styleContainer,
QScrollArea#shortcutsScroll, QWidget#shortcutsContainer {
    background: transparent;
    border: none;
}

QLabel#shortcutKeyCap {
    background-color: #161616;
    color: #ffffff;
    border: 1px solid rgba(255, 255, 255, 0.16);
    border-radius: 5px;
    padding: 2px 7px;
    font-size: 11px;
    font-weight: 600;
}

QLabel#shortcutDescLabel {
    color: #8a8a8a;
    font-size: 12px;
}

QLabel#trackSectionLabel {
    color: #8a8a8a;
    font-size: 11px;
    font-weight: 600;
}

QLabel#trackSectionLabel:disabled {
    color: rgba(138, 138, 138, 0.4);
}

QPushButton#trackItemBtn {
    text-align: left;
    padding: 5px 8px;
    color: #8a8a8a;
    font-size: 12px;
}

QPushButton#trackItemBtn[active="true"] {
    color: #ffffff;
    font-weight: 600;
}

QPushButton#trackActionBtn {
    text-align: left;
    padding: 5px 8px;
    color: #ffffff;
    font-size: 12px;
}

QPushButton#speedBtn {
    padding: 4px 6px;
    color: #8a8a8a;
    font-size: 12px;
}

QPushButton#speedBtn[active="true"] {
    color: #ffffff;
    font-weight: 600;
    background-color: #1a1a1a;
}

QPushButton#delayStepBtn {
    padding: 0px;
    border-radius: 6px;
}

QPushButton#delayResetBtn {
    padding: 2px 6px;
    color: #8a8a8a;
    font-size: 12px;
}

QPushButton#delayResetBtn[active="true"] {
    color: #ffffff;
}

QPushButton#delayResetBtn:disabled {
    color: rgba(138, 138, 138, 0.4);
}

QPushButton#subResetBtn {
    padding: 2px 8px;
    color: #8a8a8a;
    font-size: 11px;
    border-radius: 5px;
}

QPushButton#subResetBtn:hover {
    color: #ffffff;
    background-color: #151515;
}

QPushButton#subResetBtn[confirming="true"] {
    color: #ffffff;
    background-color: #262626;
}

QPushButton#subPresetChip, QPushButton#subToggleChip {
    padding: 4px 8px;
    color: #8a8a8a;
    font-size: 11px;
    border-radius: 6px;
    border: 1px solid transparent;
}

QPushButton#subPresetChip:hover, QPushButton#subToggleChip:hover {
    color: #ffffff;
    background-color: #151515;
}

QPushButton#subPresetChip[active="true"],
QPushButton#subToggleChip:checked {
    color: #ffffff;
    font-weight: 600;
    background-color: #1a1a1a;
    border: 1px solid rgba(255, 255, 255, 0.32);
}

QPushButton#subPresetChip:disabled,
QPushButton#subToggleChip:disabled {
    color: rgba(138, 138, 138, 0.4);
    border-color: transparent;
}

QPushButton#subPresetDeleteBtn {
    padding: 0px;
    color: #6e6e6e;
    font-size: 11px;
    border-radius: 5px;
}

QPushButton#subPresetDeleteBtn:hover {
    color: #ffffff;
    background-color: #222222;
}

QPushButton#subPresetDeleteBtn:disabled {
    color: rgba(110, 110, 110, 0.4);
}

QComboBox#subFontCombo {
    background-color: #0a0a0a;
    color: #ffffff;
    border: 1px solid #222222;
    border-radius: 6px;
    padding: 4px 8px;
    font-size: 12px;
}

QComboBox#subFontCombo:hover {
    border-color: #333333;
}

QComboBox#subFontCombo:disabled {
    color: rgba(255, 255, 255, 0.4);
    border-color: rgba(34, 34, 34, 0.4);
}

QComboBox#subFontCombo::drop-down {
    border: none;
    width: 18px;
}

QComboBox#subFontCombo QAbstractItemView {
    background-color: #0a0a0a;
    color: #ffffff;
    border: 1px solid #222222;
    selection-background-color: #202020;
    selection-color: #ffffff;
    outline: none;
}

QLineEdit#subHexInput, QLineEdit#subPresetInput {
    background-color: #0a0a0a;
    color: #ffffff;
    border: 1px solid #222222;
    border-radius: 5px;
    padding: 2px 6px;
    font-size: 11px;
}

QLineEdit#subHexInput:focus, QLineEdit#subPresetInput:focus {
    border-color: #555555;
}

QLineEdit#subHexInput:disabled, QLineEdit#subPresetInput:disabled {
    color: rgba(255, 255, 255, 0.4);
    border-color: rgba(34, 34, 34, 0.4);
}

QLabel#subFieldLabel {
    color: #8a8a8a;
    font-size: 11px;
}

QLabel#subFieldLabel:disabled {
    color: rgba(138, 138, 138, 0.4);
}

QLabel#subValueLabel {
    color: #ffffff;
    font-size: 12px;
}

QLabel#subValueLabel:disabled {
    color: rgba(255, 255, 255, 0.4);
}

QLabel#subNoteLabel {
    color: #6e6e6e;
    font-size: 11px;
}

QLabel#subNoteLabel:disabled {
    color: rgba(110, 110, 110, 0.4);
}

QFileDialog {
    background-color: #000000;
    color: #8a8a8a;
}

QFileDialog QWidget {
    background-color: #000000;
    color: #8a8a8a;
}

QFileDialog QLabel {
    color: #8a8a8a;
}

QFileDialog QListView, QFileDialog QTreeView {
    background-color: #0a0a0a;
    color: #d4d4d4;
    alternate-background-color: #0e0e0e;
    border: 1px solid #222222;
    border-radius: 4px;
    selection-background-color: #202020;
    selection-color: #ffffff;
    outline: none;
}

QFileDialog QListView::item:hover, QFileDialog QTreeView::item:hover {
    background-color: #151515;
    color: #ffffff;
}

QFileDialog QHeaderView::section {
    background-color: #0a0a0a;
    color: #8a8a8a;
    border: none;
    border-bottom: 1px solid #222222;
    padding: 4px 6px;
}

QFileDialog QLineEdit, QFileDialog QComboBox {
    background-color: #0a0a0a;
    color: #ffffff;
    border: 1px solid #262626;
    border-radius: 4px;
    padding: 4px 8px;
}

QFileDialog QComboBox QAbstractItemView {
    background-color: #0a0a0a;
    color: #ffffff;
    border: 1px solid #262626;
    selection-background-color: #202020;
    selection-color: #ffffff;
}

QFileDialog QToolButton, QFileDialog QPushButton {
    background-color: #0d0d0d;
    color: #8a8a8a;
    border: 1px solid #222222;
    border-radius: 4px;
    padding: 5px 10px;
}

QFileDialog QToolButton:hover, QFileDialog QPushButton:hover {
    background-color: #151515;
    color: #ffffff;
}

QFileDialog QToolButton:disabled, QFileDialog QPushButton:disabled {
    color: #4a4a4a;
}

QFileDialog QSplitter::handle {
    background-color: #1a1a1a;
}

QFileDialog QCheckBox {
    color: #d4d4d4;
    spacing: 8px;
    padding: 4px 2px;
}

QMenu#openMenu {
    background-color: #000000;
    color: #e8e8e8;
    border: 1px solid #222222;
    border-radius: 6px;
    padding: 4px;
    font-size: 12px;
}

QMenu#openMenu::item {
    padding: 6px 12px;
    border-radius: 4px;
    color: #e8e8e8;
    background-color: transparent;
}

QMenu#openMenu::item:selected {
    background-color: #151515;
    color: #ffffff;
}
"""

DARK_COLOR_DIALOG_QSS = """
QColorDialog, QColorDialog QWidget {
    background-color: #000000;
    color: #ffffff;
    font-size: 12px;
}
QColorDialog QLineEdit, QColorDialog QSpinBox {
    background-color: #0a0a0a;
    color: #ffffff;
    border: 1px solid #262626;
    border-radius: 4px;
    padding: 3px 6px;
}
QColorDialog QPushButton {
    background-color: #0d0d0d;
    color: #e8e8e8;
    border: 1px solid #262626;
    border-radius: 6px;
    padding: 5px 12px;
}
QColorDialog QPushButton:hover {
    background-color: #1a1a1a;
    color: #ffffff;
}
"""


class _AbsoluteSliderStyle(QProxyStyle):
    def styleHint(self, hint, option=None, widget=None, returnData=None):
        # Jump directly to clicked position so seeking works on click as well as drag.
        if hint == QStyle.StyleHint.SH_Slider_AbsoluteSetButtons:
            return Qt.MouseButton.LeftButton.value
        if hint == QStyle.StyleHint.SH_ToolTip_WakeUpDelay:
            return 500
        return super().styleHint(hint, option, widget, returnData)


class _SeekSlider(QSlider):
    def __init__(self, orientation: Qt.Orientation, parent=None) -> None:
        super().__init__(orientation, parent)
        self._loop_fracs: tuple[float | None, float | None] = (None, None)
        self._cached_size = QSize()
        self._cached_groove = QRect()
        self._cached_x1: int | None = None
        self._cached_x2: int | None = None

    def set_ab_loop(
        self,
        a: float | None,
        b: float | None,
        duration: float,
    ) -> None:
        if duration > 0.0 and a is not None:
            a_frac = max(0.0, min(1.0, float(a) / float(duration)))
            b_frac = (
                max(0.0, min(1.0, float(b) / float(duration)))
                if b is not None
                else None
            )
            new_fracs: tuple[float | None, float | None] = (a_frac, b_frac)
        else:
            new_fracs = (None, None)

        if new_fracs == self._loop_fracs:
            return
        self._loop_fracs = new_fracs
        self._cached_size = QSize()
        self.update()

    def _recompute_loop_geometry(self) -> None:
        self._cached_size = self.size()
        a_frac, b_frac = self._loop_fracs
        if a_frac is None:
            self._cached_x1 = None
            self._cached_x2 = None
            return

        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        groove = self.style().subControlRect(
            QStyle.ComplexControl.CC_Slider,
            opt,
            QStyle.SubControl.SC_SliderGroove,
            self,
        )
        self._cached_groove = groove
        span = max(1, groove.width() - 1)
        self._cached_x1 = groove.x() + int(round(a_frac * span))
        self._cached_x2 = (
            groove.x() + int(round(b_frac * span)) if b_frac is not None else None
        )

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._loop_fracs[0] is not None and self.size() != self._cached_size:
            self._recompute_loop_geometry()
            self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self._loop_fracs[0] is None:
            return
        if self.size() != self._cached_size:
            self._recompute_loop_geometry()
        x1 = self._cached_x1
        x2 = self._cached_x2
        if x1 is None:
            return

        painter = QPainter(self)
        cy = self._cached_groove.center().y()
        if x2 is not None and x2 >= x1:
            # Faint highlighted band across [A, B] so the loop span reads clearly on any background.
            band_w = max(2, x2 - x1)
            painter.fillRect(x1, cy - 2, band_w, 5, QColor(255, 255, 255, 68))
        mark_color = QColor("#ffffff")
        painter.fillRect(x1 - 1, cy - 5, 2, 11, mark_color)
        if x2 is not None:
            painter.fillRect(x2 - 1, cy - 5, 2, 11, mark_color)
        painter.end()

    def wheelEvent(self, event) -> None:
        # Ignore wheel scrolling so accidental trackpad/wheel movement does not scrub playback.
        event.ignore()


class _PictureSlider(QSlider):
    double_clicked = Signal()

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class _EngineSignals(QObject):
    # Marshal mpv background-thread callbacks safely onto the Qt main thread.
    position_changed = Signal(float)
    duration_changed = Signal(float)
    playing_changed = Signal(bool)
    title_changed = Signal(str)
    volume_changed = Signal(float)
    mute_changed = Signal(bool)
    media_kind_changed = Signal(str)
    metadata_changed = Signal(dict)
    tracks_changed = Signal(dict)
    sub_delay_changed = Signal(float)
    sub_auto_changed = Signal(str)
    sub_style_changed = Signal(dict)
    sub_presets_changed = Signal(list)
    picture_changed = Signal(dict)
    shuffle_changed = Signal(bool)
    speed_changed = Signal(float)
    ended = Signal(str)
    track_skipped = Signal(str)
    queue_changed = Signal(list)
    queue_meta_changed = Signal(str, dict)
    index_changed = Signal(int, str)
    screenshot_saved = Signal(str)
    screenshot_failed = Signal()
    ab_loop_changed = Signal(object, object)
    resume_prepared = Signal(str, float)


class _ArtworkSignals(QObject):
    loaded = Signal(str, object)


class _ArtworkTask(QRunnable):
    def __init__(self, path: str, signals: _ArtworkSignals) -> None:
        super().__init__()
        self._path = path
        self._signals = signals

    def run(self) -> None:
        data = find_artwork(self._path)
        try:
            self._signals.loaded.emit(self._path, data)
        except RuntimeError:
            # Window may close before background disk I/O finishes.
            pass


class _ElidedLabel(QLabel):
    def __init__(self, parent=None, alignment=Qt.AlignmentFlag.AlignCenter) -> None:
        super().__init__(parent)
        self._full_text = ""
        self.setMinimumWidth(0)
        # Ignored horizontal policy prevents long tags from widening the window.
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setAlignment(alignment)

    def set_full_text(self, text: str) -> None:
        if text == self._full_text:
            return
        self._full_text = text
        self._update_elided()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_elided()

    def _update_elided(self) -> None:
        width = max(10, self.width())
        elided = self.fontMetrics().elidedText(
            self._full_text, Qt.TextElideMode.ElideRight, width
        )
        super().setText(elided)


def _queue_row_texts(path: str, meta: dict | None) -> tuple[str, str]:
    p = Path(path)
    raw_title = str(meta.get("title", "")).strip() if meta else ""
    artist = str(meta.get("artist", "")).strip() if meta else ""
    title = raw_title or p.stem or p.name or path
    # Leave the second line blank when no artist tag exists instead of repeating the filename.
    return title, artist


class _QueueRowWidget(QWidget):
    remove_clicked = Signal(int)

    def __init__(self, index: int, title: str, subtitle: str, is_current: bool, parent=None) -> None:
        super().__init__(parent)
        self._index = index
        self._is_current: bool | None = None
        self.setMouseTracking(True)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(8)

        self._marker = QWidget(self)
        self._marker.setFixedSize(2, 28)
        self._marker.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.addWidget(self._marker)

        self._num_label = QLabel(f"{index + 1}.", self)
        self._num_label.setFixedWidth(24)
        self._num_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._num_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.addWidget(self._num_label)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(1)

        self._title_label = _ElidedLabel(self, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self._title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._title_label.set_full_text(title)
        text_col.addWidget(self._title_label)

        self._sub_label = _ElidedLabel(self, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self._sub_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._sub_label.setStyleSheet("color: #666666; font-size: 11px;")
        self._sub_label.set_full_text(subtitle)
        text_col.addWidget(self._sub_label)

        layout.addLayout(text_col, stretch=1)

        self._remove_btn = QPushButton(self)
        self._remove_btn.setObjectName("queueRemoveBtn")
        self._remove_btn.setFixedSize(24, 24)
        self._remove_btn.setIconSize(QSize(14, 14))
        self._remove_btn.setIcon(svg_icon("close", COLOR_MUTED, 14, self.devicePixelRatioF()))
        self._remove_btn.setToolTip("Remove from queue")
        self._remove_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        sp = self._remove_btn.sizePolicy()
        # Keep text width steady when the hover remove button appears and disappears.
        sp.setRetainSizeWhenHidden(True)
        self._remove_btn.setSizePolicy(sp)
        self._remove_btn.hide()
        self._remove_btn.clicked.connect(lambda: self.remove_clicked.emit(self._index))
        layout.addWidget(self._remove_btn)

        self.set_current(is_current)

    def set_current(self, is_current: bool) -> None:
        if self._is_current == is_current:
            return
        self._is_current = is_current
        self._marker.setStyleSheet("background-color: #ffffff;" if is_current else "background: transparent;")
        color = "#ffffff" if is_current else "#8a8a8a"
        weight = "600" if is_current else "400"
        self._num_label.setStyleSheet(f"color: {color}; font-size: 12px;")
        self._title_label.setStyleSheet(f"color: {color}; font-size: 13px; font-weight: {weight};")

    def set_metadata(self, title: str, subtitle: str) -> None:
        self._title_label.set_full_text(title)
        self._sub_label.set_full_text(subtitle)

    def update_row(self, index: int, title: str, subtitle: str, is_current: bool) -> None:
        if self._index != index:
            self._index = index
            self._num_label.setText(f"{index + 1}.")
        self.set_metadata(title, subtitle)
        self.set_current(is_current)

    def enterEvent(self, event) -> None:
        self._remove_btn.show()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._remove_btn.hide()
        super().leaveEvent(event)


class _QueueListWidget(QListWidget):
    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            # Let external file drops reach PlayerWindow instead of InternalMove swallowing them.
            event.ignore()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.ignore()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.ignore()
            return
        super().dropEvent(event)


class QueuePanel(QWidget):
    play_requested = Signal(int)
    remove_requested = Signal(int)
    move_requested = Signal(int, int)
    clear_requested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("queuePanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 10, 0, 10)
        layout.setSpacing(6)

        header = QLabel("Queue", self)
        header.setObjectName("queueHeaderLabel")
        header.setContentsMargins(14, 2, 14, 4)
        layout.addWidget(header)

        self._list = _QueueListWidget(self)
        self._list.setObjectName("queueList")
        self._list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self._list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self._list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._list.itemClicked.connect(self._on_item_clicked)
        self._list.model().rowsMoved.connect(self._on_rows_moved)
        layout.addWidget(self._list, stretch=1)

        footer = QHBoxLayout()
        footer.setContentsMargins(10, 2, 10, 0)
        footer.addStretch(1)

        self._clear_btn = QPushButton("Clear", self)
        self._clear_btn.setObjectName("queueClearBtn")
        self._clear_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._clear_btn.clicked.connect(self.clear_requested.emit)
        footer.addWidget(self._clear_btn)
        layout.addLayout(footer)

    def _make_row_widget(
        self,
        index: int,
        title: str,
        subtitle: str,
        is_current: bool,
    ) -> _QueueRowWidget:
        row = _QueueRowWidget(index, title, subtitle, is_current, self._list)
        row.remove_clicked.connect(self.remove_requested.emit)
        return row

    def rebuild(
        self,
        paths: list[str],
        current_index: int,
        get_meta: Callable[[str], dict[str, object] | None] | None = None,
    ) -> None:
        vbar = self._list.verticalScrollBar()
        saved_scroll = vbar.value()
        existing_count = self._list.count()
        target_count = len(paths)
        shared_count = min(existing_count, target_count)

        self._list.setUpdatesEnabled(False)
        try:
            for idx in range(shared_count):
                raw_path = paths[idx]
                meta = get_meta(raw_path) if get_meta is not None else None
                title, subtitle = _queue_row_texts(raw_path, meta)
                item = self._list.item(idx)
                item.setData(Qt.ItemDataRole.UserRole, raw_path)
                widget = self._list.itemWidget(item)
                if isinstance(widget, _QueueRowWidget):
                    widget.update_row(idx, title, subtitle, idx == current_index)
                else:
                    row = self._make_row_widget(idx, title, subtitle, idx == current_index)
                    self._list.setItemWidget(item, row)

            for idx in range(shared_count, target_count):
                raw_path = paths[idx]
                meta = get_meta(raw_path) if get_meta is not None else None
                title, subtitle = _queue_row_texts(raw_path, meta)
                item = QListWidgetItem(self._list)
                item.setData(Qt.ItemDataRole.UserRole, raw_path)
                item.setSizeHint(QSize(0, 48))
                item.setFlags(
                    Qt.ItemFlag.ItemIsEnabled
                    | Qt.ItemFlag.ItemIsSelectable
                    | Qt.ItemFlag.ItemIsDragEnabled
                )
                row = self._make_row_widget(idx, title, subtitle, idx == current_index)
                self._list.addItem(item)
                self._list.setItemWidget(item, row)

            for idx in range(existing_count - 1, target_count - 1, -1):
                self._list.takeItem(idx)
        finally:
            self._list.setUpdatesEnabled(True)

        self._clear_btn.setEnabled(bool(paths))
        vbar.setValue(max(vbar.minimum(), min(vbar.maximum(), saved_scroll)))

    def set_current_index(self, current_index: int) -> None:
        for idx in range(self._list.count()):
            widget = self._list.itemWidget(self._list.item(idx))
            if isinstance(widget, _QueueRowWidget):
                widget.set_current(idx == current_index)

    def update_path_metadata(self, path: str, title: str, subtitle: str) -> None:
        for idx in range(self._list.count()):
            item = self._list.item(idx)
            if item is not None and item.data(Qt.ItemDataRole.UserRole) == path:
                widget = self._list.itemWidget(item)
                if isinstance(widget, _QueueRowWidget):
                    widget.set_metadata(title, subtitle)

    def _on_item_clicked(self, item: QListWidgetItem) -> None:
        row = self._list.row(item)
        if row >= 0:
            self.play_requested.emit(row)

    def _on_rows_moved(self, _parent, start: int, _end: int, _dest, row: int) -> None:
        to_i = row - 1 if row > start else row
        saved_scroll = self._list.verticalScrollBar().value()

        def finish_move(s: int = start, d: int = to_i, scroll_val: int = saved_scroll) -> None:
            vbar = self._list.verticalScrollBar()
            vbar.setValue(max(vbar.minimum(), min(vbar.maximum(), scroll_val)))
            self.move_requested.emit(s, d)

        # Let QListWidget finish its internal drop cleanup before engine updates the list.
        QTimer.singleShot(0, finish_move)


class _FlowLayout(QLayout):
    def __init__(self, parent=None, margin: int = 0, h_spacing: int = 4, v_spacing: int = 4) -> None:
        super().__init__(parent)
        self._items: list = []
        self._h_spacing = h_spacing
        self._v_spacing = v_spacing
        self.setContentsMargins(margin, margin, margin, margin)

    def __del__(self) -> None:
        while self._items:
            self.takeAt(0)

    def addItem(self, item) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int):
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        size += QSize(margins.left() + margins.right(), margins.top() + margins.bottom())
        return size

    def _do_layout(self, rect: QRect, *, test_only: bool) -> int:
        margins = self.contentsMargins()
        effective = rect.adjusted(margins.left(), margins.top(), -margins.right(), -margins.bottom())
        x = effective.x()
        y = effective.y()
        line_height = 0
        for item in self._items:
            hint = item.sizeHint()
            next_x = x + hint.width() + self._h_spacing
            if next_x - self._h_spacing > effective.right() + 1 and line_height > 0:
                x = effective.x()
                y += line_height + self._v_spacing
                next_x = x + hint.width() + self._h_spacing
                line_height = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x
            line_height = max(line_height, hint.height())
        return y + line_height - rect.y() + margins.bottom()


class _SubPreviewLabel(QLabel):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._style: dict[str, object] = dict(DEFAULT_SUB_STYLE)
        self.setFixedHeight(52)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_sub_style(self, style: dict[str, object]) -> None:
        self._style = dict(style)
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        rect = self.rect().adjusted(0, 0, -1, -1)
        painter.setBrush(QColor("#000000"))
        painter.setPen(QPen(QColor("#1e1e1e"), 1))
        painter.drawRoundedRect(rect, 6, 6)

        if bool(self._style.get("enabled", True)):
            style = self._style
        else:
            # Show libmpv's unstyled default look when custom styling is turned off.
            style = {
                "font": "",
                "size": 55,
                "bold": False,
                "italic": False,
                "spacing": 0.0,
                "color": "#ffffff",
                "opacity": 1.0,
                "outline_on": True,
                "outline_color": "#000000",
                "outline_size": 3.0,
                "shadow_on": False,
                "shadow_color": "#000000",
                "shadow_offset": 0.0,
                "bg_on": False,
                "bg_color": "#000000",
                "bg_opacity": 0.0,
                "blur": 0.0,
            }

        font_family = str(style.get("font") or "")
        font = QFont(font_family) if font_family else QFont()
        size_val = int(style.get("size", 59))
        # Scale mpv's 1080p-based font size into the compact preview strip.
        px_size = max(10, min(26, int(round(size_val * 0.28))))
        font.setPixelSize(px_size)
        font.setBold(bool(style.get("bold", True)))
        font.setItalic(bool(style.get("italic", False)))
        spacing_val = float(style.get("spacing", 0.0))
        if abs(spacing_val) > 0.01:
            font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing_val * 0.6)

        text = "Sample subtitle text"
        fm = QFontMetrics(font)
        text_rect = fm.boundingRect(text)
        x = (self.width() - text_rect.width()) / 2.0
        y = (self.height() + fm.ascent() - fm.descent()) / 2.0
        text_opacity = max(0.0, min(1.0, float(style.get("opacity", 1.0))))

        if bool(style.get("bg_on", False)):
            bg_opacity = max(0.0, min(1.0, float(style.get("bg_opacity", 0.0))))
            if bg_opacity > 0.0:
                box_color = QColor(str(style.get("bg_color", "#000000")))
                box_color.setAlphaF(bg_opacity)
                box_rect = QRect(
                    int(x - 7),
                    int((self.height() - text_rect.height()) / 2.0 - 3),
                    text_rect.width() + 14,
                    text_rect.height() + 6,
                )
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(box_color)
                painter.drawRoundedRect(box_rect, 3, 3)

        blur_val = max(0.0, min(5.0, float(style.get("blur", 0.0))))
        outline_size = float(style.get("outline_size", 0.0)) if bool(style.get("outline_on", False)) else 0.0

        if bool(style.get("shadow_on", False)):
            shadow_off = float(style.get("shadow_offset", 0.0))
            if shadow_off > 0.0:
                delta = max(0.8, min(5.0, shadow_off * 0.7))
                shadow_path = QPainterPath()
                shadow_path.addText(x + delta, y + delta, font, text)
                shadow_color = QColor(str(style.get("shadow_color", "#000000")))
                shadow_color.setAlphaF(0.85 * text_opacity)
                if outline_size > 0.0:
                    spen = QPen(
                        shadow_color,
                        max(0.8, min(3.5, outline_size * 0.8)),
                        Qt.PenStyle.SolidLine,
                        Qt.PenCapStyle.RoundCap,
                        Qt.PenJoinStyle.RoundJoin,
                    )
                    painter.setPen(spen)
                    painter.setBrush(shadow_color)
                    painter.drawPath(shadow_path)
                else:
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(shadow_color)
                    painter.drawPath(shadow_path)

        path = QPainterPath()
        path.addText(x, y, font, text)

        if outline_size > 0.0 or blur_val > 0.0:
            pen_width = min(4.5, outline_size * 0.9 + blur_val * 0.35)
            out_color = QColor(str(style.get("outline_color", "#000000")))
            alpha = text_opacity if outline_size > 0.0 else text_opacity * 0.45
            out_color.setAlphaF(alpha)
            pen = QPen(
                out_color,
                max(0.6, pen_width),
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)

        fill_color = QColor(str(style.get("color", "#ffffff")))
        fill_color.setAlphaF(text_opacity)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(fill_color)
        painter.drawPath(path)
        painter.end()


class _ToggleSwitch(QPushButton):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setFixedSize(32, 18)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if not self.isEnabled():
            painter.setOpacity(0.4)
        checked = self.isChecked()
        track_color = QColor("#ffffff") if checked else QColor("#2a2a2a")
        thumb_color = QColor("#000000") if checked else QColor("#8a8a8a")

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(track_color)
        painter.drawRoundedRect(0, 0, self.width(), self.height(), 9, 9)

        thumb_x = self.width() - 15 if checked else 3
        painter.setBrush(thumb_color)
        painter.drawEllipse(thumb_x, 3, 12, 12)
        painter.end()


class _ColorPickerRow(QWidget):
    color_selected = Signal(str)
    custom_requested = Signal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._color = "#ffffff"
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        self._swatches: list[tuple[str, QPushButton]] = []
        for cname, chex in SUB_STYLE_COLORS:
            sw = QPushButton(self)
            sw.setObjectName("subSwatchBtn")
            sw.setFixedSize(18, 18)
            sw.setToolTip(cname)
            sw.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            sw.clicked.connect(lambda _checked=False, c=chex: self.color_selected.emit(c))
            layout.addWidget(sw)
            self._swatches.append((chex, sw))

        self._custom_btn = QPushButton("...", self)
        self._custom_btn.setObjectName("subToggleChip")
        self._custom_btn.setFixedSize(24, 20)
        self._custom_btn.setToolTip("Custom color...")
        self._custom_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._custom_btn.clicked.connect(lambda: self.custom_requested.emit(self._color))
        layout.addWidget(self._custom_btn)

        self._hex_edit = QLineEdit(self._color, self)
        self._hex_edit.setObjectName("subHexInput")
        self._hex_edit.setFixedWidth(64)
        self._hex_edit.setMaxLength(7)
        self._hex_edit.setToolTip("Hex color (#RRGGBB)")
        self._hex_edit.editingFinished.connect(self._on_hex_committed)
        self._hex_edit.returnPressed.connect(self._on_hex_return)
        layout.addWidget(self._hex_edit)
        layout.addStretch(1)

        self.set_color(self._color)

    @staticmethod
    def _style_swatch(btn: QPushButton, color_hex: str, active: bool) -> None:
        qc = QColor(color_hex)
        disabled_bg = f"rgba({qc.red()}, {qc.green()}, {qc.blue()}, 102)"
        border = "2px solid #ffffff" if active else "1px solid #3a3a3a"
        disabled_border = "2px solid rgba(255, 255, 255, 102)" if active else "1px solid rgba(58, 58, 58, 102)"
        btn.setStyleSheet(
            f"QPushButton#subSwatchBtn {{ background-color: {color_hex}; border: {border}; border-radius: 9px; padding: 0px; }}"
            f"QPushButton#subSwatchBtn:hover {{ border: 2px solid #b8b8b8; }}"
            f"QPushButton#subSwatchBtn:disabled {{ background-color: {disabled_bg}; border: {disabled_border}; }}"
        )

    def _on_hex_return(self) -> None:
        self._on_hex_committed()
        self._hex_edit.clearFocus()

    def _on_hex_committed(self) -> None:
        raw = self._hex_edit.text().strip()
        if raw and not raw.startswith("#"):
            raw = f"#{raw}"
        if re.match(r"^#[0-9a-fA-F]{6}$", raw):
            normalized = raw.lower()
            self._hex_edit.setText(normalized)
            if normalized != self._color:
                self.color_selected.emit(normalized)
        else:
            self._hex_edit.setText(self._color)

    def set_color(self, color_hex: str) -> None:
        self._color = color_hex.lower()
        is_preset = False
        for chex, sw in self._swatches:
            matched = chex.lower() == self._color
            if matched:
                is_preset = True
            self._style_swatch(sw, chex, matched)
        self._custom_btn.setCheckable(True)
        self._custom_btn.setChecked(not is_preset)
        if not self._hex_edit.hasFocus():
            self._hex_edit.setText(self._color)


class _StyleEffectRow(QWidget):
    toggled = Signal(bool)
    color_selected = Signal(str)
    custom_color_requested = Signal(str)
    value_changed = Signal(float)

    def __init__(
        self,
        title: str,
        *,
        max_ticks: int,
        scale: float,
        is_percent: bool = False,
        slider_style: QStyle | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._scale = scale
        self._is_percent = is_percent

        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(5)

        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        hdr.setSpacing(8)
        title_lbl = QLabel(title, self)
        title_lbl.setObjectName("trackSectionLabel")
        hdr.addWidget(title_lbl)
        hdr.addStretch(1)

        self._val_label = QLabel("0", self)
        self._val_label.setObjectName("subValueLabel")
        self._val_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._val_label.setFixedWidth(36)
        hdr.addWidget(self._val_label)

        self._switch = _ToggleSwitch(self)
        self._switch.toggled.connect(self.toggled.emit)
        hdr.addWidget(self._switch)
        col.addLayout(hdr)

        self._color_row = _ColorPickerRow(self)
        self._color_row.color_selected.connect(self.color_selected.emit)
        self._color_row.custom_requested.connect(self.custom_color_requested.emit)
        col.addWidget(self._color_row)

        slider_row = QHBoxLayout()
        slider_row.setContentsMargins(0, 0, 0, 0)
        slider_row.setSpacing(8)
        amt_lbl = QLabel("Opacity" if is_percent else "Size", self)
        amt_lbl.setObjectName("subFieldLabel")
        amt_lbl.setFixedWidth(48)
        slider_row.addWidget(amt_lbl)

        self._slider = QSlider(Qt.Orientation.Horizontal, self)
        if slider_style is not None:
            self._slider.setStyle(slider_style)
        self._slider.setRange(0, max_ticks)
        self._slider.setFixedHeight(18)
        self._slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._slider.valueChanged.connect(lambda v: self.value_changed.emit(round(v * self._scale, 2)))
        slider_row.addWidget(self._slider, stretch=1)
        col.addLayout(slider_row)

    def set_state(self, enabled: bool, color_hex: str, amount: float) -> None:
        self._switch.blockSignals(True)
        self._switch.setChecked(bool(enabled))
        self._switch.blockSignals(False)

        self._color_row.set_color(color_hex)

        ticks = int(round(amount / self._scale))
        ticks = max(self._slider.minimum(), min(self._slider.maximum(), ticks))
        self._slider.blockSignals(True)
        self._slider.setValue(ticks)
        self._slider.blockSignals(False)

        if self._is_percent:
            self._val_label.setText(f"{int(round(amount * 100))}%")
        else:
            self._val_label.setText(f"{amount:.1f}")


class StylePanel(QWidget):
    master_toggled = Signal(bool)
    reset_requested = Signal()
    value_changed = Signal(str, object)
    preset_selected = Signal(dict)
    save_preset_requested = Signal(str)
    delete_preset_requested = Signal(str)
    color_pick_requested = Signal(str, str)
    sub_auto_selected = Signal(str)
    forget_languages_requested = Signal()

    def __init__(self, support: dict[str, bool] | None = None, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("stylePanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._support = dict(support or {})
        self._slider_style = _AbsoluteSliderStyle("Fusion")
        self._current_style: dict[str, object] = dict(DEFAULT_SUB_STYLE)
        self._preset_entries: list[tuple[dict[str, object], QPushButton]] = []
        self._confirming_reset = False
        self._fonts_loaded = False

        self._reset_timer = QTimer(self)
        self._reset_timer.setSingleShot(True)
        self._reset_timer.setInterval(2000)
        self._reset_timer.timeout.connect(self._clear_reset_confirm)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 8, 0, 8)
        root.setSpacing(0)

        self._scroll = QScrollArea(self)
        self._scroll.setObjectName("styleScroll")
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        root.addWidget(self._scroll)

        self._container = QWidget(self._scroll)
        self._container.setObjectName("styleContainer")
        self._container.setMouseTracking(True)
        self._scroll.setWidget(self._container)

        layout = QVBoxLayout(self._container)
        layout.setContentsMargins(12, 4, 12, 8)
        layout.setSpacing(10)

        # Header + preview live outside self._body so disabling custom styles dims controls but keeps preview readable.
        hdr_row = QHBoxLayout()
        hdr_row.setContentsMargins(0, 0, 0, 0)
        hdr_row.setSpacing(8)
        master_lbl = QLabel("Custom subtitle style", self._container)
        master_lbl.setObjectName("queueHeaderLabel")
        hdr_row.addWidget(master_lbl, stretch=1)

        self._reset_btn = QPushButton("Reset", self._container)
        self._reset_btn.setObjectName("subResetBtn")
        self._reset_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._reset_btn.clicked.connect(self._on_reset_clicked)
        hdr_row.addWidget(self._reset_btn)

        self._master_switch = _ToggleSwitch(self._container)
        self._master_switch.toggled.connect(self.master_toggled.emit)
        hdr_row.addWidget(self._master_switch)
        layout.addLayout(hdr_row)

        self._preview_label = _SubPreviewLabel(self._container)
        layout.addWidget(self._preview_label)

        self._body = QWidget(self._container)
        self._body.setMouseTracking(True)
        body_col = QVBoxLayout(self._body)
        body_col.setContentsMargins(0, 0, 0, 0)
        body_col.setSpacing(12)

        # 1. Presets section
        presets_sec = QVBoxLayout()
        presets_sec.setContentsMargins(0, 0, 0, 0)
        presets_sec.setSpacing(5)
        presets_hdr = QLabel("Presets", self._body)
        presets_hdr.setObjectName("trackSectionLabel")
        presets_sec.addWidget(presets_hdr)

        self._presets_wrap = QWidget(self._body)
        self._presets_flow = _FlowLayout(self._presets_wrap, margin=0, h_spacing=4, v_spacing=4)
        presets_sec.addWidget(self._presets_wrap)

        save_row = QHBoxLayout()
        save_row.setContentsMargins(0, 0, 0, 0)
        save_row.setSpacing(4)
        self._save_preset_btn = QPushButton("+ Save current", self._body)
        self._save_preset_btn.setObjectName("subPresetChip")
        self._save_preset_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._save_preset_btn.clicked.connect(self._begin_save_preset)
        save_row.addWidget(self._save_preset_btn)

        self._preset_name_input = QLineEdit(self._body)
        self._preset_name_input.setObjectName("subPresetInput")
        self._preset_name_input.setPlaceholderText("Preset name, press Enter")
        self._preset_name_input.setMaxLength(32)
        self._preset_name_input.hide()
        self._preset_name_input.returnPressed.connect(self._commit_save_preset)
        self._preset_name_input.installEventFilter(self)
        save_row.addWidget(self._preset_name_input, stretch=1)
        save_row.addStretch(1)
        presets_sec.addLayout(save_row)
        body_col.addLayout(presets_sec)

        # 2. Font section
        font_sec = QVBoxLayout()
        font_sec.setContentsMargins(0, 0, 0, 0)
        font_sec.setSpacing(6)
        font_hdr = QLabel("Font", self._body)
        font_hdr.setObjectName("trackSectionLabel")
        font_sec.addWidget(font_hdr)

        font_row = QHBoxLayout()
        font_row.setContentsMargins(0, 0, 0, 0)
        font_row.setSpacing(6)
        self._font_combo = QComboBox(self._body)
        self._font_combo.setObjectName("subFontCombo")
        self._font_combo.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._font_combo.view().setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._font_combo.setMaxVisibleItems(12)
        self._font_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self._font_combo.setMinimumContentsLength(12)
        self._font_combo.addItem("Default", "")
        self._font_combo.currentIndexChanged.connect(self._on_font_combo_changed)
        font_row.addWidget(self._font_combo, stretch=1)

        self._bold_btn = QPushButton("B", self._body)
        self._bold_btn.setObjectName("subToggleChip")
        self._bold_btn.setCheckable(True)
        self._bold_btn.setFixedSize(28, 26)
        self._bold_btn.setToolTip("Bold")
        self._bold_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._bold_btn.toggled.connect(lambda v: self.value_changed.emit("bold", v))
        font_row.addWidget(self._bold_btn)

        self._italic_btn = QPushButton("I", self._body)
        self._italic_btn.setObjectName("subToggleChip")
        self._italic_btn.setCheckable(True)
        self._italic_btn.setFixedSize(28, 26)
        self._italic_btn.setToolTip("Italic")
        self._italic_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._italic_btn.toggled.connect(lambda v: self.value_changed.emit("italic", v))
        font_row.addWidget(self._italic_btn)
        font_sec.addLayout(font_row)

        size_row = QHBoxLayout()
        size_row.setContentsMargins(0, 0, 0, 0)
        size_row.setSpacing(6)
        size_lbl = QLabel("Size", self._body)
        size_lbl.setObjectName("subFieldLabel")
        size_lbl.setFixedWidth(48)
        size_row.addWidget(size_lbl)

        self._size_slider = QSlider(Qt.Orientation.Horizontal, self._body)
        self._size_slider.setStyle(self._slider_style)
        self._size_slider.setRange(SUB_SIZE_MIN, SUB_SIZE_MAX)
        self._size_slider.setFixedHeight(18)
        self._size_slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._size_slider.valueChanged.connect(lambda v: self.value_changed.emit("size", int(v)))
        size_row.addWidget(self._size_slider, stretch=1)

        self._size_minus_btn = QPushButton(self._body)
        self._size_minus_btn.setObjectName("delayStepBtn")
        self._size_minus_btn.setFixedSize(24, 24)
        self._size_minus_btn.setIconSize(QSize(13, 13))
        self._size_minus_btn.setIcon(svg_icon("minus", COLOR_DEFAULT, 13, self.devicePixelRatioF()))
        self._size_minus_btn.setToolTip("Smaller subtitles (Shift+Z)")
        self._size_minus_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._size_minus_btn.clicked.connect(
            lambda: self.value_changed.emit(
                "size",
                max(SUB_SIZE_MIN, int(self._current_style.get("size", 59)) - 2),
            )
        )
        size_row.addWidget(self._size_minus_btn)

        self._size_val_label = QLabel("59", self._body)
        self._size_val_label.setObjectName("subValueLabel")
        self._size_val_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._size_val_label.setFixedWidth(26)
        size_row.addWidget(self._size_val_label)

        self._size_plus_btn = QPushButton(self._body)
        self._size_plus_btn.setObjectName("delayStepBtn")
        self._size_plus_btn.setFixedSize(24, 24)
        self._size_plus_btn.setIconSize(QSize(13, 13))
        self._size_plus_btn.setIcon(svg_icon("plus", COLOR_DEFAULT, 13, self.devicePixelRatioF()))
        self._size_plus_btn.setToolTip("Bigger subtitles (Shift+X)")
        self._size_plus_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._size_plus_btn.clicked.connect(
            lambda: self.value_changed.emit(
                "size",
                min(SUB_SIZE_MAX, int(self._current_style.get("size", 59)) + 2),
            )
        )
        size_row.addWidget(self._size_plus_btn)
        font_sec.addLayout(size_row)

        spacing_row = QHBoxLayout()
        spacing_row.setContentsMargins(0, 0, 0, 0)
        spacing_row.setSpacing(6)
        spacing_lbl = QLabel("Spacing", self._body)
        spacing_lbl.setObjectName("subFieldLabel")
        spacing_lbl.setFixedWidth(48)
        spacing_row.addWidget(spacing_lbl)

        self._spacing_slider = QSlider(Qt.Orientation.Horizontal, self._body)
        self._spacing_slider.setStyle(self._slider_style)
        self._spacing_slider.setRange(-20, 100)
        self._spacing_slider.setFixedHeight(18)
        self._spacing_slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._spacing_slider.valueChanged.connect(
            lambda v: self.value_changed.emit("spacing", round(v / 10.0, 1))
        )
        spacing_row.addWidget(self._spacing_slider, stretch=1)

        self._spacing_val_label = QLabel("0.0", self._body)
        self._spacing_val_label.setObjectName("subValueLabel")
        self._spacing_val_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._spacing_val_label.setFixedWidth(34)
        spacing_row.addWidget(self._spacing_val_label)
        font_sec.addLayout(spacing_row)
        body_col.addLayout(font_sec)

        # 3. Text section
        text_sec = QVBoxLayout()
        text_sec.setContentsMargins(0, 0, 0, 0)
        text_sec.setSpacing(5)
        text_hdr = QLabel("Text", self._body)
        text_hdr.setObjectName("trackSectionLabel")
        text_sec.addWidget(text_hdr)

        self._text_color_row = _ColorPickerRow(self._body)
        self._text_color_row.color_selected.connect(lambda c: self.value_changed.emit("color", c))
        self._text_color_row.custom_requested.connect(
            lambda c: self.color_pick_requested.emit("color", c)
        )
        text_sec.addWidget(self._text_color_row)

        text_op_row = QHBoxLayout()
        text_op_row.setContentsMargins(0, 0, 0, 0)
        text_op_row.setSpacing(6)
        text_op_lbl = QLabel("Opacity", self._body)
        text_op_lbl.setObjectName("subFieldLabel")
        text_op_lbl.setFixedWidth(48)
        text_op_row.addWidget(text_op_lbl)

        self._text_opacity_slider = QSlider(Qt.Orientation.Horizontal, self._body)
        self._text_opacity_slider.setStyle(self._slider_style)
        self._text_opacity_slider.setRange(0, 100)
        self._text_opacity_slider.setFixedHeight(18)
        self._text_opacity_slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._text_opacity_slider.valueChanged.connect(
            lambda v: self.value_changed.emit("opacity", round(v / 100.0, 2))
        )
        text_op_row.addWidget(self._text_opacity_slider, stretch=1)

        self._text_opacity_label = QLabel("100%", self._body)
        self._text_opacity_label.setObjectName("subValueLabel")
        self._text_opacity_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._text_opacity_label.setFixedWidth(36)
        text_op_row.addWidget(self._text_opacity_label)
        text_sec.addLayout(text_op_row)
        body_col.addLayout(text_sec)

        # 4. Outline section
        self._outline_row = _StyleEffectRow(
            "Outline",
            max_ticks=80,
            scale=0.1,
            is_percent=False,
            slider_style=self._slider_style,
            parent=self._body,
        )
        self._outline_row.toggled.connect(lambda v: self.value_changed.emit("outline_on", v))
        self._outline_row.color_selected.connect(
            lambda c: self.value_changed.emit("outline_color", c)
        )
        self._outline_row.custom_color_requested.connect(
            lambda c: self.color_pick_requested.emit("outline_color", c)
        )
        self._outline_row.value_changed.connect(
            lambda v: self.value_changed.emit("outline_size", v)
        )
        body_col.addWidget(self._outline_row)

        # 5. Shadow section
        self._shadow_row = _StyleEffectRow(
            "Shadow",
            max_ticks=80,
            scale=0.1,
            is_percent=False,
            slider_style=self._slider_style,
            parent=self._body,
        )
        self._shadow_row.toggled.connect(lambda v: self.value_changed.emit("shadow_on", v))
        self._shadow_row.color_selected.connect(
            lambda c: self.value_changed.emit("shadow_color", c)
        )
        self._shadow_row.custom_color_requested.connect(
            lambda c: self.color_pick_requested.emit("shadow_color", c)
        )
        self._shadow_row.value_changed.connect(
            lambda v: self.value_changed.emit("shadow_offset", v)
        )
        body_col.addWidget(self._shadow_row)

        # 6. Background section
        bg_sec = QVBoxLayout()
        bg_sec.setContentsMargins(0, 0, 0, 0)
        bg_sec.setSpacing(5)
        self._bg_row = _StyleEffectRow(
            "Background",
            max_ticks=100,
            scale=0.01,
            is_percent=True,
            slider_style=self._slider_style,
            parent=self._body,
        )
        self._bg_row.toggled.connect(lambda v: self.value_changed.emit("bg_on", v))
        self._bg_row.color_selected.connect(lambda c: self.value_changed.emit("bg_color", c))
        self._bg_row.custom_color_requested.connect(
            lambda c: self.color_pick_requested.emit("bg_color", c)
        )
        self._bg_row.value_changed.connect(lambda v: self.value_changed.emit("bg_opacity", v))
        bg_sec.addWidget(self._bg_row)

        self._border_style_row = QWidget(self._body)
        bs_layout = QHBoxLayout(self._border_style_row)
        bs_layout.setContentsMargins(0, 2, 0, 0)
        bs_layout.setSpacing(4)
        bs_lbl = QLabel("Style", self._border_style_row)
        bs_lbl.setObjectName("subFieldLabel")
        bs_lbl.setFixedWidth(48)
        bs_layout.addWidget(bs_lbl)
        self._border_style_buttons: dict[str, QPushButton] = {}
        for bs_key, bs_title in (
            ("outline", "Outline"),
            ("box", "Box"),
            ("background", "Background"),
        ):
            btn = QPushButton(bs_title, self._border_style_row)
            btn.setObjectName("subToggleChip")
            btn.setCheckable(True)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.clicked.connect(lambda _c=False, k=bs_key: self.value_changed.emit("border_style", k))
            bs_layout.addWidget(btn)
            self._border_style_buttons[bs_key] = btn
        bs_layout.addStretch(1)
        # Hide sub-border-style controls cleanly on libmpv builds that do not support it.
        self._border_style_row.setVisible(bool(self._support.get("sub-border-style", False)))
        bg_sec.addWidget(self._border_style_row)
        body_col.addLayout(bg_sec)

        # 7. Position section
        pos_sec = QVBoxLayout()
        pos_sec.setContentsMargins(0, 0, 0, 0)
        pos_sec.setSpacing(5)
        pos_hdr = QLabel("Position", self._body)
        pos_hdr.setObjectName("trackSectionLabel")
        pos_sec.addWidget(pos_hdr)

        pos_row = QHBoxLayout()
        pos_row.setContentsMargins(0, 0, 0, 0)
        pos_row.setSpacing(6)
        pos_lbl = QLabel("Vertical", self._body)
        pos_lbl.setObjectName("subFieldLabel")
        pos_lbl.setFixedWidth(48)
        pos_row.addWidget(pos_lbl)
        self._pos_slider = QSlider(Qt.Orientation.Horizontal, self._body)
        self._pos_slider.setStyle(self._slider_style)
        self._pos_slider.setRange(0, 100)
        self._pos_slider.setFixedHeight(18)
        self._pos_slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._pos_slider.valueChanged.connect(lambda v: self.value_changed.emit("position", int(v)))
        pos_row.addWidget(self._pos_slider, stretch=1)
        self._pos_reset_btn = QPushButton("100", self._body)
        self._pos_reset_btn.setObjectName("delayResetBtn")
        self._pos_reset_btn.setToolTip("Reset subtitle position")
        self._pos_reset_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._pos_reset_btn.setFixedWidth(36)
        self._pos_reset_btn.clicked.connect(lambda: self.value_changed.emit("position", 100))
        pos_row.addWidget(self._pos_reset_btn)
        pos_sec.addLayout(pos_row)

        my_row = QHBoxLayout()
        my_row.setContentsMargins(0, 0, 0, 0)
        my_row.setSpacing(6)
        my_lbl = QLabel("Bottom", self._body)
        my_lbl.setObjectName("subFieldLabel")
        my_lbl.setFixedWidth(48)
        my_row.addWidget(my_lbl)
        self._margin_y_slider = QSlider(Qt.Orientation.Horizontal, self._body)
        self._margin_y_slider.setStyle(self._slider_style)
        self._margin_y_slider.setRange(0, 150)
        self._margin_y_slider.setFixedHeight(18)
        self._margin_y_slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._margin_y_slider.valueChanged.connect(lambda v: self.value_changed.emit("margin_y", int(v)))
        my_row.addWidget(self._margin_y_slider, stretch=1)
        self._margin_y_label = QLabel("22", self._body)
        self._margin_y_label.setObjectName("subValueLabel")
        self._margin_y_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._margin_y_label.setFixedWidth(36)
        my_row.addWidget(self._margin_y_label)
        pos_sec.addLayout(my_row)

        mx_row = QHBoxLayout()
        mx_row.setContentsMargins(0, 0, 0, 0)
        mx_row.setSpacing(6)
        mx_lbl = QLabel("Side", self._body)
        mx_lbl.setObjectName("subFieldLabel")
        mx_lbl.setFixedWidth(48)
        mx_row.addWidget(mx_lbl)
        self._margin_x_slider = QSlider(Qt.Orientation.Horizontal, self._body)
        self._margin_x_slider.setStyle(self._slider_style)
        self._margin_x_slider.setRange(0, 150)
        self._margin_x_slider.setFixedHeight(18)
        self._margin_x_slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._margin_x_slider.valueChanged.connect(lambda v: self.value_changed.emit("margin_x", int(v)))
        mx_row.addWidget(self._margin_x_slider, stretch=1)
        self._margin_x_label = QLabel("25", self._body)
        self._margin_x_label.setObjectName("subValueLabel")
        self._margin_x_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._margin_x_label.setFixedWidth(36)
        mx_row.addWidget(self._margin_x_label)
        pos_sec.addLayout(mx_row)

        blur_row = QHBoxLayout()
        blur_row.setContentsMargins(0, 0, 0, 0)
        blur_row.setSpacing(6)
        blur_lbl = QLabel("Blur", self._body)
        blur_lbl.setObjectName("subFieldLabel")
        blur_lbl.setFixedWidth(48)
        blur_row.addWidget(blur_lbl)
        self._blur_slider = QSlider(Qt.Orientation.Horizontal, self._body)
        self._blur_slider.setStyle(self._slider_style)
        self._blur_slider.setRange(0, 50)
        self._blur_slider.setFixedHeight(18)
        self._blur_slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._blur_slider.valueChanged.connect(
            lambda v: self.value_changed.emit("blur", round(v / 10.0, 1))
        )
        blur_row.addWidget(self._blur_slider, stretch=1)
        self._blur_label = QLabel("0.0", self._body)
        self._blur_label.setObjectName("subValueLabel")
        self._blur_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._blur_label.setFixedWidth(36)
        blur_row.addWidget(self._blur_label)
        pos_sec.addLayout(blur_row)
        body_col.addLayout(pos_sec)

        layout.addWidget(self._body)

        # 8. Advanced section (stays interactive even when Custom subtitle style is off)
        adv_sec = QVBoxLayout()
        adv_sec.setContentsMargins(0, 2, 0, 0)
        adv_sec.setSpacing(6)
        adv_hdr = QLabel("Advanced", self._container)
        adv_hdr.setObjectName("trackSectionLabel")
        adv_sec.addWidget(adv_hdr)

        self._force_wrap = QWidget(self._container)
        force_col = QVBoxLayout(self._force_wrap)
        force_col.setContentsMargins(0, 0, 0, 0)
        force_col.setSpacing(2)

        force_row = QHBoxLayout()
        force_row.setContentsMargins(0, 0, 0, 0)
        force_row.setSpacing(8)
        force_lbl = QLabel("Use my style on styled subtitles", self._force_wrap)
        force_lbl.setObjectName("subValueLabel")
        force_row.addWidget(force_lbl, stretch=1)
        self._force_switch = _ToggleSwitch(self._force_wrap)
        self._force_switch.toggled.connect(lambda v: self.value_changed.emit("force_style", v))
        force_row.addWidget(self._force_switch)
        force_col.addLayout(force_row)

        force_note = QLabel("Overrides fonts and colors in .ass subtitles", self._force_wrap)
        force_note.setObjectName("subNoteLabel")
        force_note.setWordWrap(True)
        force_col.addWidget(force_note)
        adv_sec.addWidget(self._force_wrap)

        sub_auto_col = QVBoxLayout()
        sub_auto_col.setContentsMargins(0, 2, 0, 0)
        sub_auto_col.setSpacing(4)
        sub_auto_lbl = QLabel("Auto-load subtitles", self._container)
        sub_auto_lbl.setObjectName("subFieldLabel")
        sub_auto_col.addWidget(sub_auto_lbl)

        sub_auto_row = QHBoxLayout()
        sub_auto_row.setContentsMargins(0, 0, 0, 0)
        sub_auto_row.setSpacing(4)
        self._sub_auto_buttons: dict[str, QPushButton] = {}
        for mode_key, mode_title in (
            ("no", "Off"),
            ("exact", "Exact"),
            ("fuzzy", "Similar names"),
        ):
            btn = QPushButton(mode_title, self._container)
            btn.setObjectName("subToggleChip")
            btn.setCheckable(True)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.clicked.connect(lambda _c=False, k=mode_key: self.sub_auto_selected.emit(k))
            sub_auto_row.addWidget(btn)
            self._sub_auto_buttons[mode_key] = btn
        sub_auto_row.addStretch(1)
        sub_auto_col.addLayout(sub_auto_row)
        adv_sec.addLayout(sub_auto_col)

        forget_row = QHBoxLayout()
        forget_row.setContentsMargins(0, 2, 0, 0)
        forget_row.setSpacing(0)
        self._forget_lang_btn = QPushButton("Forget language choices", self._container)
        self._forget_lang_btn.setObjectName("subResetBtn")
        self._forget_lang_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._forget_lang_btn.clicked.connect(self.forget_languages_requested.emit)
        forget_row.addWidget(self._forget_lang_btn)
        forget_row.addStretch(1)
        adv_sec.addLayout(forget_row)

        layout.addLayout(adv_sec)
        self.set_presets(
            [{"name": str(p["name"]), "style": dict(p["style"]), "user": False} for p in SUB_STYLE_PRESETS]
        )
        self.set_sub_style(DEFAULT_SUB_STYLE)
        self.set_sub_auto("fuzzy")

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if obj is self._preset_name_input and event.type() == QEvent.Type.KeyPress:
            if event.key() == Qt.Key.Key_Escape:
                self._cancel_save_preset()
                return True
        return super().eventFilter(obj, event)

    @staticmethod
    def _set_active_prop(btn: QPushButton, active: bool) -> None:
        btn.setProperty("active", "true" if active else "false")
        btn.style().unpolish(btn)
        btn.style().polish(btn)

    def _on_reset_clicked(self) -> None:
        if self._confirming_reset:
            self._clear_reset_confirm()
            self.reset_requested.emit()
            return
        self._confirming_reset = True
        self._reset_btn.setText("Reset?")
        self._reset_btn.setProperty("confirming", "true")
        self._reset_btn.style().unpolish(self._reset_btn)
        self._reset_btn.style().polish(self._reset_btn)
        self._reset_timer.start()

    def _clear_reset_confirm(self) -> None:
        self._reset_timer.stop()
        if not self._confirming_reset:
            return
        self._confirming_reset = False
        self._reset_btn.setText("Reset")
        self._reset_btn.setProperty("confirming", "false")
        self._reset_btn.style().unpolish(self._reset_btn)
        self._reset_btn.style().polish(self._reset_btn)

    def _begin_save_preset(self) -> None:
        self._save_preset_btn.hide()
        self._preset_name_input.clear()
        self._preset_name_input.show()
        self._preset_name_input.setFocus(Qt.FocusReason.MouseFocusReason)

    def _cancel_save_preset(self) -> None:
        self._preset_name_input.clearFocus()
        self._preset_name_input.hide()
        self._preset_name_input.clear()
        self._save_preset_btn.show()

    def _commit_save_preset(self) -> None:
        name = self._preset_name_input.text().strip()
        self._cancel_save_preset()
        if name:
            self.save_preset_requested.emit(name)

    def ensure_fonts_loaded(self) -> None:
        if self._fonts_loaded:
            return
        self._fonts_loaded = True
        self._font_combo.blockSignals(True)
        for family in QFontDatabase.families():
            if QFontDatabase.isPrivateFamily(family):
                continue
            self._font_combo.addItem(family, family)
        font_val = str(self._current_style.get("font") or "")
        combo_idx = self._font_combo.findData(font_val)
        self._font_combo.setCurrentIndex(combo_idx if combo_idx >= 0 else 0)
        self._font_combo.blockSignals(False)

    def showEvent(self, event) -> None:
        self.ensure_fonts_loaded()
        super().showEvent(event)

    def _on_font_combo_changed(self, index: int) -> None:
        family = self._font_combo.itemData(index)
        self.value_changed.emit("font", family if isinstance(family, str) else "")

    @staticmethod
    def _preset_matches(style: dict[str, object], preset_style: dict[str, object]) -> bool:
        if not bool(style.get("enabled", True)):
            return False
        for key, target in preset_style.items():
            cur = style.get(key)
            if isinstance(target, bool):
                if bool(cur) != target:
                    return False
            elif isinstance(target, int):
                if int(cur or 0) != target:
                    return False
            elif isinstance(target, float):
                if abs(float(cur or 0.0) - target) >= 0.05:
                    return False
            else:
                if str(cur or "").lower() != str(target).lower():
                    return False
        return True

    def set_presets(self, presets: list[dict[str, object]]) -> None:
        while self._presets_flow.count():
            item = self._presets_flow.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.deleteLater()
        self._preset_entries.clear()

        for preset in presets:
            name = str(preset.get("name", ""))
            pstyle = dict(preset.get("style", {}))
            is_user = bool(preset.get("user", False))
            if not is_user:
                btn = QPushButton(name, self._presets_wrap)
                btn.setObjectName("subPresetChip")
                btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                btn.clicked.connect(lambda _c=False, s=pstyle: self.preset_selected.emit(s))
                self._presets_flow.addWidget(btn)
                self._preset_entries.append((pstyle, btn))
            else:
                pill = QWidget(self._presets_wrap)
                pill_row = QHBoxLayout(pill)
                pill_row.setContentsMargins(0, 0, 0, 0)
                pill_row.setSpacing(1)
                btn = QPushButton(name, pill)
                btn.setObjectName("subPresetChip")
                btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                btn.clicked.connect(lambda _c=False, s=pstyle: self.preset_selected.emit(s))
                pill_row.addWidget(btn)

                del_btn = QPushButton("×", pill)
                del_btn.setObjectName("subPresetDeleteBtn")
                del_btn.setFixedSize(16, 20)
                del_btn.setToolTip(f"Delete {name}")
                del_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                del_btn.clicked.connect(
                    lambda _c=False, n=name: self.delete_preset_requested.emit(n)
                )
                pill_row.addWidget(del_btn)
                self._presets_flow.addWidget(pill)
                self._preset_entries.append((pstyle, btn))

        self._sync_preset_highlights()
        self._presets_wrap.updateGeometry()
        self._container.adjustSize()

    def _sync_preset_highlights(self) -> None:
        for pstyle, btn in self._preset_entries:
            self._set_active_prop(btn, self._preset_matches(self._current_style, pstyle))

    def set_sub_style(self, style: dict[str, object]) -> None:
        self._current_style = dict(style)
        enabled = bool(style.get("enabled", True))

        self._master_switch.blockSignals(True)
        self._master_switch.setChecked(enabled)
        self._master_switch.blockSignals(False)

        self._body.setEnabled(enabled)
        self._force_wrap.setEnabled(enabled)
        self._preview_label.set_sub_style(style)
        self._sync_preset_highlights()

        if self._fonts_loaded:
            font_val = str(style.get("font") or "")
            combo_idx = self._font_combo.findData(font_val)
            if combo_idx < 0:
                combo_idx = 0
            self._font_combo.blockSignals(True)
            self._font_combo.setCurrentIndex(combo_idx)
            self._font_combo.blockSignals(False)

        self._bold_btn.blockSignals(True)
        self._bold_btn.setChecked(bool(style.get("bold", True)))
        self._bold_btn.blockSignals(False)

        self._italic_btn.blockSignals(True)
        self._italic_btn.setChecked(bool(style.get("italic", False)))
        self._italic_btn.blockSignals(False)

        size_val = int(style.get("size", 59))
        self._size_slider.blockSignals(True)
        self._size_slider.setValue(max(SUB_SIZE_MIN, min(SUB_SIZE_MAX, size_val)))
        self._size_slider.blockSignals(False)
        self._size_val_label.setText(str(size_val))

        spacing_val = float(style.get("spacing", 0.0))
        self._spacing_slider.blockSignals(True)
        self._spacing_slider.setValue(max(-20, min(100, int(round(spacing_val * 10)))))
        self._spacing_slider.blockSignals(False)
        self._spacing_val_label.setText(f"{spacing_val:.1f}")

        self._text_color_row.set_color(str(style.get("color", "#ffffff")))
        opacity_pct = max(0, min(100, int(round(float(style.get("opacity", 1.0)) * 100))))
        self._text_opacity_slider.blockSignals(True)
        self._text_opacity_slider.setValue(opacity_pct)
        self._text_opacity_slider.blockSignals(False)
        self._text_opacity_label.setText(f"{opacity_pct}%")

        self._outline_row.set_state(
            bool(style.get("outline_on", True)),
            str(style.get("outline_color", "#000000")),
            float(style.get("outline_size", 3.0)),
        )
        self._shadow_row.set_state(
            bool(style.get("shadow_on", True)),
            str(style.get("shadow_color", "#000000")),
            float(style.get("shadow_offset", 1.5)),
        )
        self._bg_row.set_state(
            bool(style.get("bg_on", False)),
            str(style.get("bg_color", "#000000")),
            float(style.get("bg_opacity", 0.6)),
        )

        bs_val = str(style.get("border_style", "outline"))
        for key, btn in self._border_style_buttons.items():
            btn.blockSignals(True)
            btn.setChecked(key == bs_val)
            btn.blockSignals(False)

        pos_val = max(0, min(100, int(style.get("position", 100))))
        self._pos_slider.blockSignals(True)
        self._pos_slider.setValue(pos_val)
        self._pos_slider.blockSignals(False)
        self._pos_reset_btn.setText(str(pos_val))
        self._set_active_prop(self._pos_reset_btn, pos_val < 100)

        my_val = max(0, min(150, int(style.get("margin_y", 22))))
        self._margin_y_slider.blockSignals(True)
        self._margin_y_slider.setValue(my_val)
        self._margin_y_slider.blockSignals(False)
        self._margin_y_label.setText(str(my_val))

        mx_val = max(0, min(150, int(style.get("margin_x", 25))))
        self._margin_x_slider.blockSignals(True)
        self._margin_x_slider.setValue(mx_val)
        self._margin_x_slider.blockSignals(False)
        self._margin_x_label.setText(str(mx_val))

        blur_val = max(0.0, min(5.0, float(style.get("blur", 0.0))))
        self._blur_slider.blockSignals(True)
        self._blur_slider.setValue(int(round(blur_val * 10)))
        self._blur_slider.blockSignals(False)
        self._blur_label.setText(f"{blur_val:.1f}")

        self._force_switch.blockSignals(True)
        self._force_switch.setChecked(bool(style.get("force_style", False)))
        self._force_switch.blockSignals(False)

    def set_sub_auto(self, mode: str) -> None:
        for key, btn in self._sub_auto_buttons.items():
            btn.blockSignals(True)
            btn.setChecked(key == mode)
            btn.blockSignals(False)

    def desired_height(self, max_height: int) -> int:
        hint = self._container.sizeHint().height() + 20
        return max(120, min(hint, max_height))


class TracksPanel(QWidget):
    audio_selected = Signal(int)
    sub_selected = Signal(object)
    load_sub_requested = Signal()
    open_style_requested = Signal()
    sub_delay_delta = Signal(float)
    sub_delay_reset = Signal()
    speed_selected = Signal(float)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("tracksPanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 8, 0, 8)
        root.setSpacing(0)

        self._scroll = QScrollArea(self)
        self._scroll.setObjectName("tracksScroll")
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        root.addWidget(self._scroll)

        self._container = QWidget(self._scroll)
        self._container.setObjectName("tracksContainer")
        self._container.setMouseTracking(True)
        self._scroll.setWidget(self._container)

        layout = QVBoxLayout(self._container)
        layout.setContentsMargins(12, 4, 12, 4)
        layout.setSpacing(10)

        self._audio_section = QWidget(self._container)
        audio_col = QVBoxLayout(self._audio_section)
        audio_col.setContentsMargins(0, 0, 0, 0)
        audio_col.setSpacing(2)
        audio_hdr = QLabel("Audio", self._audio_section)
        audio_hdr.setObjectName("trackSectionLabel")
        audio_col.addWidget(audio_hdr)
        self._audio_list_layout = QVBoxLayout()
        self._audio_list_layout.setContentsMargins(0, 0, 0, 0)
        self._audio_list_layout.setSpacing(2)
        audio_col.addLayout(self._audio_list_layout)
        layout.addWidget(self._audio_section)

        self._sub_section = QWidget(self._container)
        sub_col = QVBoxLayout(self._sub_section)
        sub_col.setContentsMargins(0, 0, 0, 0)
        sub_col.setSpacing(2)
        sub_hdr = QLabel("Subtitles", self._sub_section)
        sub_hdr.setObjectName("trackSectionLabel")
        sub_col.addWidget(sub_hdr)
        self._sub_list_layout = QVBoxLayout()
        self._sub_list_layout.setContentsMargins(0, 0, 0, 0)
        self._sub_list_layout.setSpacing(2)
        sub_col.addLayout(self._sub_list_layout)

        self._delay_row = QWidget(self._sub_section)
        delay_row_layout = QHBoxLayout(self._delay_row)
        delay_row_layout.setContentsMargins(8, 4, 4, 2)
        delay_row_layout.setSpacing(4)
        delay_lbl = QLabel("Delay", self._delay_row)
        delay_lbl.setObjectName("trackSectionLabel")
        delay_row_layout.addWidget(delay_lbl)
        delay_row_layout.addStretch(1)

        minus_btn = QPushButton(self._delay_row)
        minus_btn.setObjectName("delayStepBtn")
        minus_btn.setFixedSize(26, 26)
        minus_btn.setIconSize(QSize(14, 14))
        minus_btn.setIcon(svg_icon("minus", COLOR_DEFAULT, 14, self.devicePixelRatioF()))
        minus_btn.setToolTip("Decrease subtitle delay (Z)")
        minus_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        minus_btn.clicked.connect(lambda: self.sub_delay_delta.emit(-0.1))
        delay_row_layout.addWidget(minus_btn)
        self._delay_minus_btn = minus_btn

        self._delay_btn = QPushButton("0.0s", self._delay_row)
        self._delay_btn.setObjectName("delayResetBtn")
        self._delay_btn.setToolTip("Reset subtitle delay")
        self._delay_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._delay_btn.clicked.connect(self.sub_delay_reset.emit)
        delay_row_layout.addWidget(self._delay_btn)

        plus_btn = QPushButton(self._delay_row)
        plus_btn.setObjectName("delayStepBtn")
        plus_btn.setFixedSize(26, 26)
        plus_btn.setIconSize(QSize(14, 14))
        plus_btn.setIcon(svg_icon("plus", COLOR_DEFAULT, 14, self.devicePixelRatioF()))
        plus_btn.setToolTip("Increase subtitle delay (X)")
        plus_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        plus_btn.clicked.connect(lambda: self.sub_delay_delta.emit(0.1))
        delay_row_layout.addWidget(plus_btn)
        self._delay_plus_btn = plus_btn
        sub_col.addWidget(self._delay_row)

        self._style_btn = QPushButton("Subtitle style...", self._sub_section)
        self._style_btn.setObjectName("trackActionBtn")
        self._style_btn.setToolTip("Subtitle appearance (Shift+S)")
        self._style_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._style_btn.clicked.connect(self.open_style_requested.emit)
        sub_col.addWidget(self._style_btn)

        load_sub_btn = QPushButton("Load file...", self._sub_section)
        load_sub_btn.setObjectName("trackActionBtn")
        load_sub_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        load_sub_btn.clicked.connect(self.load_sub_requested.emit)
        sub_col.addWidget(load_sub_btn)
        layout.addWidget(self._sub_section)

        self._speed_section = QWidget(self._container)
        speed_col = QVBoxLayout(self._speed_section)
        speed_col.setContentsMargins(0, 0, 0, 0)
        speed_col.setSpacing(4)
        speed_hdr = QLabel("Speed", self._speed_section)
        speed_hdr.setObjectName("trackSectionLabel")
        speed_col.addWidget(speed_hdr)

        speed_row = QHBoxLayout()
        speed_row.setContentsMargins(0, 0, 0, 0)
        speed_row.setSpacing(4)
        self._speed_buttons: list[tuple[float, QPushButton]] = []
        for preset in SPEED_PRESETS:
            btn = QPushButton(_format_speed(preset), self._speed_section)
            btn.setObjectName("speedBtn")
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.clicked.connect(lambda _checked=False, s=preset: self.speed_selected.emit(s))
            speed_row.addWidget(btn)
            self._speed_buttons.append((preset, btn))
        speed_col.addLayout(speed_row)
        layout.addWidget(self._speed_section)

        self._audio_section.hide()
        self._sub_section.hide()
        self._style_btn.hide()
        self.set_speed(1.0)
        self.set_sub_delay(0.0)

    @staticmethod
    def _clear_layout(target: QVBoxLayout) -> None:
        while target.count():
            item = target.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()

    @staticmethod
    def _set_active_prop(btn: QPushButton, active: bool) -> None:
        btn.setProperty("active", "true" if active else "false")
        btn.style().unpolish(btn)
        btn.style().polish(btn)

    def _make_track_button(self, text: str, active: bool, on_click) -> QPushButton:
        btn = QPushButton(text, self._container)
        btn.setObjectName("trackItemBtn")
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._set_active_prop(btn, active)
        btn.clicked.connect(on_click)
        return btn

    def rebuild(
        self,
        tracks: dict[str, list[dict]],
        media_kind: str,
        has_media: bool,
        speed: float,
        sub_delay: float,
    ) -> None:
        self._clear_layout(self._audio_list_layout)
        self._clear_layout(self._sub_list_layout)

        is_video = has_media and media_kind == "video"
        audio_tracks = tracks.get("audio", []) if is_video else []
        sub_tracks = tracks.get("sub", []) if is_video else []

        show_audio = is_video and len(audio_tracks) > 1
        self._audio_section.setVisible(show_audio)
        if show_audio:
            for tr in audio_tracks:
                tid = int(tr["id"])
                btn = self._make_track_button(
                    tr.get("label", f"Track {tid}"),
                    bool(tr.get("selected", False)),
                    lambda _checked=False, x=tid: self.audio_selected.emit(x),
                )
                self._audio_list_layout.addWidget(btn)

        # Hide subtitles section for audio files or idle state; allow external loading on video files.
        self._sub_section.setVisible(is_video)
        has_subs = is_video and len(sub_tracks) > 0
        self._delay_row.setVisible(has_subs)
        self._style_btn.setVisible(has_subs)
        if is_video and has_subs:
            any_selected = any(bool(tr.get("selected", False)) for tr in sub_tracks)
            off_btn = self._make_track_button(
                "Off",
                not any_selected,
                lambda _checked=False: self.sub_selected.emit(None),
            )
            self._sub_list_layout.addWidget(off_btn)
            for tr in sub_tracks:
                tid = int(tr["id"])
                btn = self._make_track_button(
                    tr.get("label", f"Track {tid}"),
                    bool(tr.get("selected", False)),
                    lambda _checked=False, x=tid: self.sub_selected.emit(x),
                )
                self._sub_list_layout.addWidget(btn)

        self.set_speed(speed)
        self.set_sub_delay(sub_delay)
        self._container.adjustSize()
        self._container.updateGeometry()

    def set_speed(self, speed: float) -> None:
        for preset, btn in self._speed_buttons:
            self._set_active_prop(btn, abs(speed - preset) < 0.01)

    def set_sub_delay(self, seconds: float) -> None:
        rounded = round(seconds, 1)
        self._delay_btn.setText(_format_delay(rounded))
        self._set_active_prop(self._delay_btn, abs(rounded) >= 0.05)

    def desired_height(self, max_height: int) -> int:
        hint = self._container.sizeHint().height() + 20
        return max(76, min(hint, max_height))


class PicturePanel(QWidget):
    value_changed = Signal(str, int)
    reset_requested = Signal()

    _ROWS: tuple[tuple[str, str], ...] = (
        ("brightness", "Brightness"),
        ("contrast", "Contrast"),
        ("saturation", "Saturation"),
        ("gamma", "Gamma"),
    )

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("picturePanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._slider_style = _AbsoluteSliderStyle("Fusion")
        self._sliders: dict[str, _PictureSlider] = {}
        self._value_labels: dict[str, QLabel] = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 14)
        layout.setSpacing(10)

        hdr_row = QHBoxLayout()
        hdr_row.setContentsMargins(0, 0, 0, 2)
        hdr_row.setSpacing(8)
        hdr = QLabel("Picture", self)
        hdr.setObjectName("queueHeaderLabel")
        hdr_row.addWidget(hdr, stretch=1)

        self._reset_btn = QPushButton("Reset", self)
        self._reset_btn.setObjectName("subResetBtn")
        self._reset_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._reset_btn.clicked.connect(self.reset_requested.emit)
        hdr_row.addWidget(self._reset_btn)
        layout.addLayout(hdr_row)

        for key, title in self._ROWS:
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(8)

            lbl = QLabel(title, self)
            lbl.setObjectName("subFieldLabel")
            lbl.setFixedWidth(68)
            row.addWidget(lbl)

            slider = _PictureSlider(Qt.Orientation.Horizontal, self)
            slider.setStyle(self._slider_style)
            slider.setRange(-100, 100)
            slider.setValue(0)
            slider.setFixedHeight(18)
            slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            slider.setToolTip(f"Double-click to reset {title.lower()}")
            slider.valueChanged.connect(lambda val, k=key: self.value_changed.emit(k, int(val)))
            slider.double_clicked.connect(lambda k=key: self.value_changed.emit(k, 0))
            row.addWidget(slider, stretch=1)

            val_lbl = QLabel("0", self)
            val_lbl.setObjectName("subValueLabel")
            val_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            val_lbl.setFixedWidth(34)
            row.addWidget(val_lbl)

            layout.addLayout(row)
            self._sliders[key] = slider
            self._value_labels[key] = val_lbl

        self.set_picture({prop: 0 for prop in PICTURE_PROPS})

    def set_picture(self, picture: dict[str, int]) -> None:
        for key, _title in self._ROWS:
            val = max(-100, min(100, int(picture.get(key, 0))))
            slider = self._sliders[key]
            if slider.value() != val:
                slider.blockSignals(True)
                slider.setValue(val)
                slider.blockSignals(False)
            self._value_labels[key].setText(str(val))

    def desired_height(self, max_height: int) -> int:
        hint = self.sizeHint().height()
        return max(80, min(hint, max_height))


# Single source of truth for both QShortcut registration and the ShortcutsPanel sheet.
SHORTCUT_GROUPS: tuple[tuple[str, tuple[dict[str, object], ...]], ...] = (
    (
        "Playback",
        (
            {
                "desc": "Play / Pause",
                "bindings": ({"seq": Qt.Key.Key_Space, "cap": "Space", "fn": lambda w: w._engine_toggle_pause()},),
            },
            {
                "desc": "Seek back 5s",
                "bindings": ({"seq": Qt.Key.Key_Left, "cap": "Left", "fn": lambda w: w._seek_relative(-5)},),
            },
            {
                "desc": "Seek forward 5s",
                "bindings": ({"seq": Qt.Key.Key_Right, "cap": "Right", "fn": lambda w: w._seek_relative(5)},),
            },
            {
                "desc": "Volume +5%",
                "bindings": ({"seq": Qt.Key.Key_Up, "cap": "Up", "fn": lambda w: w._adjust_volume(5)},),
            },
            {
                "desc": "Volume -5%",
                "bindings": ({"seq": Qt.Key.Key_Down, "cap": "Down", "fn": lambda w: w._adjust_volume(-5)},),
            },
            {
                "desc": "Mute",
                "bindings": ({"seq": Qt.Key.Key_M, "cap": "M", "fn": lambda w: w._toggle_mute()},),
            },
            {
                "desc": "Frame step forward",
                "bindings": ({"seq": Qt.Key.Key_Period, "cap": ".", "fn": lambda w: w._frame_step()},),
            },
            {
                "desc": "Frame step back",
                "bindings": ({"seq": Qt.Key.Key_Comma, "cap": ",", "fn": lambda w: w._frame_back_step()},),
            },
            {
                "desc": "A-B loop",
                "bindings": ({"seq": Qt.Key.Key_L, "cap": "L", "fn": lambda w: w._cycle_ab_loop()},),
            },
            {
                "desc": "Speed -0.25x",
                "bindings": ({"seq": Qt.Key.Key_BracketLeft, "cap": "[", "fn": lambda w: w._step_speed(-0.25)},),
            },
            {
                "desc": "Speed +0.25x",
                "bindings": ({"seq": Qt.Key.Key_BracketRight, "cap": "]", "fn": lambda w: w._step_speed(0.25)},),
            },
            {
                "desc": "Reset speed 1x",
                "bindings": ({"seq": Qt.Key.Key_Backspace, "cap": "Backspace", "fn": lambda w: w._reset_speed()},),
            },
        ),
    ),
    (
        "Queue",
        (
            {
                "desc": "Open files or folders",
                "bindings": ({"seq": Qt.Key.Key_O, "cap": "O", "fn": lambda w: w._open_file_dialog()},),
            },
            {
                "desc": "Open folder",
                "bindings": (
                    {"seq": "Shift+O", "cap": "Shift+O", "fn": lambda w: w._open_folder_dialog(from_shortcut=True)},
                ),
            },
            {
                "desc": "Next track",
                "bindings": ({"seq": Qt.Key.Key_N, "cap": "N", "fn": lambda w: w._engine.next()},),
            },
            {
                "desc": "Previous track",
                "bindings": ({"seq": Qt.Key.Key_P, "cap": "P", "fn": lambda w: w._engine.previous()},),
            },
            {
                "desc": "Cycle repeat",
                "bindings": ({"seq": Qt.Key.Key_R, "cap": "R", "fn": lambda w: w._cycle_repeat()},),
            },
            {
                "desc": "Toggle shuffle",
                "bindings": ({"seq": Qt.Key.Key_H, "cap": "H", "fn": lambda w: w._toggle_shuffle()},),
            },
            {
                "desc": "Toggle queue",
                "bindings": ({"seq": Qt.Key.Key_Q, "cap": "Q", "fn": lambda w: w._toggle_queue_panel()},),
            },
        ),
    ),
    (
        "Audio and subtitles",
        (
            {
                "desc": "Toggle tracks panel",
                "bindings": ({"seq": Qt.Key.Key_T, "cap": "T", "fn": lambda w: w._toggle_tracks_panel()},),
            },
            {
                "desc": "Toggle custom subtitle style",
                "bindings": ({"seq": "Shift+T", "cap": "Shift+T", "fn": lambda w: w._toggle_sub_style_enabled()},),
            },
            {
                "desc": "Cycle audio track",
                "bindings": ({"seq": Qt.Key.Key_A, "cap": "A", "fn": lambda w: w._cycle_audio_track()},),
            },
            {
                "desc": "Cycle subtitle track",
                "bindings": ({"seq": Qt.Key.Key_S, "cap": "S", "fn": lambda w: w._cycle_sub_track()},),
            },
            {
                "desc": "Toggle subtitle style panel",
                "bindings": ({"seq": "Shift+S", "cap": "Shift+S", "fn": lambda w: w._toggle_style_panel()},),
            },
            {
                "desc": "Subtitle delay -0.1s",
                "bindings": ({"seq": Qt.Key.Key_Z, "cap": "Z", "fn": lambda w: w._step_sub_delay(-0.1)},),
            },
            {
                "desc": "Subtitle delay +0.1s",
                "bindings": ({"seq": Qt.Key.Key_X, "cap": "X", "fn": lambda w: w._step_sub_delay(0.1)},),
            },
            {
                "desc": "Subtitle size -2",
                "bindings": ({"seq": "Shift+Z", "cap": "Shift+Z", "fn": lambda w: w._step_sub_size(-2)},),
            },
            {
                "desc": "Subtitle size +2",
                "bindings": ({"seq": "Shift+X", "cap": "Shift+X", "fn": lambda w: w._step_sub_size(2)},),
            },
        ),
    ),
    (
        "Picture",
        (
            {
                "desc": "Toggle picture panel",
                "bindings": ({"seq": Qt.Key.Key_E, "cap": "E", "fn": lambda w: w._toggle_picture_panel()},),
            },
            {
                "desc": "Contrast -2",
                "bindings": ({"seq": Qt.Key.Key_1, "cap": "1", "fn": lambda w: w._step_picture("contrast", -2)},),
            },
            {
                "desc": "Contrast +2",
                "bindings": ({"seq": Qt.Key.Key_2, "cap": "2", "fn": lambda w: w._step_picture("contrast", 2)},),
            },
            {
                "desc": "Brightness -2",
                "bindings": ({"seq": Qt.Key.Key_3, "cap": "3", "fn": lambda w: w._step_picture("brightness", -2)},),
            },
            {
                "desc": "Brightness +2",
                "bindings": ({"seq": Qt.Key.Key_4, "cap": "4", "fn": lambda w: w._step_picture("brightness", 2)},),
            },
            {
                "desc": "Gamma -2",
                "bindings": ({"seq": Qt.Key.Key_5, "cap": "5", "fn": lambda w: w._step_picture("gamma", -2)},),
            },
            {
                "desc": "Gamma +2",
                "bindings": ({"seq": Qt.Key.Key_6, "cap": "6", "fn": lambda w: w._step_picture("gamma", 2)},),
            },
            {
                "desc": "Saturation -2",
                "bindings": ({"seq": Qt.Key.Key_7, "cap": "7", "fn": lambda w: w._step_picture("saturation", -2)},),
            },
            {
                "desc": "Saturation +2",
                "bindings": ({"seq": Qt.Key.Key_8, "cap": "8", "fn": lambda w: w._step_picture("saturation", 2)},),
            },
        ),
    ),
    (
        "Window",
        (
            {
                "desc": "Toggle fullscreen",
                "bindings": ({"seq": Qt.Key.Key_F11, "cap": "F11", "fn": lambda w: w.toggle_fullscreen()},),
            },
            {
                "desc": "Close panel / Exit fullscreen",
                "bindings": ({"seq": Qt.Key.Key_Escape, "cap": "Esc", "fn": lambda w: w._on_escape()},),
            },
        ),
    ),
    (
        "Other",
        (
            {
                "desc": "Save screenshot",
                "bindings": ({"seq": "Ctrl+S", "cap": "Ctrl+S", "fn": lambda w: w._take_screenshot()},),
            },
            {
                "desc": "Shortcuts cheat sheet",
                "bindings": (
                    {"seq": Qt.Key.Key_F1, "cap": "F1", "fn": lambda w: w._toggle_shortcuts_panel()},
                    # Accept Shift+? alongside ? so both XKB unshifted and Shift-modified ? events match one shortcut.
                    {"seq": "?", "extra_seqs": ("Shift+?",), "cap": "?", "fn": lambda w: w._toggle_shortcuts_panel()},
                ),
            },
            {
                "desc": "Performance overlay",
                "bindings": ({"seq": Qt.Key.Key_F3, "cap": "F3", "fn": lambda w: w._toggle_perf_overlay()},),
            },
        ),
    ),
)


class ShortcutsPanel(QWidget):
    def __init__(
        self,
        groups: tuple[tuple[str, tuple[dict[str, object], ...]], ...] = SHORTCUT_GROUPS,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("shortcutsPanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._key_caps: list[str] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 8, 0, 8)
        root.setSpacing(0)

        self._scroll = QScrollArea(self)
        self._scroll.setObjectName("shortcutsScroll")
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        root.addWidget(self._scroll)

        self._container = QWidget(self._scroll)
        self._container.setObjectName("shortcutsContainer")
        self._container.setMouseTracking(True)
        self._scroll.setWidget(self._container)

        layout = QVBoxLayout(self._container)
        layout.setContentsMargins(14, 4, 14, 6)
        layout.setSpacing(10)

        hdr = QLabel("Shortcuts", self._container)
        hdr.setObjectName("queueHeaderLabel")
        layout.addWidget(hdr)

        for group_title, entries in groups:
            sec = QVBoxLayout()
            sec.setContentsMargins(0, 0, 0, 0)
            sec.setSpacing(5)
            sec_lbl = QLabel(group_title, self._container)
            sec_lbl.setObjectName("trackSectionLabel")
            sec.addWidget(sec_lbl)

            for entry in entries:
                row = QHBoxLayout()
                row.setContentsMargins(0, 0, 0, 0)
                row.setSpacing(6)

                desc = QLabel(str(entry["desc"]), self._container)
                desc.setObjectName("shortcutDescLabel")
                row.addWidget(desc, stretch=1)

                caps_wrap = QHBoxLayout()
                caps_wrap.setContentsMargins(0, 0, 0, 0)
                caps_wrap.setSpacing(4)
                for binding in entry["bindings"]:
                    cap_text = str(binding["cap"])
                    self._key_caps.append(cap_text)
                    cap = QLabel(cap_text, self._container)
                    cap.setObjectName("shortcutKeyCap")
                    caps_wrap.addWidget(cap)
                row.addLayout(caps_wrap)
                sec.addLayout(row)

            layout.addLayout(sec)

        self._container.adjustSize()

    def displayed_caps(self) -> list[str]:
        return list(self._key_caps)

    def desired_height(self, max_height: int) -> int:
        hint = self._container.sizeHint().height() + 20
        return max(120, min(hint, max_height))


class AudioView(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("audioView")
        self.setAutoFillBackground(True)
        self.setMouseTracking(True)

        self._source_pixmap: QPixmap | None = None

        self._layout = QVBoxLayout(self)
        # Keep centered content clear of the floating title and controls bars.
        self._layout.setContentsMargins(32, 40, 32, 108)
        self._layout.setSpacing(6)
        self._layout.addStretch(1)

        self._art_label = QLabel(self)
        self._art_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._art_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._layout.addWidget(self._art_label, alignment=Qt.AlignmentFlag.AlignCenter)

        self._title_label = _ElidedLabel(self)
        self._title_label.setObjectName("audioTitleLabel")
        self._title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._layout.addWidget(self._title_label)

        self._artist_label = _ElidedLabel(self)
        self._artist_label.setObjectName("audioMetaLabel")
        self._artist_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._artist_label.hide()
        self._layout.addWidget(self._artist_label)

        self._album_label = _ElidedLabel(self)
        self._album_label.setObjectName("audioMetaLabel")
        self._album_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._album_label.hide()
        self._layout.addWidget(self._album_label)

        self._layout.addStretch(1)
        self._update_art_pixmap()

    def set_artwork(self, pixmap: QPixmap | None) -> None:
        self._source_pixmap = pixmap if (pixmap is not None and not pixmap.isNull()) else None
        self._update_art_pixmap()

    def set_metadata(self, title: str, artist: str, album: str) -> None:
        self._title_label.set_full_text(title)
        self._artist_label.set_full_text(artist)
        self._artist_label.setVisible(bool(artist))
        self._album_label.set_full_text(album)
        self._album_label.setVisible(bool(album))
        self._update_art_pixmap()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_art_pixmap()

    def _update_art_pixmap(self) -> None:
        margins = self._layout.contentsMargins()
        spacing = self._layout.spacing()
        # Subtract margins, top/bottom stretch gaps, and visible label heights so nothing clips at min height.
        used_h = margins.top() + margins.bottom() + spacing * 2
        for lbl in (self._title_label, self._artist_label, self._album_label):
            if not lbl.isHidden():
                used_h += lbl.sizeHint().height() + spacing

        avail_w = max(96, self.width() - (margins.left() + margins.right()))
        avail_h = max(96, self.height() - used_h)
        max_side = min(ART_MAX_SIZE, avail_w, avail_h)
        dpr = self.devicePixelRatioF()

        if self._source_pixmap is not None:
            target_px = max(1, int(round(max_side * dpr)))
            scaled = self._source_pixmap.scaled(
                target_px,
                target_px,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            logical_w = max(1, int(round(scaled.width() / dpr)))
            logical_h = max(1, int(round(scaled.height() / dpr)))
            canvas = QPixmap(scaled.size())
            canvas.setDevicePixelRatio(dpr)
            canvas.fill(Qt.GlobalColor.transparent)

            painter = QPainter(canvas)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            path = QPainterPath()
            path.addRoundedRect(0, 0, logical_w, logical_h, ART_RADIUS, ART_RADIUS)
            painter.setClipPath(path)
            scaled.setDevicePixelRatio(dpr)
            painter.drawPixmap(0, 0, scaled)
            painter.end()

            self._art_label.setFixedSize(logical_w, logical_h)
            self._art_label.setPixmap(canvas)
            return

        # Render placeholder directly onto a rounded pixmap so layout sizing matches artwork.
        px_side = max(1, int(round(max_side * dpr)))
        canvas = QPixmap(px_side, px_side)
        canvas.setDevicePixelRatio(dpr)
        canvas.fill(Qt.GlobalColor.transparent)

        painter = QPainter(canvas)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        path = QPainterPath()
        path.addRoundedRect(0, 0, max_side, max_side, ART_RADIUS, ART_RADIUS)
        painter.fillPath(path, QColor("#111111"))

        note_side = max(24, max_side // 3)
        note_pm = svg_pixmap("music-note", "#666666", note_side, dpr=dpr)
        offset = (max_side - note_side) // 2
        painter.drawPixmap(offset, offset, note_pm)
        painter.end()

        self._art_label.setFixedSize(max_side, max_side)
        self._art_label.setPixmap(canvas)


class _FadeProxy(QLabel):
    # Animate a grabbed widget snapshot via QPainter opacity instead of QGraphicsOpacityEffect.
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._opacity = 1.0
        self._snapshot = QPixmap()
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.hide()

    def set_snapshot(self, pixmap: QPixmap, size: QSize) -> None:
        self._snapshot = pixmap
        self.resize(size)

    def clear_snapshot(self) -> None:
        self._snapshot = QPixmap()

    def get_opacity(self) -> float:
        return self._opacity

    def set_opacity(self, value: float) -> None:
        val = max(0.0, min(1.0, float(value)))
        if val != self._opacity:
            self._opacity = val
            self.update()

    opacity = Property(float, get_opacity, set_opacity)

    def paintEvent(self, _event) -> None:
        if self._snapshot.isNull() or self._opacity <= 0.0:
            return
        painter = QPainter(self)
        painter.setOpacity(self._opacity)
        painter.drawPixmap(0, 0, self._snapshot)


def _format_time(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


class PlayerWindow(QMainWindow):
    def __init__(self, settings: SettingsStore | None = None) -> None:
        super().__init__()
        self._perf_enabled = False
        self._perf_printed_env = False
        self._perf_paintgl_samples: deque[tuple[float, float]] = deque()
        self._perf_cycle_samples: deque[tuple[float, float]] = deque()
        self._perf_stall_samples: deque[tuple[float, float]] = deque()
        self._perf_pos_samples: deque[float] = deque()
        self._perf_stall_last = 0.0
        self._settings_ready = False
        self._settings = settings if settings is not None else SettingsStore()
        self.setWindowTitle("Media Player")
        # Preserve existing window flags so X11 minimize/maximize hints stay intact.
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.FramelessWindowHint)
        self.setMinimumSize(MIN_WIDTH, MIN_HEIGHT)
        self._normal_geometry = QRect(0, 0, 960, 580)
        self._apply_saved_window_geometry()
        self.setAcceptDrops(True)
        self.setStyleSheet(APP_QSS)

        self._duration = 0.0
        self._last_known_position = 0.0
        self._pending_position_ui: float | None = None
        self._pending_resume_toast: tuple[str, float] | None = None
        self._pending_resume_check: str | None = None
        self._is_seeking = False
        self._is_adjusting_volume = False
        self._dialog_open = False
        self._active_dialog: QDialog | None = None
        self._open_menu: QMenu | None = None
        self._open_menu_open = False
        self._has_media = False
        self._is_playing = False
        self._is_muted = False
        self._is_shuffled = False
        self._volume = 100
        self._media_kind = "video"
        self._current_path = ""
        self._last_played_path = ""
        self._current_index = -1
        self._queue_len = 0
        self._queue_open = False
        self._tracks_open = False
        self._picture_open = False
        self._style_open = False
        self._shortcuts_open = False
        self._ab_loop: tuple[float | None, float | None] = (None, None)
        self._shortcuts: list[tuple[str, QShortcut]] = []
        self.is_fullscreen = False
        self._transitioning = False
        self._pending_fullscreen_target: bool | None = None
        self._cursor_hidden = False
        self._bars_target_visible = True
        self._toast_target_visible = False
        self._last_seek_key_ts = 0.0
        self._last_seek_key_delta = 0.0
        self._last_mouse_pos = QCursor.pos()
        self._slider_style = _AbsoluteSliderStyle("Fusion")

        app = QApplication.instance()
        if app is not None:
            if not isinstance(app.style(), _AbsoluteSliderStyle):
                app.setStyle(_AbsoluteSliderStyle("Fusion"))
            if "QToolTip" not in app.styleSheet():
                app.setStyleSheet(app.styleSheet() + TOOLTIP_QSS)

        # Manual move/resize state avoids X11 _NET_WM_MOVERESIZE coordinate issues.
        self._drag_mode: str | None = None
        self._drag_edges = Qt.Edge(0)
        self._drag_start_pos = QPoint()
        self._drag_start_geom = QRect()

        self._signals = _EngineSignals(self)
        self._signals.position_changed.connect(self._on_position_ui)
        self._signals.duration_changed.connect(self._on_duration_ui)
        self._signals.playing_changed.connect(self._on_playing_ui)
        self._signals.title_changed.connect(self._on_title_ui)
        self._signals.volume_changed.connect(self._on_volume_ui)
        self._signals.mute_changed.connect(self._on_mute_ui)
        self._signals.media_kind_changed.connect(self._on_media_kind_ui)
        self._signals.metadata_changed.connect(self._on_metadata_ui)
        self._signals.tracks_changed.connect(self._on_tracks_changed_ui)
        self._signals.sub_delay_changed.connect(self._on_sub_delay_ui)
        self._signals.sub_auto_changed.connect(self._on_sub_auto_ui)
        self._signals.sub_style_changed.connect(self._on_sub_style_ui)
        self._signals.sub_presets_changed.connect(self._on_sub_presets_changed_ui)
        self._signals.picture_changed.connect(self._on_picture_ui)
        self._signals.shuffle_changed.connect(self._on_shuffle_ui)
        self._signals.speed_changed.connect(self._on_speed_ui)
        self._signals.ended.connect(self._on_ended_ui)
        self._signals.track_skipped.connect(self._on_track_skipped_ui)
        self._signals.queue_changed.connect(self._on_queue_changed_ui)
        self._signals.queue_meta_changed.connect(self._on_queue_meta_ui)
        self._signals.index_changed.connect(self._on_index_changed_ui)
        self._signals.screenshot_saved.connect(self._on_screenshot_saved_ui)
        self._signals.screenshot_failed.connect(self._on_screenshot_failed_ui)
        self._signals.ab_loop_changed.connect(self._on_ab_loop_ui)
        self._signals.resume_prepared.connect(self._on_resume_prepared_ui)

        self._artwork_signals = _ArtworkSignals(self)
        self._artwork_signals.loaded.connect(self._on_artwork_loaded)

        self._engine = PlayerEngine(settings=self._settings)
        self._engine.on_position = self._signals.position_changed.emit
        self._engine.on_duration = self._signals.duration_changed.emit
        self._engine.on_playing = self._signals.playing_changed.emit
        self._engine.on_title = self._signals.title_changed.emit
        self._engine.on_volume = self._signals.volume_changed.emit
        self._engine.on_mute = self._signals.mute_changed.emit
        self._engine.on_media_kind = self._signals.media_kind_changed.emit
        self._engine.on_metadata = self._signals.metadata_changed.emit
        self._engine.on_tracks_changed = self._signals.tracks_changed.emit
        self._engine.on_sub_delay = self._signals.sub_delay_changed.emit
        self._engine.on_sub_auto = self._signals.sub_auto_changed.emit
        self._engine.on_sub_style = self._signals.sub_style_changed.emit
        self._engine.on_sub_presets_changed = self._signals.sub_presets_changed.emit
        self._engine.on_picture = self._signals.picture_changed.emit
        self._engine.on_shuffle = self._signals.shuffle_changed.emit
        self._engine.on_speed = self._signals.speed_changed.emit
        self._engine.on_ended = self._signals.ended.emit
        self._engine.on_track_skipped = self._signals.track_skipped.emit
        self._engine.on_queue_changed = self._signals.queue_changed.emit
        self._engine.on_queue_meta = self._signals.queue_meta_changed.emit
        self._engine.on_index_changed = self._signals.index_changed.emit
        self._engine.on_screenshot = self._signals.screenshot_saved.emit
        self._engine.on_screenshot_failed = self._signals.screenshot_failed.emit
        self._engine.on_ab_loop = self._signals.ab_loop_changed.emit
        self._engine.resume_provider = self._provide_resume

        self._build_ui()
        self._setup_animations()
        self._bind_shortcuts()

        # App-wide filter handles edge resize, title drag, double-click, and hover tracking.
        if app is not None:
            app.installEventFilter(self)

        self._engine.set_volume(self._settings.get_volume())
        self._engine.set_mute(self._settings.get_mute())
        self._engine.set_repeat(self._settings.get_repeat())
        self._engine.set_shuffle(self._settings.get_shuffle())

        self._on_volume_ui(self._engine.get_volume())
        self._on_mute_ui(self._engine.get_mute())
        self._on_shuffle_ui(self._engine.get_shuffle())
        self._on_picture_ui(self._engine.get_picture())
        self._on_speed_ui(self._engine.get_speed())
        self._on_sub_delay_ui(self._engine.get_sub_delay())
        self._style_panel.set_presets(self._engine.get_sub_presets())
        self._style_panel.set_sub_style(self._engine.get_sub_style())
        self._style_panel.set_sub_auto(self._engine.get_sub_auto())
        self._sync_play_button()
        self._sync_repeat_button()
        self._sync_shuffle_button()
        self._sync_fullscreen_button()
        self._sync_maximize_button()
        self._sync_panel_buttons()
        self._sync_picture_visibility()
        self._update_nav_buttons()
        self._update_queue_button()

        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.setInterval(AUTOHIDE_DELAY_MS)
        self._hide_timer.timeout.connect(self._animate_hide)

        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self._hide_toast)

        self._resume_timer = QTimer(self)
        self._resume_timer.setInterval(5000)
        self._resume_timer.timeout.connect(self._on_resume_timer_tick)

        self._fs_reveal_timer = QTimer(self)
        self._fs_reveal_timer.setSingleShot(True)
        self._fs_reveal_timer.setInterval(FULLSCREEN_REVEAL_MS)
        self._fs_reveal_timer.timeout.connect(self._show_controls)

        # Safety fallback if X11 never delivers WindowStateChange during fullscreen toggle.
        self._fs_fallback_timer = QTimer(self)
        self._fs_fallback_timer.setSingleShot(True)
        self._fs_fallback_timer.setInterval(600)
        self._fs_fallback_timer.timeout.connect(self._finish_fullscreen_transition)

        self._perf_stall_timer = QTimer(self)
        self._perf_stall_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._perf_stall_timer.setInterval(16)
        self._perf_stall_timer.timeout.connect(self._on_perf_stall_tick)

        self._perf_refresh_timer = QTimer(self)
        self._perf_refresh_timer.setInterval(500)
        self._perf_refresh_timer.timeout.connect(self._refresh_perf_overlay)

        self._window_save_timer = QTimer(self)
        self._window_save_timer.setSingleShot(True)
        self._window_save_timer.setInterval(500)
        self._window_save_timer.timeout.connect(self._save_window_settings)

        self._set_perf_enabled(os.environ.get("MP_PERF") == "1")
        if self._pending_restored_maximized:
            self.setWindowState(self.windowState() | Qt.WindowState.WindowMaximized)
        self._settings_ready = True

    def _apply_saved_window_geometry(self) -> None:
        win = self._settings.get_window()
        restored_w = max(MIN_WIDTH, int(win["width"]))
        restored_h = max(MIN_HEIGHT, int(win["height"]))
        restored_x = win["x"]
        restored_y = win["y"]

        screens = QGuiApplication.screens()
        primary = QGuiApplication.primaryScreen()
        title_bar_visible = False
        if restored_x is not None and restored_y is not None:
            candidate = QRect(int(restored_x), int(restored_y), restored_w, restored_h)
            title_bar = QRect(candidate.x(), candidate.y(), candidate.width(), 32)
            title_bar_visible = any(s.availableGeometry().contains(title_bar) for s in screens)
        else:
            candidate = QRect(0, 0, restored_w, restored_h)

        if title_bar_visible:
            self.setGeometry(candidate)
            self._normal_geometry = QRect(candidate)
        else:
            self.resize(restored_w, restored_h)
            if primary is not None:
                avail = primary.availableGeometry()
                w = min(restored_w, avail.width())
                h = min(restored_h, avail.height())
                if w != restored_w or h != restored_h:
                    self.resize(w, h)
                cx = avail.x() + max(0, (avail.width() - self.width()) // 2)
                cy = avail.y() + max(0, (avail.height() - self.height()) // 2)
                self.move(cx, cy)
            self._normal_geometry = QRect(self.geometry())

        self._pending_restored_maximized = bool(win["maximized"])

    def _schedule_window_save(self) -> None:
        if not self._settings_ready or self._drag_mode is not None:
            return
        self._window_save_timer.start()

    def _save_window_settings(self) -> None:
        if not self._settings_ready:
            return
        geom = self._normal_geometry
        self._settings.set_window(
            geom.width(),
            geom.height(),
            geom.x(),
            geom.y(),
            bool(self.isMaximized()),
        )

    def _make_icon_button(
        self,
        object_name: str,
        width: int,
        height: int,
        icon_size: int,
        tooltip: str,
        on_click,
        parent: QWidget,
    ) -> QPushButton:
        btn = QPushButton(parent)
        btn.setObjectName(object_name)
        btn.setFixedSize(width, height)
        btn.setIconSize(QSize(icon_size, icon_size))
        btn.setToolTip(tooltip)
        btn.setMouseTracking(True)
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn.clicked.connect(on_click)
        return btn

    def _build_ui(self) -> None:
        central = QWidget(self)
        central.setObjectName("centralWidget")
        central.setMouseTracking(True)
        self.setMouseTracking(True)
        self.setCentralWidget(central)

        self._root_layout = QVBoxLayout(central)
        # Keep a 6px border around the stage for edge resizing when unmaximized.
        self._root_layout.setContentsMargins(RESIZE_MARGIN, RESIZE_MARGIN, RESIZE_MARGIN, RESIZE_MARGIN)
        self._root_layout.setSpacing(0)

        # Stage hosts the stacked video/audio views plus floating overlay bars on top.
        self._stage = QWidget(central)
        self._stage.setObjectName("stageWidget")
        self._stage.setMouseTracking(True)
        self._root_layout.addWidget(self._stage, stretch=1)

        self._stack = QStackedLayout(self._stage)
        self._stack.setContentsMargins(0, 0, 0, 0)

        self._video_frame = VideoWidget(self._engine, self._stage)
        self._video_frame.setObjectName("videoFrame")
        self._video_frame.setMouseTracking(True)
        self._stack.addWidget(self._video_frame)

        self._audio_view = AudioView(self._stage)
        self._stack.addWidget(self._audio_view)
        self._stack.setCurrentWidget(self._video_frame)

        self._queue_panel = QueuePanel(self._stage)
        self._queue_panel.hide()
        self._queue_panel.play_requested.connect(self._play_index_with_resume)
        self._queue_panel.remove_requested.connect(self._engine.remove_at)
        self._queue_panel.move_requested.connect(self._engine.move)
        self._queue_panel.clear_requested.connect(self._engine.clear_queue)

        self._tracks_panel = TracksPanel(self._stage)
        self._tracks_panel.hide()
        self._tracks_panel.audio_selected.connect(self._engine.set_audio_track)
        self._tracks_panel.sub_selected.connect(self._engine.set_sub_track)
        self._tracks_panel.load_sub_requested.connect(self._open_subtitle_dialog)
        self._tracks_panel.open_style_requested.connect(self._open_style_panel)
        self._tracks_panel.sub_delay_delta.connect(self._adjust_sub_delay)
        self._tracks_panel.sub_delay_reset.connect(lambda: self._engine.set_sub_delay(0.0))
        self._tracks_panel.speed_selected.connect(self._engine.set_speed)

        self._picture_panel = PicturePanel(self._stage)
        self._picture_panel.hide()
        self._picture_panel.value_changed.connect(self._on_picture_slider_changed)
        self._picture_panel.reset_requested.connect(self._engine.reset_picture)

        self._style_panel = StylePanel(self._engine.get_sub_style_support(), self._stage)
        self._style_panel.hide()
        self._style_panel.master_toggled.connect(self._engine.set_sub_style_enabled)
        self._style_panel.reset_requested.connect(self._engine.reset_sub_style)
        self._style_panel.value_changed.connect(self._engine.set_sub_style_value)
        self._style_panel.preset_selected.connect(self._apply_sub_preset)
        self._style_panel.save_preset_requested.connect(self._save_sub_preset)
        self._style_panel.delete_preset_requested.connect(self._delete_sub_preset)
        self._style_panel.color_pick_requested.connect(self._pick_sub_color)
        self._style_panel.sub_auto_selected.connect(self._engine.set_sub_auto)
        self._style_panel.forget_languages_requested.connect(self._forget_language_choices)

        self._shortcuts_panel = ShortcutsPanel(SHORTCUT_GROUPS, self._stage)
        self._shortcuts_panel.hide()

        self._title_bar = QWidget(self._stage)
        self._title_bar.setObjectName("titleBar")
        self._title_bar.setFixedHeight(32)
        self._title_bar.setMouseTracking(True)
        title_layout = QHBoxLayout(self._title_bar)
        title_layout.setContentsMargins(12, 0, 0, 0)
        title_layout.setSpacing(2)

        self._title_label = QLabel("No media loaded", self._title_bar)
        self._title_label.setObjectName("titleLabel")
        self._title_label.setMinimumWidth(0)
        self._title_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        # Let drags and double-clicks on the title text pass through to the title bar.
        self._title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        title_layout.addWidget(self._title_label, stretch=1)

        dpr = self.devicePixelRatioF()

        self._open_btn = self._make_icon_button(
            "topIconBtn", 34, 32, 18, "Open (O)", self._show_open_menu, self._title_bar
        )
        self._open_btn.setIcon(svg_icon("open", COLOR_DEFAULT, 18, dpr))
        title_layout.addWidget(self._open_btn)

        self._tracks_btn = self._make_icon_button(
            "topIconBtn", 34, 32, 18, "Tracks (T)", self._toggle_tracks_panel, self._title_bar
        )
        title_layout.addWidget(self._tracks_btn)

        self._picture_btn = self._make_icon_button(
            "topIconBtn", 34, 32, 18, "Picture (E)", self._toggle_picture_panel, self._title_bar
        )
        self._picture_btn.hide()
        title_layout.addWidget(self._picture_btn)

        self._queue_btn = self._make_icon_button(
            "topIconBtn", 34, 32, 18, "Queue (Q)", self._toggle_queue_panel, self._title_bar
        )
        title_layout.addWidget(self._queue_btn)

        self._shortcuts_btn = self._make_icon_button(
            "topIconBtn", 34, 32, 18, "Shortcuts (F1)", self._toggle_shortcuts_panel, self._title_bar
        )
        title_layout.addWidget(self._shortcuts_btn)

        self._fs_btn = self._make_icon_button(
            "topIconBtn", 34, 32, 18, "Fullscreen (F11)", self.toggle_fullscreen, self._title_bar
        )
        title_layout.addWidget(self._fs_btn)

        divider_wrap = QWidget(self._title_bar)
        divider_wrap.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        divider_layout = QHBoxLayout(divider_wrap)
        divider_layout.setContentsMargins(4, 0, 4, 0)
        divider_layout.setSpacing(0)
        divider = QWidget(divider_wrap)
        divider.setObjectName("topDivider")
        divider.setFixedSize(1, 16)
        divider.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        divider_layout.addWidget(divider)
        title_layout.addWidget(divider_wrap)

        self._min_btn = self._make_icon_button(
            "titleBtn", 38, 32, 16, "Minimize", self.showMinimized, self._title_bar
        )
        self._min_btn.setIcon(svg_icon("minimize", COLOR_DEFAULT, 16, dpr))
        title_layout.addWidget(self._min_btn)

        self._max_btn = self._make_icon_button(
            "titleBtn", 38, 32, 16, "Maximize", self._toggle_maximize, self._title_bar
        )
        title_layout.addWidget(self._max_btn)

        self._close_btn = self._make_icon_button(
            "closeBtn", 40, 32, 16, "Close", self.close, self._title_bar
        )
        self._close_btn.setIcon(svg_icon("close", COLOR_DEFAULT, 16, dpr))
        title_layout.addWidget(self._close_btn)

        self._controls_bar = QWidget(self._stage)
        self._controls_bar.setObjectName("controlsBar")
        self._controls_bar.setMouseTracking(True)
        controls_layout = QVBoxLayout(self._controls_bar)
        controls_layout.setContentsMargins(16, 12, 16, 12)
        controls_layout.setSpacing(6)

        seek_row = QHBoxLayout()
        seek_row.setSpacing(10)

        self._current_time_label = QLabel("00:00", self._controls_bar)
        self._current_time_label.setObjectName("timeLabel")
        seek_row.addWidget(self._current_time_label)

        self._seek_slider = _SeekSlider(Qt.Orientation.Horizontal, self._controls_bar)
        self._seek_slider.setStyle(self._slider_style)
        self._seek_slider.setRange(0, 1000)
        self._seek_slider.setFixedHeight(20)
        self._seek_slider.setMouseTracking(True)
        self._seek_slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._seek_slider.setEnabled(False)
        self._seek_slider.sliderPressed.connect(self._on_seek_pressed)
        self._seek_slider.sliderMoved.connect(self._on_seek_moved)
        self._seek_slider.valueChanged.connect(self._on_seek_value_changed)
        self._seek_slider.sliderReleased.connect(self._on_seek_released)
        seek_row.addWidget(self._seek_slider, stretch=1)

        self._total_time_label = QLabel("00:00", self._controls_bar)
        self._total_time_label.setObjectName("timeLabel")
        seek_row.addWidget(self._total_time_label)

        controls_layout.addLayout(seek_row)

        buttons_row = QHBoxLayout()
        buttons_row.setSpacing(4)

        self._prev_btn = self._make_icon_button(
            "iconBtn", 36, 36, 20, "Previous (P)", self._engine.previous, self._controls_bar
        )
        self._prev_btn.setIcon(svg_icon("previous", COLOR_DEFAULT, 20, dpr))
        buttons_row.addWidget(self._prev_btn)

        self._play_btn = self._make_icon_button(
            "iconBtn", 42, 42, 24, "Play (Space)", self._engine_toggle_pause, self._controls_bar
        )
        buttons_row.addWidget(self._play_btn)

        self._next_btn = self._make_icon_button(
            "iconBtn", 36, 36, 20, "Next (N)", self._engine.next, self._controls_bar
        )
        self._next_btn.setIcon(svg_icon("next", COLOR_DEFAULT, 20, dpr))
        buttons_row.addWidget(self._next_btn)

        self._repeat_btn = self._make_icon_button(
            "iconBtn", 36, 36, 20, "Repeat: Off (R)", self._cycle_repeat, self._controls_bar
        )
        buttons_row.addWidget(self._repeat_btn)

        self._shuffle_btn = self._make_icon_button(
            "iconBtn", 36, 36, 20, "Shuffle (H)", self._toggle_shuffle, self._controls_bar
        )
        buttons_row.addWidget(self._shuffle_btn)

        buttons_row.addStretch(1)

        self._vol_btn = self._make_icon_button(
            "iconBtn", 36, 36, 20, "Mute (M)", self._toggle_mute, self._controls_bar
        )
        buttons_row.addWidget(self._vol_btn)

        self._volume_slider = QSlider(Qt.Orientation.Horizontal, self._controls_bar)
        self._volume_slider.setStyle(self._slider_style)
        self._volume_slider.setRange(0, 100)
        self._volume_slider.setFixedWidth(110)
        self._volume_slider.setFixedHeight(20)
        self._volume_slider.setMouseTracking(True)
        self._volume_slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._volume_slider.sliderPressed.connect(self._on_volume_pressed)
        self._volume_slider.sliderReleased.connect(self._on_volume_released)
        self._volume_slider.valueChanged.connect(self._on_volume_slider_changed)
        buttons_row.addWidget(self._volume_slider)

        controls_layout.addLayout(buttons_row)
        self._controls_bar.adjustSize()

        self._toast_label = QLabel(self._stage)
        self._toast_label.setObjectName("toastLabel")
        self._toast_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._toast_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._toast_label.hide()

        self._perf_label = QLabel(self._stage)
        self._perf_label.setObjectName("perfOverlay")
        self._perf_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._perf_label.setStyleSheet(
            "background-color: rgba(0, 0, 0, 185);"
            "color: #e8e8e8;"
            "font-family: monospace;"
            "font-size: 11px;"
            "padding: 6px 8px;"
            "border-radius: 6px;"
        )
        self._perf_label.move(8, 36)
        self._perf_label.hide()
        self._video_frame.gl_initialized.connect(self._on_gl_initialized)

        self._title_proxy = _FadeProxy(self._stage)
        self._controls_proxy = _FadeProxy(self._stage)
        self._queue_proxy = _FadeProxy(self._stage)
        self._tracks_proxy = _FadeProxy(self._stage)
        self._picture_proxy = _FadeProxy(self._stage)
        self._style_proxy = _FadeProxy(self._stage)
        self._shortcuts_proxy = _FadeProxy(self._stage)
        self._toast_proxy = _FadeProxy(self._stage)
        self._raise_overlays()

    @staticmethod
    def _grab_snapshot(widget: QWidget) -> QPixmap:
        widget.ensurePolished()
        if widget.layout() is not None:
            widget.layout().activate()
        return widget.grab()

    def _raise_overlays(self) -> None:
        self._queue_panel.raise_()
        self._queue_proxy.raise_()
        self._tracks_panel.raise_()
        self._tracks_proxy.raise_()
        self._picture_panel.raise_()
        self._picture_proxy.raise_()
        self._style_panel.raise_()
        self._style_proxy.raise_()
        self._shortcuts_panel.raise_()
        self._shortcuts_proxy.raise_()
        self._title_bar.raise_()
        self._title_proxy.raise_()
        self._controls_bar.raise_()
        self._controls_proxy.raise_()
        self._toast_label.raise_()
        self._toast_proxy.raise_()
        self._perf_label.raise_()

    def _setup_animations(self) -> None:
        self._title_opacity_anim = QPropertyAnimation(self._title_proxy, b"opacity", self)
        self._controls_opacity_anim = QPropertyAnimation(self._controls_proxy, b"opacity", self)
        self._title_pos_anim = QPropertyAnimation(self._title_proxy, b"pos", self)
        self._controls_pos_anim = QPropertyAnimation(self._controls_proxy, b"pos", self)

        self._anim_group = QParallelAnimationGroup(self)
        self._anim_group.addAnimation(self._title_opacity_anim)
        self._anim_group.addAnimation(self._controls_opacity_anim)
        self._anim_group.addAnimation(self._title_pos_anim)
        self._anim_group.addAnimation(self._controls_pos_anim)
        self._anim_group.finished.connect(self._on_anim_finished)

        self._queue_opacity_anim = QPropertyAnimation(self._queue_proxy, b"opacity", self)
        self._queue_pos_anim = QPropertyAnimation(self._queue_proxy, b"pos", self)

        self._queue_anim_group = QParallelAnimationGroup(self)
        self._queue_anim_group.addAnimation(self._queue_opacity_anim)
        self._queue_anim_group.addAnimation(self._queue_pos_anim)
        self._queue_anim_group.finished.connect(self._on_queue_anim_finished)

        self._tracks_opacity_anim = QPropertyAnimation(self._tracks_proxy, b"opacity", self)
        self._tracks_pos_anim = QPropertyAnimation(self._tracks_proxy, b"pos", self)

        self._tracks_anim_group = QParallelAnimationGroup(self)
        self._tracks_anim_group.addAnimation(self._tracks_opacity_anim)
        self._tracks_anim_group.addAnimation(self._tracks_pos_anim)
        self._tracks_anim_group.finished.connect(self._on_tracks_anim_finished)

        self._picture_opacity_anim = QPropertyAnimation(self._picture_proxy, b"opacity", self)
        self._picture_pos_anim = QPropertyAnimation(self._picture_proxy, b"pos", self)

        self._picture_anim_group = QParallelAnimationGroup(self)
        self._picture_anim_group.addAnimation(self._picture_opacity_anim)
        self._picture_anim_group.addAnimation(self._picture_pos_anim)
        self._picture_anim_group.finished.connect(self._on_picture_anim_finished)

        self._style_opacity_anim = QPropertyAnimation(self._style_proxy, b"opacity", self)
        self._style_pos_anim = QPropertyAnimation(self._style_proxy, b"pos", self)

        self._style_anim_group = QParallelAnimationGroup(self)
        self._style_anim_group.addAnimation(self._style_opacity_anim)
        self._style_anim_group.addAnimation(self._style_pos_anim)
        self._style_anim_group.finished.connect(self._on_style_anim_finished)

        self._shortcuts_opacity_anim = QPropertyAnimation(self._shortcuts_proxy, b"opacity", self)
        self._shortcuts_pos_anim = QPropertyAnimation(self._shortcuts_proxy, b"pos", self)

        self._shortcuts_anim_group = QParallelAnimationGroup(self)
        self._shortcuts_anim_group.addAnimation(self._shortcuts_opacity_anim)
        self._shortcuts_anim_group.addAnimation(self._shortcuts_pos_anim)
        self._shortcuts_anim_group.finished.connect(self._on_shortcuts_anim_finished)

        self._toast_anim = QPropertyAnimation(self._toast_proxy, b"opacity", self)
        self._toast_anim.finished.connect(self._on_toast_anim_finished)

    def _bind_shortcuts(self) -> None:
        self._shortcuts = []
        for _group_title, entries in SHORTCUT_GROUPS:
            for entry in entries:
                for binding in entry["bindings"]:
                    fn = binding["fn"]
                    seqs = [QKeySequence(binding["seq"])]
                    seqs.extend(QKeySequence(s) for s in binding.get("extra_seqs", ()))
                    sc = QShortcut(self)
                    sc.setKeys(seqs)
                    sc.activated.connect(lambda f=fn: f(self))
                    self._shortcuts.append((str(binding["cap"]), sc))

    def _bar_positions(self) -> tuple[QPoint, QPoint, QPoint, QPoint, int, int, int]:
        vw = max(1, self._stage.width())
        vh = max(1, self._stage.height())
        ch = self._controls_bar.sizeHint().height()
        title_rest = QPoint(0, 0)
        title_hidden = QPoint(0, -SLIDE_OFFSET_PX)
        controls_rest = QPoint(0, vh - ch)
        controls_hidden = QPoint(0, vh - ch + SLIDE_OFFSET_PX)
        return title_rest, title_hidden, controls_rest, controls_hidden, vw, 32, ch

    def _queue_panel_positions(self) -> tuple[QPoint, QPoint, int, int]:
        vw = max(1, self._stage.width())
        vh = max(1, self._stage.height())
        th = 32
        ch = self._controls_bar.sizeHint().height()
        pw = min(QUEUE_PANEL_WIDTH, vw)
        ph = max(100, vh - th - ch)
        # Anchor below title bar and above controls bar so neither bar covers rows or Clear.
        return QPoint(vw - pw, th), QPoint(vw + SLIDE_OFFSET_PX, th), pw, ph

    def _tracks_panel_positions(self) -> tuple[QPoint, QPoint, int, int]:
        vw = max(1, self._stage.width())
        vh = max(1, self._stage.height())
        th = 32
        ch = self._controls_bar.sizeHint().height()
        pw = min(TRACKS_PANEL_WIDTH, max(160, vw - 24))
        max_h = max(80, vh - th - ch - 16)
        ph = self._tracks_panel.desired_height(max_h)
        x = max(8, vw - pw - 12)
        y = th + 8
        return QPoint(x, y), QPoint(vw + SLIDE_OFFSET_PX, y), pw, ph

    def _position_tracks_panel(self) -> None:
        tracks_rest, tracks_hidden, tpw, tph = self._tracks_panel_positions()
        self._tracks_panel.resize(tpw, tph)
        if self._tracks_anim_group.state() == QAbstractAnimation.State.Running:
            self._tracks_pos_anim.setEndValue(tracks_rest if self._tracks_open else tracks_hidden)
            if self._tracks_proxy.size() != self._tracks_panel.size():
                self._tracks_proxy.set_snapshot(self._grab_snapshot(self._tracks_panel), self._tracks_panel.size())
        elif self._tracks_open:
            self._tracks_panel.move(tracks_rest)
        else:
            self._tracks_panel.move(tracks_hidden)

    def _picture_panel_positions(self) -> tuple[QPoint, QPoint, int, int]:
        vw = max(1, self._stage.width())
        vh = max(1, self._stage.height())
        th = 32
        ch = self._controls_bar.sizeHint().height()
        pw = min(PICTURE_PANEL_WIDTH, max(160, vw - 24))
        max_h = max(80, vh - th - ch - 16)
        ph = self._picture_panel.desired_height(max_h)
        x = max(8, vw - pw - 12)
        y = th + 8
        return QPoint(x, y), QPoint(vw + SLIDE_OFFSET_PX, y), pw, ph

    def _position_picture_panel(self) -> None:
        pic_rest, pic_hidden, ppw, pph = self._picture_panel_positions()
        self._picture_panel.resize(ppw, pph)
        if self._picture_anim_group.state() == QAbstractAnimation.State.Running:
            self._picture_pos_anim.setEndValue(pic_rest if self._picture_open else pic_hidden)
            if self._picture_proxy.size() != self._picture_panel.size():
                self._picture_proxy.set_snapshot(self._grab_snapshot(self._picture_panel), self._picture_panel.size())
        elif self._picture_open:
            self._picture_panel.move(pic_rest)
        else:
            self._picture_panel.move(pic_hidden)

    def _style_panel_positions(self) -> tuple[QPoint, QPoint, int, int]:
        vw = max(1, self._stage.width())
        vh = max(1, self._stage.height())
        th = 32
        ch = self._controls_bar.sizeHint().height()
        pw = min(STYLE_PANEL_WIDTH, max(180, vw - 24))
        max_h = max(100, vh - th - ch - 16)
        ph = self._style_panel.desired_height(max_h)
        x = max(8, vw - pw - 12)
        y = th + 8
        return QPoint(x, y), QPoint(vw + SLIDE_OFFSET_PX, y), pw, ph

    def _position_style_panel(self) -> None:
        style_rest, style_hidden, spw, sph = self._style_panel_positions()
        self._style_panel.resize(spw, sph)
        if self._style_anim_group.state() == QAbstractAnimation.State.Running:
            self._style_pos_anim.setEndValue(style_rest if self._style_open else style_hidden)
            if self._style_proxy.size() != self._style_panel.size():
                self._style_proxy.set_snapshot(self._grab_snapshot(self._style_panel), self._style_panel.size())
        elif self._style_open:
            self._style_panel.move(style_rest)
        else:
            self._style_panel.move(style_hidden)

    def _shortcuts_panel_positions(self) -> tuple[QPoint, QPoint, int, int]:
        vw = max(1, self._stage.width())
        vh = max(1, self._stage.height())
        th = 32
        ch = self._controls_bar.sizeHint().height()
        pw = min(SHORTCUTS_PANEL_WIDTH, max(200, vw - 24))
        max_h = max(120, vh - th - ch - 16)
        ph = self._shortcuts_panel.desired_height(max_h)
        x = max(8, vw - pw - 12)
        y = th + 8
        return QPoint(x, y), QPoint(vw + SLIDE_OFFSET_PX, y), pw, ph

    def _position_shortcuts_panel(self) -> None:
        sc_rest, sc_hidden, scw, sch = self._shortcuts_panel_positions()
        self._shortcuts_panel.resize(scw, sch)
        if self._shortcuts_anim_group.state() == QAbstractAnimation.State.Running:
            self._shortcuts_pos_anim.setEndValue(sc_rest if self._shortcuts_open else sc_hidden)
            if self._shortcuts_proxy.size() != self._shortcuts_panel.size():
                self._shortcuts_proxy.set_snapshot(
                    self._grab_snapshot(self._shortcuts_panel), self._shortcuts_panel.size()
                )
        elif self._shortcuts_open:
            self._shortcuts_panel.move(sc_rest)
        else:
            self._shortcuts_panel.move(sc_hidden)

    def _position_bars(self) -> None:
        title_rest, title_hidden, controls_rest, controls_hidden, vw, th, ch = self._bar_positions()
        self._title_bar.resize(vw, th)
        self._controls_bar.resize(vw, ch)

        if self._anim_group.state() == QAbstractAnimation.State.Running:
            # Keep animated bars horizontally aligned and update end targets on resize.
            if self._bars_target_visible:
                self._title_pos_anim.setEndValue(title_rest)
                self._controls_pos_anim.setEndValue(controls_rest)
            else:
                self._title_pos_anim.setEndValue(title_hidden)
                self._controls_pos_anim.setEndValue(controls_hidden)
            if self._title_proxy.size() != self._title_bar.size():
                self._title_proxy.set_snapshot(self._grab_snapshot(self._title_bar), self._title_bar.size())
            if self._controls_proxy.size() != self._controls_bar.size():
                self._controls_proxy.set_snapshot(self._grab_snapshot(self._controls_bar), self._controls_bar.size())
        elif self._bars_target_visible:
            self._title_bar.move(title_rest)
            self._controls_bar.move(controls_rest)
        else:
            self._title_bar.move(title_hidden)
            self._controls_bar.move(controls_hidden)

        queue_rest, queue_hidden, pw, ph = self._queue_panel_positions()
        self._queue_panel.resize(pw, ph)
        if self._queue_anim_group.state() == QAbstractAnimation.State.Running:
            self._queue_pos_anim.setEndValue(queue_rest if self._queue_open else queue_hidden)
            if self._queue_proxy.size() != self._queue_panel.size():
                self._queue_proxy.set_snapshot(self._grab_snapshot(self._queue_panel), self._queue_panel.size())
        elif self._queue_open:
            self._queue_panel.move(queue_rest)
        else:
            self._queue_panel.move(queue_hidden)

        self._position_tracks_panel()
        self._position_picture_panel()
        self._position_style_panel()
        self._position_shortcuts_panel()
        self._position_toast()

    def _position_toast(self) -> None:
        vw = max(1, self._stage.width())
        self._toast_label.setMaximumWidth(max(120, vw - 48))
        self._toast_label.adjustSize()
        x = max(0, (vw - self._toast_label.width()) // 2)
        self._toast_label.move(x, 42)
        if self._toast_proxy.isVisible():
            self._toast_proxy.move(x, 42)

    def show_toast(self, text: str, ms: int = 1500) -> None:
        self._toast_timer.stop()
        self._toast_label.setText(text)
        self._position_toast()
        self._toast_target_visible = True
        anim_running = self._toast_anim.state() == QAbstractAnimation.State.Running
        self._toast_anim.stop()
        if anim_running and self._toast_proxy.isVisible():
            start_op = self._toast_proxy.get_opacity()
        elif self._toast_label.isVisible():
            start_op = 1.0
        else:
            start_op = 0.0
        self._toast_proxy.set_snapshot(self._grab_snapshot(self._toast_label), self._toast_label.size())
        self._toast_label.hide()
        self._toast_proxy.move(self._toast_label.pos())
        self._toast_proxy.set_opacity(start_op)
        self._toast_proxy.show()
        self._raise_overlays()
        self._toast_anim.setDuration(SHOW_ANIM_MS)
        self._toast_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._toast_anim.setStartValue(start_op)
        self._toast_anim.setEndValue(1.0)
        self._toast_anim.start()
        self._toast_timer.start(max(1, int(ms)))

    def _hide_toast(self) -> None:
        self._toast_target_visible = False
        anim_running = self._toast_anim.state() == QAbstractAnimation.State.Running
        self._toast_anim.stop()
        if anim_running and self._toast_proxy.isVisible():
            start_op = self._toast_proxy.get_opacity()
        elif self._toast_label.isVisible():
            start_op = 1.0
        else:
            start_op = 0.0
        self._toast_proxy.set_snapshot(self._grab_snapshot(self._toast_label), self._toast_label.size())
        self._toast_label.hide()
        self._toast_proxy.move(self._toast_label.pos())
        self._toast_proxy.set_opacity(start_op)
        self._toast_proxy.show()
        self._raise_overlays()
        self._toast_anim.setDuration(HIDE_ANIM_MS)
        self._toast_anim.setEasingCurve(QEasingCurve.Type.InCubic)
        self._toast_anim.setStartValue(start_op)
        self._toast_anim.setEndValue(0.0)
        self._toast_anim.start()

    def _on_toast_anim_finished(self) -> None:
        self._toast_proxy.hide()
        self._toast_proxy.clear_snapshot()
        if self._toast_target_visible:
            self._toast_label.show()
            self._raise_overlays()
        else:
            self._toast_label.hide()

    def _update_margins(self) -> None:
        m = 0 if (self.isMaximized() or self.is_fullscreen) else RESIZE_MARGIN
        self._root_layout.setContentsMargins(m, m, m, m)

    def _sync_play_button(self) -> None:
        dpr = self.devicePixelRatioF()
        name = "pause" if self._is_playing else "play"
        self._play_btn.setIcon(svg_icon(name, COLOR_DEFAULT, 24, dpr))
        self._play_btn.setToolTip("Pause (Space)" if self._is_playing else "Play (Space)")

    def _sync_fullscreen_button(self) -> None:
        dpr = self.devicePixelRatioF()
        if self.is_fullscreen:
            self._fs_btn.setIcon(svg_icon("exit-fullscreen", COLOR_DEFAULT, 18, dpr))
            self._fs_btn.setToolTip("Exit fullscreen (F11)")
        else:
            self._fs_btn.setIcon(svg_icon("fullscreen", COLOR_DEFAULT, 18, dpr))
            self._fs_btn.setToolTip("Fullscreen (F11)")

    def _sync_maximize_button(self) -> None:
        dpr = self.devicePixelRatioF()
        if self.isMaximized():
            self._max_btn.setIcon(svg_icon("restore", COLOR_DEFAULT, 16, dpr))
            self._max_btn.setToolTip("Restore")
        else:
            self._max_btn.setIcon(svg_icon("maximize", COLOR_DEFAULT, 16, dpr))
            self._max_btn.setToolTip("Maximize")

    def _sync_panel_buttons(self) -> None:
        dpr = self.devicePixelRatioF()
        self._tracks_btn.setIcon(
            svg_icon("tracks", COLOR_ACTIVE if self._tracks_open else COLOR_DEFAULT, 18, dpr)
        )
        self._picture_btn.setIcon(
            svg_icon("picture", COLOR_ACTIVE if self._picture_open else COLOR_DEFAULT, 18, dpr)
        )
        self._queue_btn.setIcon(
            svg_icon("queue", COLOR_ACTIVE if self._queue_open else COLOR_DEFAULT, 18, dpr)
        )
        self._shortcuts_btn.setIcon(
            svg_icon("keyboard", COLOR_ACTIVE if self._shortcuts_open else COLOR_DEFAULT, 18, dpr)
        )

    def _sync_picture_visibility(self) -> None:
        is_video = self._has_media and self._media_kind == "video"
        self._picture_btn.setVisible(is_video)
        self._picture_btn.setEnabled(is_video)
        if not is_video and self._picture_open:
            self._close_picture_panel()

    def _toggle_maximize(self) -> None:
        if self.is_fullscreen:
            return
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def _hide_bars_instantly(self) -> None:
        self._anim_group.stop()
        self._hide_timer.stop()
        self._bars_target_visible = False
        self._title_proxy.hide()
        self._controls_proxy.hide()
        self._title_proxy.clear_snapshot()
        self._controls_proxy.clear_snapshot()
        self._title_bar.hide()
        self._controls_bar.hide()
        self._cursor_hidden = False
        self._stage.unsetCursor()
        self._video_frame.unsetCursor()
        self.unsetCursor()

    def _hide_queue_panel_instantly(self) -> None:
        self._queue_anim_group.stop()
        self._queue_open = False
        self._sync_panel_buttons()
        self._queue_proxy.hide()
        self._queue_proxy.clear_snapshot()
        self._queue_panel.hide()

    def _hide_tracks_panel_instantly(self) -> None:
        self._tracks_anim_group.stop()
        self._tracks_open = False
        self._sync_panel_buttons()
        self._tracks_proxy.hide()
        self._tracks_proxy.clear_snapshot()
        self._tracks_panel.hide()

    def _hide_picture_panel_instantly(self) -> None:
        self._picture_anim_group.stop()
        self._picture_open = False
        self._sync_panel_buttons()
        self._picture_proxy.hide()
        self._picture_proxy.clear_snapshot()
        self._picture_panel.hide()

    def _clear_style_focus(self) -> None:
        fw = QApplication.focusWidget()
        if fw is not None and self._is_inside(self._style_panel, fw):
            fw.clearFocus()

    def _hide_style_panel_instantly(self) -> None:
        self._clear_style_focus()
        self._style_anim_group.stop()
        self._style_open = False
        self._style_proxy.hide()
        self._style_proxy.clear_snapshot()
        self._style_panel.hide()

    def _hide_shortcuts_panel_instantly(self) -> None:
        self._shortcuts_anim_group.stop()
        self._shortcuts_open = False
        self._sync_panel_buttons()
        self._shortcuts_proxy.hide()
        self._shortcuts_proxy.clear_snapshot()
        self._shortcuts_panel.hide()

    def _on_escape(self) -> None:
        if self._style_open:
            self._close_style_panel()
        elif self._tracks_open:
            self._close_tracks_panel()
        elif self._picture_open:
            self._close_picture_panel()
        elif self._shortcuts_open:
            self._close_shortcuts_panel()
        elif self._queue_open:
            self._close_queue_panel()
        elif self.is_fullscreen:
            self.toggle_fullscreen()

    def _finish_fullscreen_transition(self) -> None:
        if not self._transitioning:
            return
        self._fs_fallback_timer.stop()
        self._pending_fullscreen_target = None
        self._transitioning = False
        self.is_fullscreen = self.isFullScreen()
        self._sync_fullscreen_button()
        self._update_margins()
        self._position_bars()
        self._fs_reveal_timer.start()

    def toggle_fullscreen(self) -> None:
        if self._transitioning:
            return
        # Set _transitioning first so synchronous Leave events on hide cannot re-show bars.
        self._transitioning = True
        self._fs_reveal_timer.stop()
        self._fs_fallback_timer.stop()
        self._hide_bars_instantly()
        self._hide_queue_panel_instantly()
        self._hide_tracks_panel_instantly()
        self._hide_picture_panel_instantly()
        self._hide_style_panel_instantly()
        self._hide_shortcuts_panel_instantly()

        entering = not self.is_fullscreen
        self._pending_fullscreen_target = entering

        if entering:
            self._root_layout.setContentsMargins(0, 0, 0, 0)
            self.showFullScreen()
        else:
            self.showNormal()

        self._fs_fallback_timer.start()

    def _toggle_fullscreen(self) -> None:
        self.toggle_fullscreen()

    def _resize_edges_at(self, global_pos: QPoint) -> Qt.Edge:
        if self.isMaximized() or self.is_fullscreen:
            return Qt.Edge(0)
        pos = self.mapFromGlobal(global_pos)
        if not self.rect().contains(pos):
            return Qt.Edge(0)

        edges = Qt.Edge(0)
        if pos.x() < RESIZE_MARGIN:
            edges |= Qt.Edge.LeftEdge
        elif pos.x() >= self.width() - RESIZE_MARGIN:
            edges |= Qt.Edge.RightEdge
        if pos.y() < RESIZE_MARGIN:
            edges |= Qt.Edge.TopEdge
        elif pos.y() >= self.height() - RESIZE_MARGIN:
            edges |= Qt.Edge.BottomEdge
        return edges

    @staticmethod
    def _cursor_for_edges(edges: Qt.Edge) -> Qt.CursorShape:
        if edges in (
            Qt.Edge.LeftEdge | Qt.Edge.TopEdge,
            Qt.Edge.RightEdge | Qt.Edge.BottomEdge,
        ):
            return Qt.CursorShape.SizeFDiagCursor
        if edges in (
            Qt.Edge.RightEdge | Qt.Edge.TopEdge,
            Qt.Edge.LeftEdge | Qt.Edge.BottomEdge,
        ):
            return Qt.CursorShape.SizeBDiagCursor
        if edges & (Qt.Edge.LeftEdge | Qt.Edge.RightEdge):
            return Qt.CursorShape.SizeHorCursor
        return Qt.CursorShape.SizeVerCursor

    def _apply_manual_resize(self, global_pos: QPoint) -> None:
        dx = global_pos.x() - self._drag_start_pos.x()
        dy = global_pos.y() - self._drag_start_pos.y()

        x = self._drag_start_geom.x()
        y = self._drag_start_geom.y()
        w = self._drag_start_geom.width()
        h = self._drag_start_geom.height()

        if self._drag_edges & Qt.Edge.LeftEdge:
            new_w = max(MIN_WIDTH, w - dx)
            x += w - new_w
            w = new_w
        elif self._drag_edges & Qt.Edge.RightEdge:
            w = max(MIN_WIDTH, w + dx)

        if self._drag_edges & Qt.Edge.TopEdge:
            new_h = max(MIN_HEIGHT, h - dy)
            y += h - new_h
            h = new_h
        elif self._drag_edges & Qt.Edge.BottomEdge:
            h = max(MIN_HEIGHT, h + dy)

        self.setGeometry(x, y, w, h)

    def _is_mouse_over_bars(self) -> bool:
        gpos = QCursor.pos()
        for bar in (self._title_bar, self._controls_bar):
            if bar.isVisible() and bar.rect().contains(bar.mapFromGlobal(gpos)):
                return True
        return False

    def _can_autohide(self) -> bool:
        return (
            self._has_media
            and self._media_kind == "video"
            and self._is_playing
            and not self._is_seeking
            and not self._is_adjusting_volume
            and not self._dialog_open
            and not self._open_menu_open
            and not self._queue_open
            and not self._tracks_open
            and not self._picture_open
            and not self._style_open
            and not self._shortcuts_open
            and self._drag_mode is None
            and not self._is_mouse_over_bars()
        )

    def _update_autohide(self) -> None:
        if self._transitioning or self._fs_reveal_timer.isActive():
            return
        if not self._can_autohide():
            if not self._bars_target_visible or self._cursor_hidden:
                self._show_controls()
            else:
                self._hide_timer.stop()
        elif self._bars_target_visible and not self._hide_timer.isActive():
            self._hide_timer.start()

    def _show_controls(self) -> None:
        if self._transitioning or self._fs_reveal_timer.isActive():
            return
        if self._cursor_hidden:
            self._cursor_hidden = False
            self._stage.unsetCursor()
            self._video_frame.unsetCursor()
            self.unsetCursor()

        if not self._bars_target_visible:
            self._animate_show()

        if self._can_autohide():
            self._hide_timer.start()
        else:
            self._hide_timer.stop()

    def _animate_show(self) -> None:
        self._bars_target_visible = True
        title_rest, title_hidden, controls_rest, controls_hidden, vw, th, ch = self._bar_positions()
        self._title_bar.resize(vw, th)
        self._controls_bar.resize(vw, ch)

        anim_running = self._anim_group.state() == QAbstractAnimation.State.Running
        self._anim_group.stop()

        if anim_running and self._title_proxy.isVisible() and self._controls_proxy.isVisible():
            title_start_op = self._title_proxy.get_opacity()
            controls_start_op = self._controls_proxy.get_opacity()
            title_start_pos = self._title_proxy.pos()
            controls_start_pos = self._controls_proxy.pos()
        else:
            title_start_op = 0.0
            controls_start_op = 0.0
            title_start_pos = title_hidden
            controls_start_pos = controls_hidden

        self._title_proxy.set_snapshot(self._grab_snapshot(self._title_bar), self._title_bar.size())
        self._controls_proxy.set_snapshot(self._grab_snapshot(self._controls_bar), self._controls_bar.size())
        self._title_bar.hide()
        self._controls_bar.hide()
        self._title_proxy.set_opacity(title_start_op)
        self._controls_proxy.set_opacity(controls_start_op)
        self._title_proxy.move(title_start_pos)
        self._controls_proxy.move(controls_start_pos)
        self._title_proxy.show()
        self._controls_proxy.show()
        self._raise_overlays()

        for anim, start_val, end_val in (
            (self._title_opacity_anim, title_start_op, 1.0),
            (self._controls_opacity_anim, controls_start_op, 1.0),
            (self._title_pos_anim, title_start_pos, title_rest),
            (self._controls_pos_anim, controls_start_pos, controls_rest),
        ):
            anim.setDuration(SHOW_ANIM_MS)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.setStartValue(start_val)
            anim.setEndValue(end_val)

        self._anim_group.start()

    def _animate_hide(self) -> None:
        if not self._can_autohide() or not self._bars_target_visible:
            return
        self._bars_target_visible = False
        _tr, title_hidden, _cr, controls_hidden, _vw, _th, _ch = self._bar_positions()
        anim_running = self._anim_group.state() == QAbstractAnimation.State.Running
        self._anim_group.stop()

        if anim_running and self._title_proxy.isVisible() and self._controls_proxy.isVisible():
            title_start_op = self._title_proxy.get_opacity()
            controls_start_op = self._controls_proxy.get_opacity()
            title_start_pos = self._title_proxy.pos()
            controls_start_pos = self._controls_proxy.pos()
        else:
            title_start_op = 1.0
            controls_start_op = 1.0
            title_start_pos = self._title_bar.pos()
            controls_start_pos = self._controls_bar.pos()
            self._title_proxy.set_snapshot(self._grab_snapshot(self._title_bar), self._title_bar.size())
            self._controls_proxy.set_snapshot(self._grab_snapshot(self._controls_bar), self._controls_bar.size())

        self._title_bar.hide()
        self._controls_bar.hide()
        self._title_proxy.set_opacity(title_start_op)
        self._controls_proxy.set_opacity(controls_start_op)
        self._title_proxy.move(title_start_pos)
        self._controls_proxy.move(controls_start_pos)
        self._title_proxy.show()
        self._controls_proxy.show()
        self._raise_overlays()

        for anim, start_val, end_val in (
            (self._title_opacity_anim, title_start_op, 0.0),
            (self._controls_opacity_anim, controls_start_op, 0.0),
            (self._title_pos_anim, title_start_pos, title_hidden),
            (self._controls_pos_anim, controls_start_pos, controls_hidden),
        ):
            anim.setDuration(HIDE_ANIM_MS)
            anim.setEasingCurve(QEasingCurve.Type.InCubic)
            anim.setStartValue(start_val)
            anim.setEndValue(end_val)

        self._anim_group.start()

    def _on_anim_finished(self) -> None:
        self._title_proxy.hide()
        self._controls_proxy.hide()
        self._title_proxy.clear_snapshot()
        self._controls_proxy.clear_snapshot()
        if self._bars_target_visible:
            title_rest, _th, controls_rest, _ch, vw, th, ch = self._bar_positions()
            self._title_bar.resize(vw, th)
            self._controls_bar.resize(vw, ch)
            self._title_bar.move(title_rest)
            self._controls_bar.move(controls_rest)
            self._title_bar.show()
            self._controls_bar.show()
            self._raise_overlays()
            self._flush_pending_position_ui()
            return
        if self._dialog_open:
            return
        self._title_bar.hide()
        self._controls_bar.hide()
        self._cursor_hidden = True
        self.setCursor(Qt.CursorShape.BlankCursor)
        self._stage.setCursor(Qt.CursorShape.BlankCursor)
        self._video_frame.setCursor(Qt.CursorShape.BlankCursor)
        self._flush_pending_position_ui()

    def _is_queue_available(self) -> bool:
        return self._queue_len >= 2

    def _update_queue_button(self) -> None:
        available = self._is_queue_available()
        self._queue_btn.setVisible(available)
        self._queue_btn.setEnabled(available)
        if not available and self._queue_open:
            self._close_queue_panel()

    def _toggle_queue_panel(self) -> None:
        if not self._is_queue_available():
            if self._queue_open:
                self._close_queue_panel()
            return
        if self._queue_open:
            self._close_queue_panel()
        else:
            self._open_queue_panel()

    def _open_queue_panel(self) -> None:
        if self._queue_open or not self._is_queue_available():
            return
        if self._tracks_open:
            self._close_tracks_panel()
        if self._picture_open:
            self._close_picture_panel()
        if self._style_open:
            self._close_style_panel()
        if self._shortcuts_open:
            self._close_shortcuts_panel()
        self._queue_open = True
        self._sync_panel_buttons()
        self._show_controls()
        self._update_autohide()

        queue_rest, queue_hidden, pw, ph = self._queue_panel_positions()
        self._queue_panel.resize(pw, ph)
        anim_running = self._queue_anim_group.state() == QAbstractAnimation.State.Running
        self._queue_anim_group.stop()

        if anim_running and self._queue_proxy.isVisible():
            start_op = self._queue_proxy.get_opacity()
            start_pos = self._queue_proxy.pos()
        else:
            start_op = 0.0
            start_pos = queue_hidden

        self._queue_proxy.set_snapshot(self._grab_snapshot(self._queue_panel), self._queue_panel.size())
        self._queue_panel.hide()
        self._queue_proxy.set_opacity(start_op)
        self._queue_proxy.move(start_pos)
        self._queue_proxy.show()
        self._raise_overlays()

        for anim, start_val, end_val in (
            (self._queue_opacity_anim, start_op, 1.0),
            (self._queue_pos_anim, start_pos, queue_rest),
        ):
            anim.setDuration(SHOW_ANIM_MS)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.setStartValue(start_val)
            anim.setEndValue(end_val)

        self._queue_anim_group.start()

    def _close_queue_panel(self) -> None:
        if not self._queue_open:
            return
        self._queue_open = False
        self._sync_panel_buttons()
        _rest, queue_hidden, _pw, _ph = self._queue_panel_positions()
        anim_running = self._queue_anim_group.state() == QAbstractAnimation.State.Running
        self._queue_anim_group.stop()

        if anim_running and self._queue_proxy.isVisible():
            start_op = self._queue_proxy.get_opacity()
            start_pos = self._queue_proxy.pos()
            if self._queue_proxy.size() != self._queue_panel.size():
                self._queue_proxy.set_snapshot(self._grab_snapshot(self._queue_panel), self._queue_panel.size())
        else:
            start_op = 1.0
            start_pos = self._queue_panel.pos()
            self._queue_proxy.set_snapshot(self._grab_snapshot(self._queue_panel), self._queue_panel.size())

        self._queue_panel.hide()
        self._queue_proxy.set_opacity(start_op)
        self._queue_proxy.move(start_pos)
        self._queue_proxy.show()
        self._raise_overlays()

        for anim, start_val, end_val in (
            (self._queue_opacity_anim, start_op, 0.0),
            (self._queue_pos_anim, start_pos, queue_hidden),
        ):
            anim.setDuration(HIDE_ANIM_MS)
            anim.setEasingCurve(QEasingCurve.Type.InCubic)
            anim.setStartValue(start_val)
            anim.setEndValue(end_val)

        self._queue_anim_group.start()
        self._update_autohide()

    def _on_queue_anim_finished(self) -> None:
        self._queue_proxy.hide()
        self._queue_proxy.clear_snapshot()
        if self._queue_open:
            queue_rest, _hidden, pw, ph = self._queue_panel_positions()
            self._queue_panel.resize(pw, ph)
            self._queue_panel.move(queue_rest)
            self._queue_panel.show()
            self._raise_overlays()
        else:
            self._queue_panel.hide()
        self._flush_pending_position_ui()

    def _sync_tracks_panel(self) -> None:
        self._tracks_panel.rebuild(
            self._engine.get_tracks(),
            self._media_kind,
            self._has_media,
            self._engine.get_speed(),
            self._engine.get_sub_delay(),
        )
        self._position_tracks_panel()

    def _toggle_tracks_panel(self) -> None:
        if self._tracks_open:
            self._close_tracks_panel()
        else:
            self._open_tracks_panel()

    def _open_tracks_panel(self) -> None:
        if self._tracks_open:
            return
        if self._queue_open:
            self._close_queue_panel()
        if self._picture_open:
            self._close_picture_panel()
        if self._style_open:
            self._close_style_panel()
        if self._shortcuts_open:
            self._close_shortcuts_panel()
        self._tracks_open = True
        self._sync_panel_buttons()
        self._show_controls()
        self._update_autohide()

        self._sync_tracks_panel()
        tracks_rest, tracks_hidden, pw, ph = self._tracks_panel_positions()
        self._tracks_panel.resize(pw, ph)
        anim_running = self._tracks_anim_group.state() == QAbstractAnimation.State.Running
        self._tracks_anim_group.stop()

        if anim_running and self._tracks_proxy.isVisible():
            start_op = self._tracks_proxy.get_opacity()
            start_pos = self._tracks_proxy.pos()
        else:
            start_op = 0.0
            start_pos = tracks_hidden

        self._tracks_proxy.set_snapshot(self._grab_snapshot(self._tracks_panel), self._tracks_panel.size())
        self._tracks_panel.hide()
        self._tracks_proxy.set_opacity(start_op)
        self._tracks_proxy.move(start_pos)
        self._tracks_proxy.show()
        self._raise_overlays()

        for anim, start_val, end_val in (
            (self._tracks_opacity_anim, start_op, 1.0),
            (self._tracks_pos_anim, start_pos, tracks_rest),
        ):
            anim.setDuration(SHOW_ANIM_MS)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.setStartValue(start_val)
            anim.setEndValue(end_val)

        self._tracks_anim_group.start()

    def _close_tracks_panel(self) -> None:
        if not self._tracks_open:
            return
        self._tracks_open = False
        self._sync_panel_buttons()
        _rest, tracks_hidden, _pw, _ph = self._tracks_panel_positions()
        anim_running = self._tracks_anim_group.state() == QAbstractAnimation.State.Running
        self._tracks_anim_group.stop()

        if anim_running and self._tracks_proxy.isVisible():
            start_op = self._tracks_proxy.get_opacity()
            start_pos = self._tracks_proxy.pos()
            if self._tracks_proxy.size() != self._tracks_panel.size():
                self._tracks_proxy.set_snapshot(self._grab_snapshot(self._tracks_panel), self._tracks_panel.size())
        else:
            start_op = 1.0
            start_pos = self._tracks_panel.pos()
            self._tracks_proxy.set_snapshot(self._grab_snapshot(self._tracks_panel), self._tracks_panel.size())

        self._tracks_panel.hide()
        self._tracks_proxy.set_opacity(start_op)
        self._tracks_proxy.move(start_pos)
        self._tracks_proxy.show()
        self._raise_overlays()

        for anim, start_val, end_val in (
            (self._tracks_opacity_anim, start_op, 0.0),
            (self._tracks_pos_anim, start_pos, tracks_hidden),
        ):
            anim.setDuration(HIDE_ANIM_MS)
            anim.setEasingCurve(QEasingCurve.Type.InCubic)
            anim.setStartValue(start_val)
            anim.setEndValue(end_val)

        self._tracks_anim_group.start()
        self._update_autohide()

    def _on_tracks_anim_finished(self) -> None:
        self._tracks_proxy.hide()
        self._tracks_proxy.clear_snapshot()
        if self._tracks_open:
            tracks_rest, _hidden, pw, ph = self._tracks_panel_positions()
            self._tracks_panel.resize(pw, ph)
            self._tracks_panel.move(tracks_rest)
            self._tracks_panel.show()
            self._raise_overlays()
        else:
            self._tracks_panel.hide()
        self._flush_pending_position_ui()

    def _toggle_picture_panel(self) -> None:
        if self._picture_open:
            self._close_picture_panel()
        elif self._has_media and self._media_kind == "video":
            self._open_picture_panel()

    def _open_picture_panel(self) -> None:
        if self._picture_open or not (self._has_media and self._media_kind == "video"):
            return
        if self._queue_open:
            self._close_queue_panel()
        if self._tracks_open:
            self._close_tracks_panel()
        if self._style_open:
            self._close_style_panel()
        if self._shortcuts_open:
            self._close_shortcuts_panel()
        self._picture_open = True
        self._sync_panel_buttons()
        self._show_controls()
        self._update_autohide()

        self._picture_panel.set_picture(self._engine.get_picture())
        pic_rest, pic_hidden, pw, ph = self._picture_panel_positions()
        self._picture_panel.resize(pw, ph)
        anim_running = self._picture_anim_group.state() == QAbstractAnimation.State.Running
        self._picture_anim_group.stop()

        if anim_running and self._picture_proxy.isVisible():
            start_op = self._picture_proxy.get_opacity()
            start_pos = self._picture_proxy.pos()
        else:
            start_op = 0.0
            start_pos = pic_hidden

        self._picture_proxy.set_snapshot(self._grab_snapshot(self._picture_panel), self._picture_panel.size())
        self._picture_panel.hide()
        self._picture_proxy.set_opacity(start_op)
        self._picture_proxy.move(start_pos)
        self._picture_proxy.show()
        self._raise_overlays()

        for anim, start_val, end_val in (
            (self._picture_opacity_anim, start_op, 1.0),
            (self._picture_pos_anim, start_pos, pic_rest),
        ):
            anim.setDuration(SHOW_ANIM_MS)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.setStartValue(start_val)
            anim.setEndValue(end_val)

        self._picture_anim_group.start()

    def _close_picture_panel(self) -> None:
        if not self._picture_open:
            return
        self._picture_open = False
        self._sync_panel_buttons()
        _rest, pic_hidden, _pw, _ph = self._picture_panel_positions()
        anim_running = self._picture_anim_group.state() == QAbstractAnimation.State.Running
        self._picture_anim_group.stop()

        if anim_running and self._picture_proxy.isVisible():
            start_op = self._picture_proxy.get_opacity()
            start_pos = self._picture_proxy.pos()
            if self._picture_proxy.size() != self._picture_panel.size():
                self._picture_proxy.set_snapshot(self._grab_snapshot(self._picture_panel), self._picture_panel.size())
        else:
            start_op = 1.0
            start_pos = self._picture_panel.pos()
            self._picture_proxy.set_snapshot(self._grab_snapshot(self._picture_panel), self._picture_panel.size())

        self._picture_panel.hide()
        self._picture_proxy.set_opacity(start_op)
        self._picture_proxy.move(start_pos)
        self._picture_proxy.show()
        self._raise_overlays()

        for anim, start_val, end_val in (
            (self._picture_opacity_anim, start_op, 0.0),
            (self._picture_pos_anim, start_pos, pic_hidden),
        ):
            anim.setDuration(HIDE_ANIM_MS)
            anim.setEasingCurve(QEasingCurve.Type.InCubic)
            anim.setStartValue(start_val)
            anim.setEndValue(end_val)

        self._picture_anim_group.start()
        self._update_autohide()

    def _on_picture_anim_finished(self) -> None:
        self._picture_proxy.hide()
        self._picture_proxy.clear_snapshot()
        if self._picture_open:
            pic_rest, _hidden, pw, ph = self._picture_panel_positions()
            self._picture_panel.resize(pw, ph)
            self._picture_panel.move(pic_rest)
            self._picture_panel.show()
            self._raise_overlays()
        else:
            self._picture_panel.hide()
        self._flush_pending_position_ui()

    def _toggle_style_panel(self) -> None:
        if self._style_open:
            self._close_style_panel()
        else:
            self._open_style_panel()

    def _open_style_panel(self) -> None:
        if self._style_open:
            return
        if self._queue_open:
            self._close_queue_panel()
        if self._tracks_open:
            self._close_tracks_panel()
        if self._picture_open:
            self._close_picture_panel()
        if self._shortcuts_open:
            self._close_shortcuts_panel()
        self._style_open = True
        self._sync_panel_buttons()
        self._show_controls()
        self._update_autohide()

        self._style_panel.ensure_fonts_loaded()
        self._style_panel.set_presets(self._engine.get_sub_presets())
        self._style_panel.set_sub_style(self._engine.get_sub_style())
        self._style_panel.set_sub_auto(self._engine.get_sub_auto())
        style_rest, style_hidden, pw, ph = self._style_panel_positions()
        self._style_panel.resize(pw, ph)
        anim_running = self._style_anim_group.state() == QAbstractAnimation.State.Running
        self._style_anim_group.stop()

        if anim_running and self._style_proxy.isVisible():
            start_op = self._style_proxy.get_opacity()
            start_pos = self._style_proxy.pos()
        else:
            start_op = 0.0
            start_pos = style_hidden

        self._style_proxy.set_snapshot(self._grab_snapshot(self._style_panel), self._style_panel.size())
        self._style_panel.hide()
        self._style_proxy.set_opacity(start_op)
        self._style_proxy.move(start_pos)
        self._style_proxy.show()
        self._raise_overlays()

        for anim, start_val, end_val in (
            (self._style_opacity_anim, start_op, 1.0),
            (self._style_pos_anim, start_pos, style_rest),
        ):
            anim.setDuration(SHOW_ANIM_MS)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.setStartValue(start_val)
            anim.setEndValue(end_val)

        self._style_anim_group.start()

    def _close_style_panel(self) -> None:
        if not self._style_open:
            return
        self._clear_style_focus()
        self._style_open = False
        self._sync_panel_buttons()
        _rest, style_hidden, _pw, _ph = self._style_panel_positions()
        anim_running = self._style_anim_group.state() == QAbstractAnimation.State.Running
        self._style_anim_group.stop()

        if anim_running and self._style_proxy.isVisible():
            start_op = self._style_proxy.get_opacity()
            start_pos = self._style_proxy.pos()
            if self._style_proxy.size() != self._style_panel.size():
                self._style_proxy.set_snapshot(self._grab_snapshot(self._style_panel), self._style_panel.size())
        else:
            start_op = 1.0
            start_pos = self._style_panel.pos()
            self._style_proxy.set_snapshot(self._grab_snapshot(self._style_panel), self._style_panel.size())

        self._style_panel.hide()
        self._style_proxy.set_opacity(start_op)
        self._style_proxy.move(start_pos)
        self._style_proxy.show()
        self._raise_overlays()

        for anim, start_val, end_val in (
            (self._style_opacity_anim, start_op, 0.0),
            (self._style_pos_anim, start_pos, style_hidden),
        ):
            anim.setDuration(HIDE_ANIM_MS)
            anim.setEasingCurve(QEasingCurve.Type.InCubic)
            anim.setStartValue(start_val)
            anim.setEndValue(end_val)

        self._style_anim_group.start()
        self._update_autohide()

    def _on_style_anim_finished(self) -> None:
        self._style_proxy.hide()
        self._style_proxy.clear_snapshot()
        if self._style_open:
            style_rest, _hidden, pw, ph = self._style_panel_positions()
            self._style_panel.resize(pw, ph)
            self._style_panel.move(style_rest)
            self._style_panel.show()
            self._raise_overlays()
        else:
            self._style_panel.hide()
        self._flush_pending_position_ui()

    def _toggle_shortcuts_panel(self) -> None:
        if self._shortcuts_open:
            self._close_shortcuts_panel()
        else:
            self._open_shortcuts_panel()

    def _open_shortcuts_panel(self) -> None:
        if self._shortcuts_open:
            return
        if self._queue_open:
            self._close_queue_panel()
        if self._tracks_open:
            self._close_tracks_panel()
        if self._picture_open:
            self._close_picture_panel()
        if self._style_open:
            self._close_style_panel()
        self._shortcuts_open = True
        self._sync_panel_buttons()
        self._show_controls()
        self._update_autohide()

        sc_rest, sc_hidden, pw, ph = self._shortcuts_panel_positions()
        self._shortcuts_panel.resize(pw, ph)
        anim_running = self._shortcuts_anim_group.state() == QAbstractAnimation.State.Running
        self._shortcuts_anim_group.stop()

        if anim_running and self._shortcuts_proxy.isVisible():
            start_op = self._shortcuts_proxy.get_opacity()
            start_pos = self._shortcuts_proxy.pos()
        else:
            start_op = 0.0
            start_pos = sc_hidden

        self._shortcuts_proxy.set_snapshot(
            self._grab_snapshot(self._shortcuts_panel), self._shortcuts_panel.size()
        )
        self._shortcuts_panel.hide()
        self._shortcuts_proxy.set_opacity(start_op)
        self._shortcuts_proxy.move(start_pos)
        self._shortcuts_proxy.show()
        self._raise_overlays()

        for anim, start_val, end_val in (
            (self._shortcuts_opacity_anim, start_op, 1.0),
            (self._shortcuts_pos_anim, start_pos, sc_rest),
        ):
            anim.setDuration(SHOW_ANIM_MS)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.setStartValue(start_val)
            anim.setEndValue(end_val)

        self._shortcuts_anim_group.start()

    def _close_shortcuts_panel(self) -> None:
        if not self._shortcuts_open:
            return
        self._shortcuts_open = False
        self._sync_panel_buttons()
        _rest, sc_hidden, _pw, _ph = self._shortcuts_panel_positions()
        anim_running = self._shortcuts_anim_group.state() == QAbstractAnimation.State.Running
        self._shortcuts_anim_group.stop()

        if anim_running and self._shortcuts_proxy.isVisible():
            start_op = self._shortcuts_proxy.get_opacity()
            start_pos = self._shortcuts_proxy.pos()
            if self._shortcuts_proxy.size() != self._shortcuts_panel.size():
                self._shortcuts_proxy.set_snapshot(
                    self._grab_snapshot(self._shortcuts_panel), self._shortcuts_panel.size()
                )
        else:
            start_op = 1.0
            start_pos = self._shortcuts_panel.pos()
            self._shortcuts_proxy.set_snapshot(
                self._grab_snapshot(self._shortcuts_panel), self._shortcuts_panel.size()
            )

        self._shortcuts_panel.hide()
        self._shortcuts_proxy.set_opacity(start_op)
        self._shortcuts_proxy.move(start_pos)
        self._shortcuts_proxy.show()
        self._raise_overlays()

        for anim, start_val, end_val in (
            (self._shortcuts_opacity_anim, start_op, 0.0),
            (self._shortcuts_pos_anim, start_pos, sc_hidden),
        ):
            anim.setDuration(HIDE_ANIM_MS)
            anim.setEasingCurve(QEasingCurve.Type.InCubic)
            anim.setStartValue(start_val)
            anim.setEndValue(end_val)

        self._shortcuts_anim_group.start()
        self._update_autohide()

    def _on_shortcuts_anim_finished(self) -> None:
        self._shortcuts_proxy.hide()
        self._shortcuts_proxy.clear_snapshot()
        if self._shortcuts_open:
            sc_rest, _hidden, pw, ph = self._shortcuts_panel_positions()
            self._shortcuts_panel.resize(pw, ph)
            self._shortcuts_panel.move(sc_rest)
            self._shortcuts_panel.show()
            self._raise_overlays()
        else:
            self._shortcuts_panel.hide()
        self._flush_pending_position_ui()

    def _pick_sub_color(self, key: str, current_hex: str) -> None:
        if self._dialog_open:
            return
        dlg = QColorDialog(QColor(current_hex), self)
        dlg.setOption(QColorDialog.ColorDialogOption.DontUseNativeDialog, True)
        dlg.setStyleSheet(DARK_COLOR_DIALOG_QSS)
        dlg.setWindowTitle("Pick Subtitle Color")
        dlg.setModal(True)

        self._dialog_open = True
        self._active_dialog = dlg
        self._reset_drag_state()
        self._video_frame.set_redraw_paused(True)
        self._show_controls()

        def on_finished(result: int) -> None:
            chosen = dlg.currentColor() if result == QDialog.DialogCode.Accepted else None
            if self._active_dialog is dlg:
                self._active_dialog = None
            self._dialog_open = False
            self._video_frame.set_redraw_paused(False)
            self._show_controls()
            dlg.deleteLater()
            if chosen is not None and chosen.isValid():
                self._engine.set_sub_style_value(key, chosen.name().lower())

        dlg.finished.connect(on_finished)
        dlg.open()

    @staticmethod
    def _dialog_sidebar_urls(existing: list[QUrl]) -> list[QUrl]:
        urls: list[QUrl] = list(existing)
        seen: set[str] = {u.toLocalFile() for u in urls if u.isLocalFile()}
        user = os.environ.get("USER") or Path.home().name
        candidates: list[Path] = []
        for mount_root in (Path(f"/media/{user}"), Path(f"/run/media/{user}")):
            if mount_root.exists() and mount_root.is_dir():
                candidates.append(mount_root)
                try:
                    for child in sorted(mount_root.iterdir(), key=lambda p: _natural_sort_key(p.name)):
                        if child.is_dir():
                            candidates.append(child)
                except OSError:
                    pass
        candidates.extend([Path("/mnt"), Path("/")])
        for path in candidates:
            if path.exists():
                path_str = str(path)
                if path_str not in seen:
                    seen.add(path_str)
                    urls.append(QUrl.fromLocalFile(path_str))
        return urls

    def _valid_last_folder(self) -> str:
        folder = self._settings.get_last_folder()
        if folder and Path(folder).is_dir():
            return folder
        return ""

    def _pick_files(
        self,
        title: str,
        directory: str,
        file_filter: str,
        *,
        multiple: bool = False,
        folder: bool = False,
        mixed: bool = False,
        show_subfolders: bool = False,
        on_selected=None,
    ) -> None:
        if self._dialog_open:
            return
        dlg = QFileDialog(self, title, directory, file_filter)
        # Qt's own dialog avoids slow GTK3/portal blocking on X11 and respects the dark QSS.
        dlg.setOption(QFileDialog.Option.DontUseNativeDialog, True)
        dlg.setModal(True)
        if folder:
            dlg.setFileMode(QFileDialog.FileMode.Directory)
            dlg.setOption(QFileDialog.Option.ShowDirsOnly, True)
        elif mixed or multiple:
            dlg.setFileMode(QFileDialog.FileMode.ExistingFiles)
        else:
            dlg.setFileMode(QFileDialog.FileMode.ExistingFile)

        if mixed:
            # Allow Ctrl/Shift selection of any mix of files and folders in both views.
            for view in (
                dlg.findChild(QListView, "listView"),
                dlg.findChild(QTreeView, "treeView"),
            ):
                if view is not None:
                    view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)

        dlg.setSidebarUrls(self._dialog_sidebar_urls(dlg.sidebarUrls()))
        # Prevent long filter strings in QComboBox from stretching the dialog across the screen.
        for combo in dlg.findChildren(QComboBox):
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(20)

        subfolder_cb: QCheckBox | None = None
        if show_subfolders:
            subfolder_cb = QCheckBox("Include subfolders", dlg)
            subfolder_cb.setChecked(self._settings.get_include_subfolders())
            subfolder_cb.toggled.connect(self._settings.set_include_subfolders)
            layout = dlg.layout()
            if isinstance(layout, QGridLayout):
                layout.addWidget(
                    subfolder_cb,
                    layout.rowCount(),
                    0,
                    1,
                    layout.columnCount(),
                    Qt.AlignmentFlag.AlignLeft,
                )

        accepted_paths: list[str] = []
        accept_shift = False

        if mixed:
            list_view = dlg.findChild(QListView, "listView")
            tree_view = dlg.findChild(QTreeView, "treeView")
            sel_model = (
                list_view.selectionModel()
                if list_view is not None
                else (tree_view.selectionModel() if tree_view is not None else None)
            )
            file_edit = dlg.findChild(QLineEdit, "fileNameEdit")
            button_box = dlg.findChild(QDialogButtonBox)
            open_btn = None
            if button_box is not None:
                open_btn = button_box.button(QDialogButtonBox.StandardButton.Open)
                if open_btn is None:
                    for btn in button_box.buttons():
                        if button_box.buttonRole(btn) == QDialogButtonBox.ButtonRole.AcceptRole:
                            open_btn = btn
                            break

            user_edited = False

            def on_selection_changed(*_args) -> None:
                nonlocal user_edited
                if file_edit is not None and file_edit.hasFocus():
                    return
                user_edited = False
                # Clear stale filename text when selection becomes empty so Open stays a no-op.
                if file_edit is not None and sel_model is not None and not sel_model.hasSelection():
                    file_edit.clear()

            def on_text_edited(_text: str) -> None:
                nonlocal user_edited
                user_edited = True

            def on_dir_entered(_path: str) -> None:
                nonlocal user_edited
                user_edited = False

            def selected_view_paths() -> list[str]:
                if sel_model is None:
                    return []
                out: list[str] = []
                for idx in sel_model.selectedRows(0):
                    path_str = idx.data(QFileSystemModel.Roles.FilePathRole)
                    if isinstance(path_str, str) and path_str:
                        out.append(path_str)
                return out

            def typed_paths() -> list[str]:
                if file_edit is None:
                    return []
                raw = file_edit.text().strip()
                if not raw:
                    return []
                base = Path(dlg.directory().absolutePath())

                def resolve_one(token: str) -> str | None:
                    expanded = os.path.expanduser(token)
                    candidate = Path(expanded)
                    if not candidate.is_absolute():
                        candidate = base / candidate
                    return str(candidate) if candidate.exists() else None

                unquoted = raw[1:-1] if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"' else raw
                single = resolve_one(unquoted)
                if single is not None:
                    return [single]

                try:
                    parts = shlex.split(raw)
                except ValueError:
                    parts = [raw]
                resolved: list[str] = []
                for part in parts:
                    item = resolve_one(part)
                    if item is not None:
                        resolved.append(item)
                return resolved

            def accept_custom(paths: list[str]) -> None:
                nonlocal accepted_paths, accept_shift
                if not paths:
                    return
                accept_shift = bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier)
                accepted_paths = paths
                # Bypass QFileDialog.accept(), which navigates into folders instead of accepting them.
                dlg.done(QDialog.DialogCode.Accepted)

            def on_open_clicked() -> None:
                paths = selected_view_paths()
                if not paths and user_edited:
                    paths = typed_paths()
                accept_custom(paths)

            def on_return_pressed() -> None:
                paths = typed_paths() if user_edited else (selected_view_paths() or typed_paths())
                accept_custom(paths)

            if sel_model is not None:
                sel_model.selectionChanged.connect(on_selection_changed)
            dlg.directoryEntered.connect(on_dir_entered)
            if file_edit is not None:
                file_edit.textEdited.connect(on_text_edited)
                try:
                    file_edit.returnPressed.disconnect()
                except (RuntimeError, TypeError):
                    pass
                file_edit.returnPressed.connect(on_return_pressed)
            if open_btn is not None:
                try:
                    open_btn.clicked.disconnect()
                except (RuntimeError, TypeError):
                    pass
                open_btn.clicked.connect(on_open_clicked)

        dlg.setMinimumSize(800, 500)
        dlg.setMaximumWidth(1000)
        dlg.resize(900, 600)

        self._dialog_open = True
        self._active_dialog = dlg
        self._reset_drag_state()
        self._video_frame.set_redraw_paused(True)
        self._show_controls()

        def on_accepted() -> None:
            nonlocal accept_shift
            if not accept_shift:
                accept_shift = bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier)

        def on_finished(result: int) -> None:
            if result == QDialog.DialogCode.Accepted:
                files = accepted_paths if accepted_paths else dlg.selectedFiles()
            else:
                files = []
            include_sub = subfolder_cb.isChecked() if subfolder_cb is not None else False
            if self._active_dialog is dlg:
                self._active_dialog = None
            self._dialog_open = False
            self._video_frame.set_redraw_paused(False)
            self._show_controls()
            dlg.deleteLater()
            if files:
                first_path = Path(files[0])
                chosen_dir = first_path if (folder or first_path.is_dir()) else first_path.parent
                if chosen_dir.is_dir():
                    self._settings.set_last_folder(str(chosen_dir))
                if on_selected is not None:
                    if mixed or show_subfolders:
                        on_selected(files, include_sub, accept_shift)
                    else:
                        on_selected(files)

        dlg.accepted.connect(on_accepted)
        dlg.finished.connect(on_finished)
        dlg.open()

    def _open_subtitle_dialog(self) -> None:
        start_dir = ""
        if self._current_path:
            parent = Path(self._current_path).parent
            if parent.is_dir():
                start_dir = str(parent)
        if not start_dir:
            start_dir = self._valid_last_folder()

        def on_selected(paths: list[str]) -> None:
            path = paths[0] if paths else ""
            if path and Path(path).is_file():
                self._engine.add_subtitle(path)

        self._pick_files(
            "Load Subtitle",
            start_dir,
            "Subtitle Files (*.srt *.ass *.ssa *.vtt);;All Files (*)",
            multiple=False,
            folder=False,
            on_selected=on_selected,
        )

    def _engine_toggle_pause(self) -> None:
        self._engine.toggle_pause()

    def _cycle_repeat(self) -> None:
        current = self._engine.get_repeat()
        idx = REPEAT_MODES.index(current) if current in REPEAT_MODES else 0
        next_mode = REPEAT_MODES[(idx + 1) % len(REPEAT_MODES)]
        self._engine.set_repeat(next_mode)
        if self._settings_ready:
            self._settings.set_repeat(next_mode)
        self._sync_repeat_button()
        self._update_nav_buttons()

    def _sync_repeat_button(self) -> None:
        mode = self._engine.get_repeat()
        dpr = self.devicePixelRatioF()
        if mode == "one":
            self._repeat_btn.setIcon(svg_icon("repeat-one", COLOR_ACTIVE, 20, dpr))
            self._repeat_btn.setToolTip("Repeat: One (R)")
        elif mode == "all":
            self._repeat_btn.setIcon(svg_icon("repeat", COLOR_ACTIVE, 20, dpr))
            self._repeat_btn.setToolTip("Repeat: All (R)")
        else:
            self._repeat_btn.setIcon(svg_icon("repeat", COLOR_MUTED, 20, dpr))
            self._repeat_btn.setToolTip("Repeat: Off (R)")
        self._repeat_btn.setProperty("repeatActive", "false" if mode == "off" else "true")
        self._repeat_btn.style().unpolish(self._repeat_btn)
        self._repeat_btn.style().polish(self._repeat_btn)

    def _toggle_shuffle(self) -> None:
        new_state = not self._engine.get_shuffle()
        self._engine.set_shuffle(new_state)
        self.show_toast("Shuffle on" if new_state else "Shuffle off", ms=1200)

    def _sync_shuffle_button(self) -> None:
        dpr = self.devicePixelRatioF()
        active = self._is_shuffled
        self._shuffle_btn.setIcon(
            svg_icon("shuffle", COLOR_ACTIVE if active else COLOR_MUTED, 20, dpr)
        )
        self._shuffle_btn.setToolTip("Shuffle (H)")
        self._shuffle_btn.setProperty("shuffleActive", "true" if active else "false")
        self._shuffle_btn.style().unpolish(self._shuffle_btn)
        self._shuffle_btn.style().polish(self._shuffle_btn)

    def _on_shuffle_ui(self, enabled: bool) -> None:
        self._is_shuffled = bool(enabled)
        self._sync_shuffle_button()
        self._update_nav_buttons()
        if self._settings_ready:
            self._settings.set_shuffle(self._is_shuffled)

    def _update_nav_buttons(self) -> None:
        self._prev_btn.setEnabled(self._engine.can_previous())
        self._next_btn.setEnabled(self._engine.can_next())

    def _on_picture_ui(self, picture: dict) -> None:
        self._picture_panel.set_picture(picture)

    def _on_picture_slider_changed(self, key: str, value: int) -> None:
        setter = getattr(self._engine, f"set_{key}", None)
        if setter is not None:
            setter(value)

    def _step_picture(self, key: str, delta: int) -> None:
        if not (self._has_media and self._media_kind == "video"):
            return
        getter = getattr(self._engine, f"get_{key}", None)
        setter = getattr(self._engine, f"set_{key}", None)
        if getter is None or setter is None:
            return
        target = max(-100, min(100, int(getter()) + int(delta)))
        setter(target)
        self.show_toast(f"{key.capitalize()} {target}", ms=1200)

    def _provide_resume(self, path: str) -> float | None:
        if not path:
            return None
        start = self._settings.get_resume(path)
        if start is not None and start > 0.0:
            target = float(start)
            # Marshal UI toast/check state onto the main thread because auto-advance calls this from mpv's thread.
            self._signals.resume_prepared.emit(path, target)
            return target
        return None

    def _on_resume_prepared_ui(self, path: str, target: float) -> None:
        self._pending_resume_toast = (path, target)
        self._pending_resume_check = path

    def _play_index_with_resume(self, index: int) -> None:
        self._engine.play_index(index)

    def _save_current_resume(
        self,
        path: str | None = None,
        pos: float | None = None,
        dur: float | None = None,
    ) -> None:
        if not self._settings_ready:
            return
        target_path = self._current_path if path is None else path
        if not target_path:
            return
        position = self._engine.get_position() if pos is None else float(pos)
        duration = self._duration if dur is None else float(dur)
        if duration > RESUME_MIN_DURATION_S:
            self._settings.save_resume(target_path, position, duration)

    def _on_resume_timer_tick(self) -> None:
        if self._has_media and self._is_playing and self._current_path:
            self._save_current_resume()

    def _on_open_menu_hide(self) -> None:
        self._open_menu_open = False
        self._update_autohide()

    def _show_open_menu(self) -> None:
        if self._dialog_open:
            return
        if self._open_menu is not None and self._open_menu.isVisible():
            self._open_menu.hide()
            return
        menu = self._open_menu
        if menu is None:
            menu = QMenu(self)
            menu.setObjectName("openMenu")
            menu.aboutToHide.connect(self._on_open_menu_hide)
            act_mixed = menu.addAction("Open files or folders... (O)")
            act_mixed.triggered.connect(self._open_file_dialog)
            act_folder = menu.addAction("Open folder only... (Shift+O)")
            act_folder.triggered.connect(self._open_folder_dialog)
            self._open_menu = menu

        self._open_menu_open = True
        self._show_controls()
        pos = self._open_btn.mapToGlobal(QPoint(0, self._open_btn.height() + 4))
        hint = menu.sizeHint()
        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            if pos.x() + hint.width() > avail.right():
                pos.setX(max(avail.left(), avail.right() - hint.width()))
            if pos.y() + hint.height() > avail.bottom():
                pos.setY(
                    max(avail.top(), self._open_btn.mapToGlobal(QPoint(0, 0)).y() - hint.height() - 4)
                )
        menu.popup(pos)
        self._update_autohide()

    def _open_file_dialog(self) -> None:
        shift_on_open = bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier)
        ext_patterns = " ".join(f"*{ext}" for ext in sorted(MEDIA_EXTENSIONS))
        file_filter = f"Media Files ({ext_patterns});;All Files (*)"

        def on_selected(paths: list[str], include_subfolders: bool, shift_on_accept: bool) -> None:
            shift_on_close = bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier)
            media_paths = collect_media_paths(paths, recursive=include_subfolders)
            if not media_paths:
                self.show_toast("No media found")
                return
            enqueue = shift_on_open or shift_on_accept or shift_on_close
            self._add_paths(media_paths, enqueue=enqueue)

        self._pick_files(
            "Open Media",
            self._valid_last_folder(),
            file_filter,
            mixed=True,
            show_subfolders=True,
            on_selected=on_selected,
        )

    def _open_folder_dialog(self, _checked: bool = False, *, from_shortcut: bool = False) -> None:
        # Ignore the Shift held to press Shift+O, while still supporting Shift+click or Shift+accept.
        shift_on_open = (
            False
            if from_shortcut
            else bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier)
        )

        def on_selected(paths: list[str], include_subfolders: bool, shift_on_accept: bool) -> None:
            shift_on_close = bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier)
            media_paths = collect_media_paths(paths, recursive=include_subfolders)
            if not media_paths:
                self.show_toast("No media found")
                return
            enqueue = shift_on_open or shift_on_accept or shift_on_close
            self._add_paths(media_paths, enqueue=enqueue)

        self._pick_files(
            "Open Folder",
            self._valid_last_folder(),
            "",
            multiple=False,
            folder=True,
            show_subfolders=True,
            on_selected=on_selected,
        )

    def open_paths(self, paths: list[str], *, from_folder: bool = False) -> None:
        del from_folder
        self._add_paths(paths, enqueue=False)

    def _add_paths(self, paths: list[str], enqueue: bool = False) -> None:
        if not paths:
            return
        if enqueue:
            self._engine.enqueue(paths)
        else:
            self._engine.set_queue(paths, 0)

    def _load_media(self, path: str) -> None:
        self._current_path = path
        self._engine.load(path)

    def _seek_relative(self, delta: float) -> None:
        now = time.monotonic()
        # Cap held Left/Right auto-repeats to at most ~10 seeks/sec while keeping direction reversals immediate.
        if delta == self._last_seek_key_delta and (now - self._last_seek_key_ts) < 0.10:
            return
        self._last_seek_key_ts = now
        self._last_seek_key_delta = delta
        self._engine.seek_by(delta)

    def _adjust_volume(self, delta: int) -> None:
        new_vol = max(0, min(100, self._volume_slider.value() + delta))
        # Update slider immediately so rapid Up/Down presses stack without waiting for mpv round-trip.
        self._volume_slider.blockSignals(True)
        self._volume_slider.setValue(new_vol)
        self._volume_slider.blockSignals(False)
        self._volume = new_vol
        self._sync_volume_button()
        self._engine.set_volume(new_vol)

    def _update_seek_enabled(self) -> None:
        enabled = self._has_media and self._duration > 0
        self._seek_slider.setEnabled(enabled)
        if not enabled:
            self._is_seeking = False

    def _on_seek_pressed(self) -> None:
        self._is_seeking = True
        # Update time preview immediately for plain click-and-hold without dragging.
        self._on_seek_moved(self._seek_slider.value())
        self._update_autohide()

    def _on_seek_moved(self, value: int) -> None:
        if self._duration > 0:
            text = _format_time(self._duration * (value / 1000.0))
            if text != self._current_time_label.text():
                self._current_time_label.setText(text)

    def _on_seek_value_changed(self, value: int) -> None:
        if self._is_seeking:
            self._on_seek_moved(value)

    def _on_seek_released(self) -> None:
        self._is_seeking = False
        if self._duration > 0:
            max_target = max(0.0, self._duration - 0.5)
            target = min(max_target, self._duration * (self._seek_slider.value() / 1000.0))
            self._engine.seek_to(target)
        self._update_autohide()

    def _on_volume_pressed(self) -> None:
        self._is_adjusting_volume = True
        self._update_autohide()

    def _on_volume_released(self) -> None:
        self._is_adjusting_volume = False
        self._update_autohide()

    def _on_volume_slider_changed(self, value: int) -> None:
        self._volume = int(value)
        self._sync_volume_button()
        self._engine.set_volume(value)

    def _is_ui_animating(self) -> bool:
        running = QAbstractAnimation.State.Running
        return (
            self._anim_group.state() == running
            or self._queue_anim_group.state() == running
            or self._tracks_anim_group.state() == running
            or self._picture_anim_group.state() == running
            or self._style_anim_group.state() == running
            or self._shortcuts_anim_group.state() == running
        )

    def _apply_position_ui(self, seconds: float) -> None:
        if self._is_seeking:
            return
        time_text = _format_time(seconds)
        if time_text != self._current_time_label.text():
            self._current_time_label.setText(time_text)
        pos = int(max(0.0, min(1000.0, (seconds / self._duration) * 1000.0))) if self._duration > 0 else 0
        if pos != self._seek_slider.value():
            self._seek_slider.blockSignals(True)
            self._seek_slider.setValue(pos)
            self._seek_slider.blockSignals(False)

    def _flush_pending_position_ui(self) -> None:
        if self._pending_position_ui is None or self._is_ui_animating():
            return
        pending = self._pending_position_ui
        self._pending_position_ui = None
        if self._has_media:
            self._apply_position_ui(pending)

    def _on_position_ui(self, seconds: float) -> None:
        self._last_known_position = max(0.0, float(seconds))
        if self._perf_enabled:
            self._perf_pos_samples.append(time.monotonic())
        if self._is_seeking:
            return
        if self._is_ui_animating():
            self._pending_position_ui = seconds
            return
        self._pending_position_ui = None
        self._apply_position_ui(seconds)

    def _on_duration_ui(self, seconds: float) -> None:
        self._duration = max(0.0, seconds)
        if (
            self._duration > 0.0
            and self._pending_resume_check is not None
            and self._pending_resume_check == self._current_path
        ):
            self._pending_resume_check = None
            raw_saved = self._settings.get_resume_raw(self._current_path)
            if (
                self._duration <= RESUME_MIN_DURATION_S
                or raw_saved is None
                or raw_saved >= self._duration - RESUME_NEAR_END_S
            ):
                self._pending_resume_toast = None
                self._settings.delete_resume(self._current_path)
                self._engine.seek_to(0.0)
        total_text = _format_time(self._duration)
        if total_text != self._total_time_label.text():
            self._total_time_label.setText(total_text)
        self._seek_slider.set_ab_loop(self._ab_loop[0], self._ab_loop[1], self._duration)
        self._update_seek_enabled()

    def _on_playing_ui(self, playing: bool) -> None:
        if playing or self._current_index >= 0:
            self._has_media = True
            if not self._current_path:
                self._current_path = self._engine.get_path() or ""
        self._is_playing = playing
        if playing:
            if not self._resume_timer.isActive():
                self._resume_timer.start()
            if self._pending_resume_toast is not None:
                pending_path, target = self._pending_resume_toast
                if pending_path == self._current_path:
                    self._pending_resume_toast = None
                    self.show_toast(f"Resumed at {_format_time(target)}", ms=2000)
        else:
            self._resume_timer.stop()
            if self._has_media and self._current_path:
                self._save_current_resume()
        self._sync_play_button()
        self._sync_tracks_panel()
        self._sync_picture_visibility()
        self._update_seek_enabled()
        self._update_autohide()

    def _on_title_ui(self, title: str) -> None:
        if self._current_index < 0 or not self._current_path:
            if self._title_label.text() != IDLE_BAR_TITLE:
                self._title_label.setText(IDLE_BAR_TITLE)
            if self.windowTitle() != IDLE_WINDOW_TITLE:
                self.setWindowTitle(IDLE_WINDOW_TITLE)
            return
        p = Path(self._current_path)
        # Keep untagged filenames extensionless to match index and metadata fallback titles.
        if not title or title == p.name:
            cached = self._engine.get_meta(self._current_path)
            cached_title = str(cached.get("title", "")).strip() if cached else ""
            display = cached_title or p.stem or p.name
        else:
            display = title
        if self._title_label.text() != display:
            self._title_label.setText(display)
        if self.windowTitle() != display:
            self.setWindowTitle(display)

    def _toggle_mute(self) -> None:
        self._engine.set_mute(not self._engine.get_mute())

    def _sync_volume_button(self) -> None:
        dpr = self.devicePixelRatioF()
        if self._is_muted:
            name, color = "volume-muted", COLOR_MUTED
            tooltip = "Unmute (M)"
        elif self._volume <= 0:
            name, color = "volume-muted", COLOR_DEFAULT
            tooltip = "Mute (M)"
        elif self._volume < 50:
            name, color = "volume-low", COLOR_DEFAULT
            tooltip = "Mute (M)"
        else:
            name, color = "volume-high", COLOR_DEFAULT
            tooltip = "Mute (M)"
        self._vol_btn.setIcon(svg_icon(name, color, 20, dpr))
        self._vol_btn.setToolTip(tooltip)
        self._vol_btn.setProperty("muted", "true" if self._is_muted else "false")
        self._vol_btn.style().unpolish(self._vol_btn)
        self._vol_btn.style().polish(self._vol_btn)

    def _on_volume_ui(self, volume: float) -> None:
        vol_int = round(max(0.0, min(100.0, volume)))
        self._volume = vol_int
        self._sync_volume_button()
        if self._settings_ready:
            self._settings.set_volume(vol_int)
        if self._is_adjusting_volume:
            return
        # Block signals so engine feedback never echoes back into set_volume().
        if self._volume_slider.value() != vol_int:
            self._volume_slider.blockSignals(True)
            self._volume_slider.setValue(vol_int)
            self._volume_slider.blockSignals(False)

    def _on_mute_ui(self, muted: bool) -> None:
        self._is_muted = bool(muted)
        self._sync_volume_button()
        if self._settings_ready:
            self._settings.set_mute(self._is_muted)

    def _on_tracks_changed_ui(self, tracks: dict) -> None:
        self._tracks_panel.rebuild(
            tracks,
            self._media_kind,
            self._has_media,
            self._engine.get_speed(),
            self._engine.get_sub_delay(),
        )
        self._position_tracks_panel()

    def _on_sub_delay_ui(self, delay: float) -> None:
        self._tracks_panel.set_sub_delay(delay)

    def _on_sub_auto_ui(self, mode: str) -> None:
        self._style_panel.set_sub_auto(mode)

    def _on_sub_style_ui(self, style: dict) -> None:
        self._style_panel.set_sub_style(style)

    def _on_sub_presets_changed_ui(self, presets: list) -> None:
        self._style_panel.set_presets(presets)
        self._position_style_panel()

    def _on_screenshot_saved_ui(self, _path: str) -> None:
        self.show_toast("Saved screenshot", ms=1500)

    def _on_screenshot_failed_ui(self) -> None:
        self.show_toast("Screenshot failed", ms=1500)

    def _on_ab_loop_ui(self, a: object, b: object) -> None:
        a_val = float(a) if a is not None else None
        b_val = float(b) if b is not None else None
        self._ab_loop = (a_val, b_val)
        self._seek_slider.set_ab_loop(a_val, b_val, self._duration)

    def _apply_sub_preset(self, preset_style: dict) -> None:
        merged = dict(self._engine.get_sub_style())
        merged.update(preset_style)
        merged["enabled"] = True
        self._engine.apply_sub_style(merged)

    def _toggle_sub_style_enabled(self) -> None:
        enabled = not bool(self._engine.get_sub_style().get("enabled", True))
        self._engine.set_sub_style_enabled(enabled)
        self.show_toast(f"Custom subtitle style: {'on' if enabled else 'off'}", ms=1200)

    def _save_sub_preset(self, name: str) -> None:
        if not self._engine.save_sub_preset(name):
            self.show_toast("Preset name is reserved or invalid", ms=1500)

    def _delete_sub_preset(self, name: str) -> None:
        self._engine.delete_sub_preset(name)

    def _forget_language_choices(self) -> None:
        self._engine.forget_language_choices()
        self.show_toast("Forgot language choices", ms=1200)

    def _frame_step(self) -> None:
        self._engine.frame_step()

    def _frame_back_step(self) -> None:
        self._engine.frame_back_step()

    def _take_screenshot(self) -> None:
        self._engine.screenshot()

    def _cycle_ab_loop(self) -> None:
        res = self._engine.cycle_ab_loop()
        if res is None:
            return
        a, b = res
        if a is not None and b is None:
            self.show_toast("Loop A set", ms=1200)
        elif a is not None and b is not None:
            self.show_toast("Loop A-B on", ms=1200)
        else:
            self.show_toast("Loop off", ms=1200)

    def _adjust_sub_size(self, delta: int) -> None:
        target = max(SUB_SIZE_MIN, min(SUB_SIZE_MAX, self._engine.get_sub_size() + delta))
        self._engine.set_sub_size(target)

    def _step_sub_size(self, delta: int) -> None:
        if not (self._has_media and self._media_kind == "video"):
            return
        target = max(SUB_SIZE_MIN, min(SUB_SIZE_MAX, self._engine.get_sub_size() + delta))
        self._engine.set_sub_size(target)
        self.show_toast(f"Subtitle size {self._engine.get_sub_size()}", ms=1200)

    def _on_speed_ui(self, speed: float) -> None:
        self._tracks_panel.set_speed(speed)

    def _adjust_sub_delay(self, delta: float) -> None:
        self._engine.set_sub_delay(round(self._engine.get_sub_delay() + delta, 1))

    def _step_sub_delay(self, delta: float) -> None:
        if not (self._has_media and self._media_kind == "video"):
            return
        new_delay = round(self._engine.get_sub_delay() + delta, 1)
        self._engine.set_sub_delay(new_delay)
        self.show_toast(f"Subtitle delay: {_format_delay(new_delay)}", ms=1200)

    def _cycle_audio_track(self) -> None:
        label = self._engine.cycle_audio()
        if label:
            self.show_toast(f"Audio: {label}", ms=1200)

    def _cycle_sub_track(self) -> None:
        label = self._engine.cycle_sub()
        if label:
            self.show_toast(f"Subtitles: {label}", ms=1200)

    def _step_speed(self, delta: float) -> None:
        new_speed = max(0.25, min(3.0, round(self._engine.get_speed() + delta, 2)))
        self._engine.set_speed(new_speed)
        self.show_toast(f"Speed {_format_speed(new_speed)}", ms=1200)

    def _reset_speed(self) -> None:
        self._engine.set_speed(1.0)
        self.show_toast("Speed 1x", ms=1200)

    def _on_media_kind_ui(self, kind: str) -> None:
        self._media_kind = kind
        if kind == "audio":
            self._video_frame.set_has_media(False)
            # Clear previous artwork immediately while background I/O runs for the new track.
            self._audio_view.set_artwork(None)
            path = self._current_path or self._engine.get_path() or ""
            if path:
                QThreadPool.globalInstance().start(_ArtworkTask(path, self._artwork_signals))
            self._stack.setCurrentWidget(self._audio_view)
        else:
            self._audio_view.set_artwork(None)
            self._video_frame.set_has_media(True)
            self._stack.setCurrentWidget(self._video_frame)
        self._sync_tracks_panel()
        self._sync_picture_visibility()
        self._raise_overlays()
        self._update_autohide()

    def _on_artwork_loaded(self, path: str, art_bytes: object) -> None:
        if path != self._current_path or self._media_kind != "audio":
            return
        pixmap: QPixmap | None = None
        if isinstance(art_bytes, (bytes, bytearray)) and art_bytes:
            candidate = QPixmap()
            if candidate.loadFromData(bytes(art_bytes)):
                pixmap = candidate
        self._audio_view.set_artwork(pixmap)

    @staticmethod
    def _display_metadata(path: str, meta: dict | None) -> tuple[str, str, str]:
        p = Path(path)
        fallback = p.stem or p.name or path
        raw_title = str(meta.get("title", "")).strip() if meta else ""
        artist = str(meta.get("artist", "")).strip() if meta else ""
        album = str(meta.get("album", "")).strip() if meta else ""
        return (raw_title or fallback, artist, album)

    def _on_metadata_ui(self, metadata: dict) -> None:
        if self._current_index < 0 or not self._current_path:
            self._audio_view.set_metadata("", "", "")
            self._title_label.setText(IDLE_BAR_TITLE)
            self.setWindowTitle(IDLE_WINDOW_TITLE)
            return
        has_mpv_tags = any(str(v or "").strip() for v in metadata.values())
        effective = metadata if has_mpv_tags else self._engine.get_meta(self._current_path)
        title, artist, album = self._display_metadata(self._current_path, effective)
        self._audio_view.set_metadata(title, artist, album)
        self._title_label.setText(title)
        self.setWindowTitle(title)

    def _on_queue_changed_ui(self, paths: list) -> None:
        self._queue_len = len(paths)
        self._queue_panel.rebuild(paths, self._current_index, self._engine.get_meta)
        self._update_nav_buttons()
        self._update_queue_button()

    def _on_queue_meta_ui(self, path: str, meta: dict) -> None:
        row_title, row_sub = _queue_row_texts(path, meta)
        self._queue_panel.update_path_metadata(path, row_title, row_sub)
        if self._current_index >= 0 and path == self._current_path:
            title, artist, album = self._display_metadata(path, meta)
            self._audio_view.set_metadata(title, artist, album)
            self._title_label.setText(title)
            self.setWindowTitle(title)

    def _on_index_changed_ui(self, index: int, path: str) -> None:
        prev_path = self._current_path
        prev_pos = self._last_known_position
        prev_dur = self._duration
        if prev_path and prev_path != path:
            self._save_current_resume(prev_path, prev_pos, prev_dur)
            self._last_known_position = 0.0
            self._duration = 0.0
            self._seek_slider.set_ab_loop(self._ab_loop[0], self._ab_loop[1], 0.0)
        elif index < 0:
            self._last_known_position = 0.0
            self._duration = 0.0
            self._seek_slider.set_ab_loop(self._ab_loop[0], self._ab_loop[1], 0.0)
        self._current_index = index
        self._current_path = path
        if self._pending_resume_toast is not None and self._pending_resume_toast[0] != path:
            self._pending_resume_toast = None
        if self._pending_resume_check is not None and self._pending_resume_check != path:
            self._pending_resume_check = None
        if index >= 0 and path:
            self._last_played_path = path
        self._queue_panel.set_current_index(index)
        self._update_nav_buttons()
        if index >= 0 and path:
            cached = self._engine.get_meta(path)
            title, artist, album = self._display_metadata(path, cached)
            # Show cached tags immediately on track change without waiting for mpv to open the file.
            self._audio_view.set_metadata(title, artist, album)
            self._title_label.setText(title)
            self.setWindowTitle(title)
        else:
            self._audio_view.set_metadata("", "", "")
            self._title_label.setText(IDLE_BAR_TITLE)
            self.setWindowTitle(IDLE_WINDOW_TITLE)

    def _on_ended_ui(self, reason: str) -> None:
        ended_path = self._last_played_path or self._engine.get_path() or ""
        self._resume_timer.stop()
        self._pending_resume_toast = None
        self._pending_resume_check = None
        if reason == "eof" and ended_path and self._settings_ready:
            self._settings.delete_resume(ended_path)
        self._last_known_position = 0.0
        self._has_media = False
        self._is_playing = False
        self._current_path = ""
        self._last_played_path = ""
        self._duration = 0.0
        self._ab_loop = (None, None)
        self._seek_slider.set_ab_loop(None, None, 0.0)
        self._pending_position_ui = None
        self._media_kind = "video"
        self._video_frame.set_has_media(False)
        self._stack.setCurrentWidget(self._video_frame)
        self._sync_tracks_panel()
        self._sync_picture_visibility()
        self._raise_overlays()
        self._title_label.setText(IDLE_BAR_TITLE)
        self.setWindowTitle(IDLE_WINDOW_TITLE)
        self._audio_view.set_artwork(None)
        self._audio_view.set_metadata("", "", "")
        if self._seek_slider.value() != 0:
            self._seek_slider.blockSignals(True)
            self._seek_slider.setValue(0)
            self._seek_slider.blockSignals(False)
        if self._current_time_label.text() != "00:00":
            self._current_time_label.setText("00:00")
        if self._total_time_label.text() != "00:00":
            self._total_time_label.setText("00:00")
        self._sync_play_button()
        self._update_seek_enabled()
        self._update_nav_buttons()
        self._update_queue_button()
        self._update_autohide()
        if reason == "error":
            filename = Path(ended_path).name if ended_path else "unknown file"
            self.show_toast(f"Couldn't play: {filename}", ms=3000)

    def _on_track_skipped_ui(self, path: str) -> None:
        filename = Path(path).name if path else "unknown file"
        self.show_toast(f"Skipped: {filename}", ms=3000)

    def _reset_drag_state(self) -> None:
        if self._drag_mode is not None:
            was_dragging_geom = self._drag_mode in ("move", "resize")
            self._drag_mode = None
            self._drag_edges = Qt.Edge(0)
            self._update_autohide()
            if was_dragging_geom:
                self._schedule_window_save()

    @staticmethod
    def _is_inside(container: QWidget, target: QWidget) -> bool:
        return container is target or container.isAncestorOf(target)

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if not isinstance(obj, QWidget) or obj.window() is not self:
            return super().eventFilter(obj, event)

        etype = event.type()
        if etype == QEvent.Type.WindowDeactivate:
            self._reset_drag_state()
        elif etype == QEvent.Type.Resize and obj is self._stage:
            self._position_bars()
        elif self._dialog_open:
            return super().eventFilter(obj, event)
        elif etype == QEvent.Type.ShortcutOverride:
            focus_w = QApplication.focusWidget()
            if (
                isinstance(focus_w, QLineEdit)
                and focus_w.hasFocus()
                and self._is_inside(self, focus_w)
            ):
                # Keep player shortcuts (and first Escape) from firing while a line edit actually has focus.
                event.accept()
                return True
        elif (
            etype == QEvent.Type.KeyPress
            and event.key() == Qt.Key.Key_Escape
            and isinstance(obj, QLineEdit)
            and obj.hasFocus()
            and obj is not self._style_panel._preset_name_input
        ):
            obj.clearFocus()
            return True
        elif etype in (QEvent.Type.Enter, QEvent.Type.Leave) and obj in (
            self,
            self._title_bar,
            self._controls_bar,
        ):
            if self._transitioning:
                return super().eventFilter(obj, event)
            self._update_autohide()
        elif etype == QEvent.Type.MouseButtonPress:
            focus_w = QApplication.focusWidget()
            if (
                isinstance(focus_w, QLineEdit)
                and focus_w.hasFocus()
                and self._is_inside(self, focus_w)
                and not self._is_inside(focus_w, obj)
            ):
                # NoFocus controls do not steal focus on click, so unfocus active line edits explicitly.
                focus_w.clearFocus()
            if event.button() != Qt.MouseButton.LeftButton:
                return super().eventFilter(obj, event)
            gpos = event.globalPosition().toPoint()
            edges = self._resize_edges_at(gpos)
            if edges:
                self._drag_mode = "resize"
                self._drag_edges = edges
                self._drag_start_pos = gpos
                self._drag_start_geom = self.geometry()
                self._update_autohide()
                return True
            if self._style_open and not self._is_inside(self._style_panel, obj):
                self._close_style_panel()
                if obj in (self._video_frame, self._audio_view):
                    return True
            if (
                self._tracks_open
                and not self._is_inside(self._tracks_panel, obj)
                and not self._is_inside(self._tracks_btn, obj)
            ):
                self._close_tracks_panel()
                if obj in (self._video_frame, self._audio_view):
                    return True
            if (
                self._picture_open
                and not self._is_inside(self._picture_panel, obj)
                and not self._is_inside(self._picture_btn, obj)
            ):
                self._close_picture_panel()
                if obj in (self._video_frame, self._audio_view):
                    return True
            if (
                self._shortcuts_open
                and not self._is_inside(self._shortcuts_panel, obj)
                and not self._is_inside(self._shortcuts_btn, obj)
            ):
                self._close_shortcuts_panel()
                if obj in (self._video_frame, self._audio_view):
                    return True
            if obj in (self._video_frame, self._audio_view) and self._queue_open:
                self._close_queue_panel()
                return True
            if obj is self._title_bar:
                if not (self.isMaximized() or self.is_fullscreen):
                    # Defer move until pointer exceeds 4px so double-click maximize stays clean.
                    self._drag_mode = "move_pending"
                    self._drag_start_pos = gpos
                    self._drag_start_geom = self.geometry()
                return True
        elif etype == QEvent.Type.MouseMove:
            if not (event.buttons() & Qt.MouseButton.LeftButton):
                # Recover cleanly if a mouse release was lost outside the window.
                self._reset_drag_state()
            if self._transitioning:
                return super().eventFilter(obj, event)
            gpos = event.globalPosition().toPoint()
            if gpos != self._last_mouse_pos:
                self._last_mouse_pos = gpos
                self._show_controls()
            if self._drag_mode == "resize":
                self._apply_manual_resize(gpos)
                return True
            if self._drag_mode == "move_pending":
                if (event.buttons() & Qt.MouseButton.LeftButton) and (
                    gpos - self._drag_start_pos
                ).manhattanLength() > DRAG_THRESHOLD_PX:
                    self._drag_mode = "move"
                    self._update_autohide()
                    dx = gpos.x() - self._drag_start_pos.x()
                    dy = gpos.y() - self._drag_start_pos.y()
                    self.move(self._drag_start_geom.x() + dx, self._drag_start_geom.y() + dy)
                return True
            if self._drag_mode == "move":
                dx = gpos.x() - self._drag_start_pos.x()
                dy = gpos.y() - self._drag_start_pos.y()
                self.move(self._drag_start_geom.x() + dx, self._drag_start_geom.y() + dy)
                return True
            if not (event.buttons() & Qt.MouseButton.LeftButton) and not self._cursor_hidden:
                edges = self._resize_edges_at(gpos)
                if edges:
                    self.setCursor(self._cursor_for_edges(edges))
                else:
                    self.unsetCursor()
        elif etype == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            if self._drag_mode is not None:
                self._reset_drag_state()
                return True
        elif etype == QEvent.Type.MouseButtonDblClick and event.button() == Qt.MouseButton.LeftButton:
            self._drag_mode = None
            if obj is self._title_bar and not self._resize_edges_at(event.globalPosition().toPoint()):
                self._toggle_maximize()
                return True
            if obj in (self._video_frame, self._audio_view):
                self.toggle_fullscreen()
                return True

        return super().eventFilter(obj, event)

    def moveEvent(self, event) -> None:
        super().moveEvent(event)
        if (
            self._settings_ready
            and self.isVisible()
            and not self.isMaximized()
            and not self.is_fullscreen
            and not self._transitioning
        ):
            self._normal_geometry = QRect(self.geometry())
            self._schedule_window_save()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if (
            self._settings_ready
            and self.isVisible()
            and not self.isMaximized()
            and not self.is_fullscreen
            and not self._transitioning
        ):
            self._normal_geometry = QRect(self.geometry())
            self._schedule_window_save()

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.WindowStateChange and hasattr(self, "_max_btn"):
            # Update from Qt's actual window state so OS shortcuts stay in sync with app state.
            self.is_fullscreen = self.isFullScreen()
            self._sync_maximize_button()
            self._sync_fullscreen_button()
            if (
                self._transitioning
                and self._pending_fullscreen_target is not None
                and self.is_fullscreen == self._pending_fullscreen_target
            ):
                self._finish_fullscreen_transition()
            elif not self._transitioning:
                self._update_margins()
                self._position_bars()
            if self._settings_ready and not self._transitioning:
                self._schedule_window_save()
        super().changeEvent(event)

    def _has_supported_drop(self, event) -> bool:
        can_load_sub = self._has_media and self._media_kind == "video"
        for url in event.mimeData().urls():
            if url.isLocalFile():
                p = Path(url.toLocalFile())
                if p.is_dir() or _is_media_file(p):
                    return True
                if can_load_sub and _is_subtitle_file(p):
                    return True
        return False

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self._has_supported_drop(event):
            event.acceptProposedAction()

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        if self._has_supported_drop(event):
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        raw_paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        can_load_sub = self._has_media and self._media_kind == "video"
        sub_paths = [p for p in raw_paths if _is_subtitle_file(Path(p))] if can_load_sub else []
        for sub_path in sub_paths:
            self._engine.add_subtitle(sub_path)

        media_paths = collect_media_paths(
            raw_paths, recursive=self._settings.get_include_subfolders()
        )
        if media_paths:
            enqueue = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            self._add_paths(media_paths, enqueue=enqueue)

        if sub_paths or media_paths:
            event.acceptProposedAction()

    def _toggle_perf_overlay(self) -> None:
        self._set_perf_enabled(not self._perf_enabled)

    def _set_perf_enabled(self, enabled: bool) -> None:
        self._perf_enabled = bool(enabled)
        self._video_frame.set_perf_enabled(self._perf_enabled)
        if self._perf_enabled:
            self._perf_paintgl_samples.clear()
            self._perf_cycle_samples.clear()
            self._perf_stall_samples.clear()
            self._perf_pos_samples.clear()
            self._perf_stall_last = time.perf_counter()
            self._perf_stall_timer.start()
            self._perf_refresh_timer.start()
            self._print_perf_env()
            self._refresh_perf_overlay()
            self._perf_label.show()
            self._perf_label.raise_()
        else:
            self._perf_stall_timer.stop()
            self._perf_refresh_timer.stop()
            self._perf_label.hide()

    def _on_gl_initialized(self) -> None:
        if self._perf_enabled:
            self._print_perf_env(force=True)
            self._refresh_perf_overlay()

    def _print_perf_env(self, *, force: bool = False) -> None:
        if self._perf_printed_env and not force:
            return
        app = QApplication.instance()
        platform = app.platformName() if app is not None else "unknown"
        swap_interval = self._video_frame.format().swapInterval()
        gl_renderer, gl_version = self._video_frame.get_gl_info()
        if gl_renderer != "unknown":
            self._perf_printed_env = True
        print(
            f"[PERF] platform={platform} swapInterval={swap_interval} "
            f"GL_RENDERER={gl_renderer} GL_VERSION={gl_version}",
            flush=True,
        )

    def _on_perf_stall_tick(self) -> None:
        now_perf = time.perf_counter()
        if self._perf_stall_last > 0.0:
            late_ms = max(0.0, (now_perf - self._perf_stall_last) * 1000.0 - 16.0)
            self._perf_stall_samples.append((time.monotonic(), late_ms))
        self._perf_stall_last = now_perf

    def get_perf_snapshot(self) -> dict[str, object]:
        now = time.monotonic()
        cutoff = now - 1.0
        for sample in self._video_frame.drain_paintgl_samples():
            self._perf_paintgl_samples.append(sample)
        while self._perf_paintgl_samples and self._perf_paintgl_samples[0][0] < cutoff:
            self._perf_paintgl_samples.popleft()
        while self._perf_cycle_samples and self._perf_cycle_samples[0][0] < cutoff:
            self._perf_cycle_samples.popleft()
        while self._perf_stall_samples and self._perf_stall_samples[0][0] < cutoff:
            self._perf_stall_samples.popleft()
        while self._perf_pos_samples and self._perf_pos_samples[0] < cutoff:
            self._perf_pos_samples.popleft()

        pgl_durs = [d for _, d in self._perf_paintgl_samples]
        cyc_durs = [d for _, d in self._perf_cycle_samples]
        stalls = [d for _, d in self._perf_stall_samples]
        stats = self._engine.get_perf_stats()
        gl_renderer, gl_version = self._video_frame.get_gl_info()
        app = QApplication.instance()
        platform = app.platformName() if app is not None else "unknown"
        swap_interval = self._video_frame.format().swapInterval()

        return {
            "paintgl_fps": len(pgl_durs),
            "paintgl_avg_ms": (sum(pgl_durs) / len(pgl_durs)) if pgl_durs else 0.0,
            "paintgl_max_ms": max(pgl_durs) if pgl_durs else 0.0,
            "cycle_fps": len(cyc_durs),
            "cycle_avg_ms": (sum(cyc_durs) / len(cyc_durs)) if cyc_durs else 0.0,
            "cycle_max_ms": max(cyc_durs) if cyc_durs else 0.0,
            "stall_max_ms": max(stalls) if stalls else 0.0,
            "pos_per_s": len(self._perf_pos_samples),
            "vf_fps": float(stats["vf_fps"]),
            "frame_drops": int(stats["frame_drops"]),
            "vo_delayed": int(stats["vo_delayed"]),
            "hwdec": str(stats["hwdec"]),
            "gl_renderer": gl_renderer,
            "gl_version": gl_version,
            "platform": platform,
            "swap_interval": swap_interval,
        }

    def _refresh_perf_overlay(self) -> None:
        if not self._perf_enabled:
            return
        s = self.get_perf_snapshot()
        text = (
            f"paintGL/s : {s['paintgl_fps']}  "
            f"(avg {s['paintgl_avg_ms']:.2f} ms, max {s['paintgl_max_ms']:.2f} ms)\n"
            f"paintCycle: {s['cycle_fps']}/s  "
            f"(avg {s['cycle_avg_ms']:.2f} ms, max {s['cycle_max_ms']:.2f} ms)\n"
            f"UI stall  : max {s['stall_max_ms']:.2f} ms (16ms timer)\n"
            f"pos sig/s : {s['pos_per_s']}\n"
            f"mpv vf-fps: {s['vf_fps']:.2f} | drops {s['frame_drops']} | delayed {s['vo_delayed']}\n"
            f"hwdec     : {s['hwdec']}\n"
            f"Qt        : {s['platform']} | swapInterval={s['swap_interval']}\n"
            f"GL_REND   : {s['gl_renderer']}\n"
            f"GL_VER    : {s['gl_version']}"
        )
        if text != self._perf_label.text():
            self._perf_label.setText(text)
            self._perf_label.adjustSize()
        self._perf_label.move(8, 36)
        self._perf_label.raise_()

    def event(self, event: QEvent) -> bool:
        if self._perf_enabled and event.type() == QEvent.Type.UpdateRequest:
            t0 = time.perf_counter()
            res = super().event(event)
            cycle_ms = (time.perf_counter() - t0) * 1000.0
            self._perf_cycle_samples.append((time.monotonic(), cycle_ms))
            return res
        return super().event(event)

    def closeEvent(self, event) -> None:
        if self._open_menu is not None and self._open_menu.isVisible():
            self._open_menu.hide()
        if self._active_dialog is not None:
            self._active_dialog.reject()
        self._window_save_timer.stop()
        if self._settings_ready:
            if (
                self.isVisible()
                and not self.isMaximized()
                and not self.is_fullscreen
                and not self._transitioning
            ):
                self._normal_geometry = QRect(self.geometry())
            self._save_window_settings()
            self._save_current_resume()
        self._hide_timer.stop()
        self._toast_timer.stop()
        self._resume_timer.stop()
        self._fs_reveal_timer.stop()
        self._fs_fallback_timer.stop()
        self._perf_stall_timer.stop()
        self._perf_refresh_timer.stop()
        self._anim_group.stop()
        self._queue_anim_group.stop()
        self._tracks_anim_group.stop()
        self._picture_anim_group.stop()
        self._style_anim_group.stop()
        self._shortcuts_anim_group.stop()
        self._toast_anim.stop()
        for proxy in (
            self._title_proxy,
            self._controls_proxy,
            self._queue_proxy,
            self._tracks_proxy,
            self._picture_proxy,
            self._style_proxy,
            self._shortcuts_proxy,
            self._toast_proxy,
        ):
            proxy.hide()
            proxy.clear_snapshot()
        QThreadPool.globalInstance().waitForDone(300)
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        self._video_frame.shutdown_gl()
        self._settings.close()
        super().closeEvent(event)
