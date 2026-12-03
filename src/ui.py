import re
from pathlib import Path

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QEvent,
    QObject,
    QParallelAnimationGroup,
    QPoint,
    QPropertyAnimation,
    QRect,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QCursor,
    QDragEnterEvent,
    QDropEvent,
    QFont,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFileDialog,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QProxyStyle,
    QPushButton,
    QSizePolicy,
    QSlider,
    QStackedLayout,
    QStyle,
    QVBoxLayout,
    QWidget,
)

from artwork import find_artwork
from engine import PlayerEngine, REPEAT_MODES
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

MEDIA_EXTENSIONS = frozenset({
    ".mp4", ".mkv", ".webm", ".avi", ".mov", ".wmv", ".flv", ".m4v",
    ".mpg", ".mpeg", ".ts", ".mts", ".m2ts", ".3gp", ".ogv", ".vob",
    ".mp3", ".flac", ".wav", ".ogg", ".opus", ".m4a", ".aac", ".wma",
    ".alac", ".aiff", ".aif", ".ape", ".wv", ".mka",
})


def _natural_sort_key(name: str) -> list[int | str]:
    return [int(part) if part.isdigit() else part.casefold() for part in re.split(r"(\d+)", name)]


def _is_media_file(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in MEDIA_EXTENSIONS


def _collect_media_paths(raw_paths: list[str]) -> list[str]:
    collected: list[str] = []
    for raw in raw_paths:
        p = Path(raw)
        if p.is_dir():
            # Non-recursive folder scan sorted naturally so track2 precedes track10.
            children = sorted(
                (child for child in p.iterdir() if _is_media_file(child)),
                key=lambda child: _natural_sort_key(child.name),
            )
            collected.extend(str(child) for child in children)
        elif _is_media_file(p):
            collected.append(str(p))
    return collected


APP_QSS = """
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

QWidget#queuePanel {
    background-color: rgba(0, 0, 0, 0.85);
    border-left: 1px solid rgba(255, 255, 255, 0.08);
}

QLabel {
    background: transparent;
    color: #ffffff;
}

QLabel#titleLabel {
    color: #ffffff;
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
    border-radius: 4px;
    padding: 6px 12px;
}

QPushButton:hover {
    background-color: #151515;
}

QPushButton:pressed {
    background-color: #222222;
}

QPushButton:disabled {
    color: #4a4a4a;
}

QPushButton:disabled:hover {
    background-color: transparent;
}

QPushButton#repeatBtn[repeatActive="false"] {
    color: #8a8a8a;
}

QPushButton#repeatBtn[repeatActive="true"] {
    color: #ffffff;
}

QPushButton#titleBtn, QPushButton#closeBtn {
    border-radius: 0px;
    padding: 0px;
    color: #ffffff;
    font-size: 14px;
}

QPushButton#titleBtn:hover {
    background-color: #151515;
}

QPushButton#closeBtn:hover {
    background-color: #c42b1c;
}

QPushButton#queueRemoveBtn {
    padding: 0px;
    border-radius: 4px;
    color: #8a8a8a;
    font-size: 13px;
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
"""


class _AbsoluteSliderStyle(QProxyStyle):
    def styleHint(self, hint, option=None, widget=None, returnData=None):
        # Jump directly to clicked position so seeking works on click as well as drag.
        if hint == QStyle.StyleHint.SH_Slider_AbsoluteSetButtons:
            return Qt.MouseButton.LeftButton.value
        return super().styleHint(hint, option, widget, returnData)


class _SeekSlider(QSlider):
    def wheelEvent(self, event) -> None:
        # Ignore wheel scrolling so accidental trackpad/wheel movement does not scrub playback.
        event.ignore()


class _EngineSignals(QObject):
    # Marshal mpv background-thread callbacks safely onto the Qt main thread.
    position_changed = Signal(float)
    duration_changed = Signal(float)
    playing_changed = Signal(bool)
    title_changed = Signal(str)
    volume_changed = Signal(float)
    media_kind_changed = Signal(str)
    metadata_changed = Signal(dict)
    ended = Signal(str)
    queue_changed = Signal(list)
    index_changed = Signal(int, str)


class _ElidedLabel(QLabel):
    def __init__(self, parent=None, alignment=Qt.AlignmentFlag.AlignCenter) -> None:
        super().__init__(parent)
        self._full_text = ""
        self.setMinimumWidth(0)
        # Ignored horizontal policy prevents long tags from widening the window.
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setAlignment(alignment)

    def set_full_text(self, text: str) -> None:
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


class _QueueRowWidget(QWidget):
    remove_clicked = Signal(int)

    def __init__(self, index: int, title: str, subtitle: str, is_current: bool, parent=None) -> None:
        super().__init__(parent)
        self._index = index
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

        self._remove_btn = QPushButton("×", self)
        self._remove_btn.setObjectName("queueRemoveBtn")
        self._remove_btn.setFixedSize(24, 24)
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
        self._marker.setStyleSheet("background-color: #ffffff;" if is_current else "background: transparent;")
        color = "#ffffff" if is_current else "#8a8a8a"
        weight = "600" if is_current else "400"
        self._num_label.setStyleSheet(f"color: {color}; font-size: 12px;")
        self._title_label.setStyleSheet(f"color: {color}; font-size: 13px; font-weight: {weight};")

    def set_metadata(self, title: str, subtitle: str) -> None:
        if title:
            self._title_label.set_full_text(title)
        if subtitle:
            self._sub_label.set_full_text(subtitle)

    def enterEvent(self, event) -> None:
        self._remove_btn.show()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._remove_btn.hide()
        super().leaveEvent(event)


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

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 10, 0, 10)
        layout.setSpacing(6)

        header = QLabel("Queue", self)
        header.setObjectName("queueHeaderLabel")
        header.setContentsMargins(14, 2, 14, 4)
        layout.addWidget(header)

        self._list = QListWidget(self)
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

    def rebuild(
        self,
        paths: list[str],
        current_index: int,
        meta_cache: dict[str, tuple[str, str]],
    ) -> None:
        self._list.clear()
        for idx, raw_path in enumerate(paths):
            p = Path(raw_path)
            cached_title, cached_artist = meta_cache.get(raw_path, ("", ""))
            title = cached_title or p.stem or raw_path
            subtitle = cached_artist or p.name or raw_path

            item = QListWidgetItem(self._list)
            item.setSizeHint(QSize(0, 48))
            item.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
                | Qt.ItemFlag.ItemIsDragEnabled
            )
            row = _QueueRowWidget(idx, title, subtitle, idx == current_index, self._list)
            row.remove_clicked.connect(self.remove_requested.emit)
            self._list.addItem(item)
            self._list.setItemWidget(item, row)
        self._clear_btn.setEnabled(bool(paths))

    def set_current_index(self, current_index: int) -> None:
        for idx in range(self._list.count()):
            widget = self._list.itemWidget(self._list.item(idx))
            if isinstance(widget, _QueueRowWidget):
                widget.set_current(idx == current_index)

    def update_row_metadata(self, index: int, title: str, subtitle: str) -> None:
        if not (0 <= index < self._list.count()):
            return
        widget = self._list.itemWidget(self._list.item(index))
        if isinstance(widget, _QueueRowWidget):
            widget.set_metadata(title, subtitle)

    def _on_item_clicked(self, item: QListWidgetItem) -> None:
        row = self._list.row(item)
        if row >= 0:
            self.play_requested.emit(row)

    def _on_rows_moved(self, _parent, start: int, _end: int, _dest, row: int) -> None:
        to_i = row - 1 if row > start else row
        # Let QListWidget finish its internal drop cleanup before engine rebuilds the list.
        QTimer.singleShot(0, lambda s=start, d=to_i: self.move_requested.emit(s, d))


class AudioView(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("audioView")
        self.setAutoFillBackground(True)
        self.setMouseTracking(True)

        self._source_pixmap: QPixmap | None = None

        self._layout = QVBoxLayout(self)
        # Keep centered content clear of the floating title and controls bars.
        self._layout.setContentsMargins(32, 40, 32, 96)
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

        font = QFont(self.font())
        font.setPixelSize(max(24, max_side // 3))
        painter.setFont(font)
        painter.setPen(QColor("#666666"))
        painter.drawText(QRect(0, 0, max_side, max_side), Qt.AlignmentFlag.AlignCenter, "♪")
        painter.end()

        self._art_label.setFixedSize(max_side, max_side)
        self._art_label.setPixmap(canvas)


def _format_time(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


class PlayerWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Media Player")
        # Preserve existing window flags so X11 minimize/maximize hints stay intact.
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.FramelessWindowHint)
        self.setMinimumSize(MIN_WIDTH, MIN_HEIGHT)
        self.resize(960, 580)
        self.setAcceptDrops(True)
        self.setStyleSheet(APP_QSS)

        self._duration = 0.0
        self._is_seeking = False
        self._is_adjusting_volume = False
        self._dialog_open = False
        self._has_media = False
        self._is_playing = False
        self._media_kind = "video"
        self._current_path = ""
        self._current_index = -1
        self._queue_len = 0
        self._meta_cache: dict[str, tuple[str, str]] = {}
        self._queue_open = False
        self._was_maximized = False
        self._restore_maximized = False
        self._transitioning = False
        self._pending_fullscreen_target: bool | None = None
        self._cursor_hidden = False
        self._bars_target_visible = True
        self._last_mouse_pos = QCursor.pos()
        self._slider_style = _AbsoluteSliderStyle()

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
        self._signals.media_kind_changed.connect(self._on_media_kind_ui)
        self._signals.metadata_changed.connect(self._on_metadata_ui)
        self._signals.ended.connect(self._on_ended_ui)
        self._signals.queue_changed.connect(self._on_queue_changed_ui)
        self._signals.index_changed.connect(self._on_index_changed_ui)

        self._engine = PlayerEngine()
        self._engine.on_position = self._signals.position_changed.emit
        self._engine.on_duration = self._signals.duration_changed.emit
        self._engine.on_playing = self._signals.playing_changed.emit
        self._engine.on_title = self._signals.title_changed.emit
        self._engine.on_volume = self._signals.volume_changed.emit
        self._engine.on_media_kind = self._signals.media_kind_changed.emit
        self._engine.on_metadata = self._signals.metadata_changed.emit
        self._engine.on_ended = self._signals.ended.emit
        self._engine.on_queue_changed = self._signals.queue_changed.emit
        self._engine.on_index_changed = self._signals.index_changed.emit

        self._build_ui()
        self._setup_animations()
        self._bind_shortcuts()

        # App-wide filter handles edge resize, title drag, double-click, and hover tracking.
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

        self._on_volume_ui(self._engine.get_volume())
        self._sync_repeat_button()
        self._update_nav_buttons()

        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.setInterval(AUTOHIDE_DELAY_MS)
        self._hide_timer.timeout.connect(self._animate_hide)

        self._fs_reveal_timer = QTimer(self)
        self._fs_reveal_timer.setSingleShot(True)
        self._fs_reveal_timer.setInterval(FULLSCREEN_REVEAL_MS)
        self._fs_reveal_timer.timeout.connect(self._show_controls)

        # Safety fallback if X11 never delivers WindowStateChange during fullscreen toggle.
        self._fs_fallback_timer = QTimer(self)
        self._fs_fallback_timer.setSingleShot(True)
        self._fs_fallback_timer.setInterval(600)
        self._fs_fallback_timer.timeout.connect(self._finish_fullscreen_transition)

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
        self._queue_panel.play_requested.connect(self._engine.play_index)
        self._queue_panel.remove_requested.connect(self._engine.remove_at)
        self._queue_panel.move_requested.connect(self._engine.move)
        self._queue_panel.clear_requested.connect(self._engine.clear_queue)

        self._title_bar = QWidget(self._stage)
        self._title_bar.setObjectName("titleBar")
        self._title_bar.setFixedHeight(32)
        self._title_bar.setMouseTracking(True)
        title_layout = QHBoxLayout(self._title_bar)
        title_layout.setContentsMargins(12, 0, 0, 0)
        title_layout.setSpacing(0)

        self._title_label = QLabel("No media loaded", self._title_bar)
        self._title_label.setObjectName("titleLabel")
        self._title_label.setMinimumWidth(0)
        self._title_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        # Let drags and double-clicks on the title text pass through to the title bar.
        self._title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        title_layout.addWidget(self._title_label, stretch=1)

        self._min_btn = QPushButton("−", self._title_bar)
        self._min_btn.setObjectName("titleBtn")
        self._min_btn.setFixedSize(38, 32)
        self._min_btn.setMouseTracking(True)
        self._min_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._min_btn.clicked.connect(self.showMinimized)
        title_layout.addWidget(self._min_btn)

        self._max_btn = QPushButton("□", self._title_bar)
        self._max_btn.setObjectName("titleBtn")
        self._max_btn.setFixedSize(38, 32)
        self._max_btn.setMouseTracking(True)
        self._max_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._max_btn.clicked.connect(self._toggle_maximize)
        title_layout.addWidget(self._max_btn)

        self._close_btn = QPushButton("×", self._title_bar)
        self._close_btn.setObjectName("closeBtn")
        self._close_btn.setFixedSize(40, 32)
        self._close_btn.setMouseTracking(True)
        self._close_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._close_btn.clicked.connect(self.close)
        title_layout.addWidget(self._close_btn)

        self._controls_bar = QWidget(self._stage)
        self._controls_bar.setObjectName("controlsBar")
        self._controls_bar.setMouseTracking(True)
        controls_layout = QVBoxLayout(self._controls_bar)
        controls_layout.setContentsMargins(16, 14, 16, 14)
        controls_layout.setSpacing(8)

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
        buttons_row.setSpacing(6)

        self._open_btn = QPushButton("Open", self._controls_bar)
        self._open_btn.setMouseTracking(True)
        self._open_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._open_btn.clicked.connect(self._open_file_dialog)
        buttons_row.addWidget(self._open_btn)

        self._prev_btn = QPushButton("Prev", self._controls_bar)
        self._prev_btn.setMouseTracking(True)
        self._prev_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._prev_btn.clicked.connect(self._engine.previous)
        buttons_row.addWidget(self._prev_btn)

        self._play_btn = QPushButton("Play", self._controls_bar)
        self._play_btn.setMouseTracking(True)
        self._play_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._play_btn.clicked.connect(self._engine_toggle_pause)
        buttons_row.addWidget(self._play_btn)

        self._next_btn = QPushButton("Next", self._controls_bar)
        self._next_btn.setMouseTracking(True)
        self._next_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._next_btn.clicked.connect(self._engine.next)
        buttons_row.addWidget(self._next_btn)

        buttons_row.addStretch(1)

        self._repeat_btn = QPushButton("↻", self._controls_bar)
        self._repeat_btn.setObjectName("repeatBtn")
        self._repeat_btn.setMouseTracking(True)
        self._repeat_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._repeat_btn.clicked.connect(self._cycle_repeat)
        buttons_row.addWidget(self._repeat_btn)

        self._queue_btn = QPushButton("Queue", self._controls_bar)
        self._queue_btn.setMouseTracking(True)
        self._queue_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._queue_btn.clicked.connect(self._toggle_queue_panel)
        buttons_row.addWidget(self._queue_btn)

        vol_label = QLabel("Vol", self._controls_bar)
        vol_label.setObjectName("timeLabel")
        buttons_row.addWidget(vol_label)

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

        self._queue_panel.raise_()
        self._title_bar.raise_()
        self._controls_bar.raise_()

    def _setup_animations(self) -> None:
        self._title_opacity = QGraphicsOpacityEffect(self._title_bar)
        self._title_opacity.setOpacity(1.0)
        self._title_bar.setGraphicsEffect(self._title_opacity)

        self._controls_opacity = QGraphicsOpacityEffect(self._controls_bar)
        self._controls_opacity.setOpacity(1.0)
        self._controls_bar.setGraphicsEffect(self._controls_opacity)

        self._title_opacity_anim = QPropertyAnimation(self._title_opacity, b"opacity", self)
        self._controls_opacity_anim = QPropertyAnimation(self._controls_opacity, b"opacity", self)
        self._title_pos_anim = QPropertyAnimation(self._title_bar, b"pos", self)
        self._controls_pos_anim = QPropertyAnimation(self._controls_bar, b"pos", self)

        self._anim_group = QParallelAnimationGroup(self)
        self._anim_group.addAnimation(self._title_opacity_anim)
        self._anim_group.addAnimation(self._controls_opacity_anim)
        self._anim_group.addAnimation(self._title_pos_anim)
        self._anim_group.addAnimation(self._controls_pos_anim)
        self._anim_group.finished.connect(self._on_anim_finished)

        self._queue_opacity = QGraphicsOpacityEffect(self._queue_panel)
        self._queue_opacity.setOpacity(0.0)
        self._queue_panel.setGraphicsEffect(self._queue_opacity)

        self._queue_opacity_anim = QPropertyAnimation(self._queue_opacity, b"opacity", self)
        self._queue_pos_anim = QPropertyAnimation(self._queue_panel, b"pos", self)

        self._queue_anim_group = QParallelAnimationGroup(self)
        self._queue_anim_group.addAnimation(self._queue_opacity_anim)
        self._queue_anim_group.addAnimation(self._queue_pos_anim)
        self._queue_anim_group.finished.connect(self._on_queue_anim_finished)

    def _bind_shortcuts(self) -> None:
        QShortcut(QKeySequence(Qt.Key.Key_Space), self, self._engine_toggle_pause)
        QShortcut(QKeySequence(Qt.Key.Key_O), self, self._open_file_dialog)
        QShortcut(QKeySequence(Qt.Key.Key_Left), self, lambda: self._engine.seek_by(-5))
        QShortcut(QKeySequence(Qt.Key.Key_Right), self, lambda: self._engine.seek_by(5))
        QShortcut(QKeySequence(Qt.Key.Key_Up), self, lambda: self._adjust_volume(5))
        QShortcut(QKeySequence(Qt.Key.Key_Down), self, lambda: self._adjust_volume(-5))
        QShortcut(QKeySequence(Qt.Key.Key_F11), self, self._toggle_fullscreen)
        QShortcut(QKeySequence(Qt.Key.Key_N), self, self._engine.next)
        QShortcut(QKeySequence(Qt.Key.Key_P), self, self._engine.previous)
        QShortcut(QKeySequence(Qt.Key.Key_R), self, self._cycle_repeat)
        QShortcut(QKeySequence(Qt.Key.Key_Q), self, self._toggle_queue_panel)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, self._close_queue_panel)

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
        elif self._queue_open:
            self._queue_panel.move(queue_rest)
        else:
            self._queue_panel.move(queue_hidden)

    def _update_margins(self) -> None:
        m = 0 if (self.isMaximized() or self.isFullScreen()) else RESIZE_MARGIN
        self._root_layout.setContentsMargins(m, m, m, m)

    def _toggle_maximize(self) -> None:
        if self.isFullScreen():
            return
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def _hide_bars_instantly(self) -> None:
        self._anim_group.stop()
        self._hide_timer.stop()
        self._bars_target_visible = False
        self._title_opacity.setOpacity(0.0)
        self._controls_opacity.setOpacity(0.0)
        self._title_bar.hide()
        self._controls_bar.hide()
        self._cursor_hidden = False
        self._stage.unsetCursor()
        self._video_frame.unsetCursor()
        self.unsetCursor()

    def _finish_fullscreen_transition(self) -> None:
        if not self._transitioning:
            return
        self._fs_fallback_timer.stop()
        self._pending_fullscreen_target = None
        self._transitioning = False
        if self._restore_maximized:
            self._restore_maximized = False
            self._root_layout.setContentsMargins(0, 0, 0, 0)
            self.showMaximized()
        else:
            self._update_margins()
        self._fs_reveal_timer.start()

    def _toggle_fullscreen(self) -> None:
        if self._transitioning:
            return
        # Set _transitioning first so synchronous Leave events on hide cannot re-show bars.
        self._transitioning = True
        self._fs_reveal_timer.stop()
        self._fs_fallback_timer.stop()
        self._hide_bars_instantly()

        entering = not self.isFullScreen()
        self._pending_fullscreen_target = entering

        if entering:
            self._was_maximized = self.isMaximized()
            self._restore_maximized = False
            self._root_layout.setContentsMargins(0, 0, 0, 0)
            self.showFullScreen()
        else:
            # Never jump directly from fullscreen to maximized; exit via showNormal() first.
            self._restore_maximized = self._was_maximized
            self.showNormal()

        self._fs_fallback_timer.start()

    def _resize_edges_at(self, global_pos: QPoint) -> Qt.Edge:
        if self.isMaximized() or self.isFullScreen():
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
            and not self._queue_open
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

        was_hidden = self._title_bar.isHidden() and self._controls_bar.isHidden()
        self._anim_group.stop()

        if was_hidden:
            self._title_opacity.setOpacity(0.0)
            self._controls_opacity.setOpacity(0.0)
            self._title_bar.move(title_hidden)
            self._controls_bar.move(controls_hidden)

        self._title_bar.show()
        self._controls_bar.show()
        self._queue_panel.raise_()
        self._title_bar.raise_()
        self._controls_bar.raise_()

        for anim, start_val, end_val in (
            (self._title_opacity_anim, self._title_opacity.opacity(), 1.0),
            (self._controls_opacity_anim, self._controls_opacity.opacity(), 1.0),
            (self._title_pos_anim, self._title_bar.pos(), title_rest),
            (self._controls_pos_anim, self._controls_bar.pos(), controls_rest),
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
        self._anim_group.stop()

        for anim, start_val, end_val in (
            (self._title_opacity_anim, self._title_opacity.opacity(), 0.0),
            (self._controls_opacity_anim, self._controls_opacity.opacity(), 0.0),
            (self._title_pos_anim, self._title_bar.pos(), title_hidden),
            (self._controls_pos_anim, self._controls_bar.pos(), controls_hidden),
        ):
            anim.setDuration(HIDE_ANIM_MS)
            anim.setEasingCurve(QEasingCurve.Type.InCubic)
            anim.setStartValue(start_val)
            anim.setEndValue(end_val)

        self._anim_group.start()

    def _on_anim_finished(self) -> None:
        if self._bars_target_visible:
            return
        self._title_bar.hide()
        self._controls_bar.hide()
        self._cursor_hidden = True
        self.setCursor(Qt.CursorShape.BlankCursor)
        self._stage.setCursor(Qt.CursorShape.BlankCursor)
        self._video_frame.setCursor(Qt.CursorShape.BlankCursor)

    def _toggle_queue_panel(self) -> None:
        if self._queue_open:
            self._close_queue_panel()
        else:
            self._open_queue_panel()

    def _open_queue_panel(self) -> None:
        if self._queue_open:
            return
        self._queue_open = True
        self._show_controls()
        self._update_autohide()

        queue_rest, queue_hidden, pw, ph = self._queue_panel_positions()
        self._queue_panel.resize(pw, ph)
        was_hidden = self._queue_panel.isHidden()
        self._queue_anim_group.stop()

        if was_hidden:
            self._queue_opacity.setOpacity(0.0)
            self._queue_panel.move(queue_hidden)

        self._queue_panel.show()
        self._queue_panel.raise_()
        self._title_bar.raise_()
        self._controls_bar.raise_()

        for anim, start_val, end_val in (
            (self._queue_opacity_anim, self._queue_opacity.opacity(), 1.0),
            (self._queue_pos_anim, self._queue_panel.pos(), queue_rest),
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
        _rest, queue_hidden, _pw, _ph = self._queue_panel_positions()
        self._queue_anim_group.stop()

        for anim, start_val, end_val in (
            (self._queue_opacity_anim, self._queue_opacity.opacity(), 0.0),
            (self._queue_pos_anim, self._queue_panel.pos(), queue_hidden),
        ):
            anim.setDuration(HIDE_ANIM_MS)
            anim.setEasingCurve(QEasingCurve.Type.InCubic)
            anim.setStartValue(start_val)
            anim.setEndValue(end_val)

        self._queue_anim_group.start()
        self._update_autohide()

    def _on_queue_anim_finished(self) -> None:
        if not self._queue_open:
            self._queue_panel.hide()

    def _engine_toggle_pause(self) -> None:
        self._engine.toggle_pause()

    def _cycle_repeat(self) -> None:
        current = self._engine.get_repeat()
        idx = REPEAT_MODES.index(current) if current in REPEAT_MODES else 0
        next_mode = REPEAT_MODES[(idx + 1) % len(REPEAT_MODES)]
        self._engine.set_repeat(next_mode)
        self._sync_repeat_button()
        self._update_nav_buttons()

    def _sync_repeat_button(self) -> None:
        mode = self._engine.get_repeat()
        self._repeat_btn.setText("↻1" if mode == "one" else "↻")
        self._repeat_btn.setProperty("repeatActive", "false" if mode == "off" else "true")
        self._repeat_btn.setToolTip(f"Repeat: {mode.capitalize()}")
        self._repeat_btn.style().unpolish(self._repeat_btn)
        self._repeat_btn.style().polish(self._repeat_btn)

    def _update_nav_buttons(self) -> None:
        repeat = self._engine.get_repeat()
        has_prev = self._current_index >= 0 and self._queue_len > 0
        has_next = (
            self._current_index >= 0
            and self._queue_len > 0
            and (self._current_index + 1 < self._queue_len or repeat == "all")
        )
        self._prev_btn.setEnabled(has_prev)
        self._next_btn.setEnabled(has_next)

    def _open_file_dialog(self) -> None:
        shift_on_open = bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier)
        self._dialog_open = True
        self._update_autohide()
        try:
            paths, _ = QFileDialog.getOpenFileNames(self, "Open Media")
        finally:
            self._dialog_open = False
            self._update_autohide()
        shift_on_close = bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier)
        media_paths = _collect_media_paths(paths)
        if media_paths:
            self._add_paths(media_paths, enqueue=shift_on_open or shift_on_close)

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

    def _adjust_volume(self, delta: int) -> None:
        new_vol = max(0, min(100, self._volume_slider.value() + delta))
        # Update slider immediately so rapid Up/Down presses stack without waiting for mpv round-trip.
        self._volume_slider.blockSignals(True)
        self._volume_slider.setValue(new_vol)
        self._volume_slider.blockSignals(False)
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
            self._current_time_label.setText(_format_time(self._duration * (value / 1000.0)))

    def _on_seek_value_changed(self, value: int) -> None:
        if self._is_seeking:
            self._on_seek_moved(value)

    def _on_seek_released(self) -> None:
        self._is_seeking = False
        if self._duration > 0:
            max_target = max(0.0, self._duration - 0.5) if self._duration > 0.5 else self._duration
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
        self._engine.set_volume(value)

    def _on_position_ui(self, seconds: float) -> None:
        if self._is_seeking:
            return
        self._current_time_label.setText(_format_time(seconds))
        if self._duration > 0:
            pos = int(max(0.0, min(1000.0, (seconds / self._duration) * 1000.0)))
            self._seek_slider.blockSignals(True)
            self._seek_slider.setValue(pos)
            self._seek_slider.blockSignals(False)
        else:
            self._seek_slider.blockSignals(True)
            self._seek_slider.setValue(0)
            self._seek_slider.blockSignals(False)

    def _on_duration_ui(self, seconds: float) -> None:
        self._duration = max(0.0, seconds)
        self._total_time_label.setText(_format_time(self._duration))
        self._update_seek_enabled()

    def _on_playing_ui(self, playing: bool) -> None:
        if playing:
            self._has_media = True
            if not self._current_path:
                self._current_path = self._engine.get_path() or ""
        self._is_playing = playing
        self._play_btn.setText("Pause" if playing else "Play")
        self._update_seek_enabled()
        self._update_autohide()

    def _on_title_ui(self, title: str) -> None:
        self._title_label.setText(title)
        self.setWindowTitle(title)

    def _on_volume_ui(self, volume: float) -> None:
        if self._is_adjusting_volume:
            return
        # Block signals so engine feedback never echoes back into set_volume().
        self._volume_slider.blockSignals(True)
        self._volume_slider.setValue(round(max(0.0, min(100.0, volume))))
        self._volume_slider.blockSignals(False)

    def _on_media_kind_ui(self, kind: str) -> None:
        self._media_kind = kind
        if kind == "audio":
            self._video_frame.set_has_media(False)
            path = self._current_path or self._engine.get_path() or ""
            pixmap: QPixmap | None = None
            if path:
                art_bytes = find_artwork(path)
                if art_bytes:
                    candidate = QPixmap()
                    if candidate.loadFromData(art_bytes):
                        pixmap = candidate
            self._audio_view.set_artwork(pixmap)
            self._stack.setCurrentWidget(self._audio_view)
        else:
            self._audio_view.set_artwork(None)
            self._video_frame.set_has_media(True)
            self._stack.setCurrentWidget(self._video_frame)
        self._queue_panel.raise_()
        self._title_bar.raise_()
        self._controls_bar.raise_()
        self._update_autohide()

    def _on_metadata_ui(self, metadata: dict) -> None:
        fallback = Path(self._current_path).name if self._current_path else ""
        raw_title = metadata.get("title", "")
        title = raw_title or fallback
        artist = metadata.get("artist", "")
        album = metadata.get("album", "")
        self._audio_view.set_metadata(title, artist, album)
        self._title_label.setText(title)
        self.setWindowTitle(title)
        if self._current_path and (raw_title or artist):
            self._meta_cache[self._current_path] = (raw_title, artist)
            self._queue_panel.update_row_metadata(self._current_index, raw_title, artist)

    def _on_queue_changed_ui(self, paths: list) -> None:
        self._queue_len = len(paths)
        path_set = set(paths)
        self._meta_cache = {k: v for k, v in self._meta_cache.items() if k in path_set}
        self._queue_panel.rebuild(paths, self._current_index, self._meta_cache)
        self._update_nav_buttons()

    def _on_index_changed_ui(self, index: int, path: str) -> None:
        self._current_index = index
        self._current_path = path
        self._queue_panel.set_current_index(index)
        self._update_nav_buttons()

    def _on_ended_ui(self, _reason: str) -> None:
        self._has_media = False
        self._is_playing = False
        self._current_path = ""
        self._duration = 0.0
        self._media_kind = "video"
        self._video_frame.set_has_media(False)
        self._stack.setCurrentWidget(self._video_frame)
        self._queue_panel.raise_()
        self._title_bar.raise_()
        self._controls_bar.raise_()
        self._title_label.setText("")
        self.setWindowTitle("")
        self._audio_view.set_artwork(None)
        self._audio_view.set_metadata("", "", "")
        self._seek_slider.blockSignals(True)
        self._seek_slider.setValue(0)
        self._seek_slider.blockSignals(False)
        self._current_time_label.setText("00:00")
        self._total_time_label.setText("00:00")
        self._play_btn.setText("Play")
        self._update_seek_enabled()
        self._update_nav_buttons()
        self._update_autohide()

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if not isinstance(obj, QWidget) or obj.window() is not self:
            return super().eventFilter(obj, event)

        etype = event.type()
        if etype == QEvent.Type.Resize and obj is self._stage:
            self._position_bars()
        elif etype in (QEvent.Type.Enter, QEvent.Type.Leave) and obj in (
            self,
            self._title_bar,
            self._controls_bar,
        ):
            if self._transitioning:
                return super().eventFilter(obj, event)
            self._update_autohide()
        elif etype == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            gpos = event.globalPosition().toPoint()
            edges = self._resize_edges_at(gpos)
            if edges:
                self._drag_mode = "resize"
                self._drag_edges = edges
                self._drag_start_pos = gpos
                self._drag_start_geom = self.geometry()
                self._update_autohide()
                return True
            if obj in (self._video_frame, self._audio_view) and self._queue_open:
                self._close_queue_panel()
                return True
            if obj is self._title_bar:
                if not (self.isMaximized() or self.isFullScreen()):
                    # Defer move until pointer exceeds 4px so double-click maximize stays clean.
                    self._drag_mode = "move_pending"
                    self._drag_start_pos = gpos
                    self._drag_start_geom = self.geometry()
                return True
        elif etype == QEvent.Type.MouseMove:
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
                self._drag_mode = None
                self._drag_edges = Qt.Edge(0)
                self._update_autohide()
                return True
        elif etype == QEvent.Type.MouseButtonDblClick and event.button() == Qt.MouseButton.LeftButton:
            self._drag_mode = None
            if obj is self._title_bar and not self._resize_edges_at(event.globalPosition().toPoint()):
                self._toggle_maximize()
                return True
            if obj in (self._video_frame, self._audio_view):
                self._toggle_fullscreen()
                return True

        return super().eventFilter(obj, event)

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.WindowStateChange:
            self._max_btn.setText("❐" if self.isMaximized() else "□")
            if (
                self._transitioning
                and self._pending_fullscreen_target is not None
                and self.isFullScreen() == self._pending_fullscreen_target
            ):
                self._finish_fullscreen_transition()
            elif not self._transitioning:
                self._update_margins()
        super().changeEvent(event)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        for url in event.mimeData().urls():
            if url.isLocalFile():
                p = Path(url.toLocalFile())
                if p.is_dir() or _is_media_file(p):
                    event.acceptProposedAction()
                    return

    def dropEvent(self, event: QDropEvent) -> None:
        raw_paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        media_paths = _collect_media_paths(raw_paths)
        if not media_paths:
            return
        enqueue = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        self._add_paths(media_paths, enqueue=enqueue)
        event.acceptProposedAction()

    def closeEvent(self, event) -> None:
        self._hide_timer.stop()
        self._fs_reveal_timer.stop()
        self._fs_fallback_timer.stop()
        self._anim_group.stop()
        self._queue_anim_group.stop()
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        self._video_frame.shutdown_gl()
        super().closeEvent(event)
