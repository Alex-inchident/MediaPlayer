from PySide6.QtCore import QByteArray, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication

COLOR_DEFAULT = "#e8e8e8"
COLOR_MUTED = "#8a8a8a"
COLOR_ACTIVE = "#ffffff"

# Lucide-style 24x24 line paths; stroke color is injected per render call.
_SVG_PATHS: dict[str, str] = {
    "open": (
        '<path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9'
        'L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/>'
    ),
    "play": '<polygon points="6 3 20 12 6 21 6 3"/>',
    "pause": (
        '<rect x="14" y="4" width="4" height="16" rx="1"/>'
        '<rect x="6" y="4" width="4" height="16" rx="1"/>'
    ),
    "previous": (
        '<polygon points="19 20 9 12 19 4 19 20"/>'
        '<line x1="5" y1="19" x2="5" y2="5"/>'
    ),
    "next": (
        '<polygon points="5 4 15 12 5 20 5 4"/>'
        '<line x1="19" y1="5" x2="19" y2="19"/>'
    ),
    "repeat": (
        '<path d="m17 2 4 4-4 4"/>'
        '<path d="M3 11v-1a4 4 0 0 1 4-4h14"/>'
        '<path d="m7 22-4-4 4-4"/>'
        '<path d="M21 13v1a4 4 0 0 1-4 4H3"/>'
    ),
    "repeat-one": (
        '<path d="m17 2 4 4-4 4"/>'
        '<path d="M3 11v-1a4 4 0 0 1 4-4h14"/>'
        '<path d="m7 22-4-4 4-4"/>'
        '<path d="M21 13v1a4 4 0 0 1-4 4H3"/>'
        '<path d="M11 10h1v4"/>'
    ),
    "shuffle": (
        '<path d="m18 14 4 4-4 4"/>'
        '<path d="m18 2 4 4-4 4"/>'
        '<path d="M2 18h1.973a4 4 0 0 0 3.3-1.7l5.454-8.6a4 4 0 0 1 3.3-1.7H22"/>'
        '<path d="M2 6h1.972a4 4 0 0 1 3.6 2.2"/>'
        '<path d="M22 18h-6.041a4 4 0 0 1-3.3-1.8l-.359-.45"/>'
    ),
    "queue": (
        '<line x1="8" y1="6" x2="21" y2="6"/>'
        '<line x1="8" y1="12" x2="21" y2="12"/>'
        '<line x1="8" y1="18" x2="21" y2="18"/>'
        '<line x1="3" y1="6" x2="3.01" y2="6"/>'
        '<line x1="3" y1="12" x2="3.01" y2="12"/>'
        '<line x1="3" y1="18" x2="3.01" y2="18"/>'
    ),
    "tracks": (
        '<rect width="18" height="14" x="3" y="5" rx="2" ry="2"/>'
        '<path d="M7 15h4M15 15h2M7 11h2M13 11h4"/>'
    ),
    "picture": (
        '<circle cx="12" cy="12" r="4"/>'
        '<path d="M12 2v2"/>'
        '<path d="M12 20v2"/>'
        '<path d="m4.93 4.93 1.41 1.41"/>'
        '<path d="m17.66 17.66 1.41 1.41"/>'
        '<path d="M2 12h2"/>'
        '<path d="M20 12h2"/>'
        '<path d="m6.34 17.66-1.41 1.41"/>'
        '<path d="m19.07 4.93-1.41 1.41"/>'
    ),
    "fullscreen": (
        '<path d="M8 3H5a2 2 0 0 0-2 2v3"/>'
        '<path d="M21 8V5a2 2 0 0 0-2-2h-3"/>'
        '<path d="M3 16v3a2 2 0 0 0 2 2h3"/>'
        '<path d="M16 21h3a2 2 0 0 0 2-2v-3"/>'
    ),
    "exit-fullscreen": (
        '<path d="M8 3v3a2 2 0 0 1-2 2H3"/>'
        '<path d="M21 8h-3a2 2 0 0 1-2-2V3"/>'
        '<path d="M3 16h3a2 2 0 0 1 2 2v3"/>'
        '<path d="M16 21v-3a2 2 0 0 1 2-2h3"/>'
    ),
    "volume-low": (
        '<polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/>'
        '<path d="M15.54 8.46a5 5 0 0 1 0 7.07"/>'
    ),
    "volume-high": (
        '<polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/>'
        '<path d="M15.54 8.46a5 5 0 0 1 0 7.07"/>'
        '<path d="M19.07 4.93a10 10 0 0 1 0 14.14"/>'
    ),
    "volume-muted": (
        '<polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/>'
        '<line x1="22" y1="9" x2="16" y2="15"/>'
        '<line x1="16" y1="9" x2="22" y2="15"/>'
    ),
    "minimize": '<line x1="5" y1="12" x2="19" y2="12"/>',
    "maximize": '<rect x="5" y="5" width="14" height="14" rx="1.5"/>',
    "restore": (
        '<rect x="5" y="8" width="11" height="11" rx="1.5"/>'
        '<path d="M8 8V6.5A1.5 1.5 0 0 1 9.5 5H17.5A1.5 1.5 0 0 1 19 6.5V14.5A1.5 1.5 0 0 1 17.5 16H16"/>'
    ),
    "close": (
        '<path d="M18 6 6 18"/>'
        '<path d="m6 6 12 12"/>'
    ),
    "plus": (
        '<path d="M5 12h14"/>'
        '<path d="M12 5v14"/>'
    ),
    "minus": '<path d="M5 12h14"/>',
    "music-note": (
        '<path d="M9 18V5l12-2v13"/>'
        '<circle cx="6" cy="18" r="3"/>'
        '<circle cx="18" cy="16" r="3"/>'
    ),
    "keyboard": (
        '<rect width="20" height="16" x="2" y="4" rx="2"/>'
        '<path d="M6 8h.01"/><path d="M10 8h.01"/><path d="M14 8h.01"/><path d="M18 8h.01"/>'
        '<path d="M8 12h.01"/><path d="M12 12h.01"/><path d="M16 12h.01"/>'
        '<path d="M7 16h10"/>'
    ),
}

_PIXMAP_CACHE: dict[tuple[str, str, int, float, float], QPixmap] = {}
_ICON_CACHE: dict[tuple[str, str, int, float], QIcon] = {}


def _resolve_dpr(dpr: float | None) -> float:
    if dpr is not None and dpr > 0:
        return round(float(dpr), 2)
    app = QApplication.instance()
    if app is not None:
        screen = app.primaryScreen()
        if screen is not None:
            return round(float(screen.devicePixelRatio()), 2)
    return 1.0


def pixmap(
    name: str,
    color: str = COLOR_DEFAULT,
    size: int = 20,
    dpr: float | None = None,
    opacity: float = 1.0,
) -> QPixmap:
    body = _SVG_PATHS.get(name)
    if body is None:
        raise KeyError(f"Unknown icon: {name}")

    eff_dpr = _resolve_dpr(dpr)
    eff_opacity = round(max(0.0, min(1.0, float(opacity))), 2)
    key = (name, color, int(size), eff_dpr, eff_opacity)
    cached = _PIXMAP_CACHE.get(key)
    if cached is not None:
        return cached

    if eff_opacity < 1.0:
        base = pixmap(name, color, size, dpr=eff_dpr, opacity=1.0)
        pm = QPixmap(base.size())
        pm.setDevicePixelRatio(eff_dpr)
        pm.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pm)
        painter.setOpacity(eff_opacity)
        painter.drawPixmap(0, 0, base)
        painter.end()
        _PIXMAP_CACHE[key] = pm
        return pm

    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
        f'fill="none" stroke="{color}" stroke-width="1.75" '
        f'stroke-linecap="round" stroke-linejoin="round">{body}</svg>'
    )
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    px_size = max(1, int(round(size * eff_dpr)))
    pm = QPixmap(px_size, px_size)
    pm.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    renderer.render(painter)
    painter.end()

    # Set DPR after painting so Qt draws physical px_size directly into the logical size rect.
    pm.setDevicePixelRatio(eff_dpr)
    _PIXMAP_CACHE[key] = pm
    return pm


def icon(
    name: str,
    color: str = COLOR_DEFAULT,
    size: int = 20,
    dpr: float | None = None,
) -> QIcon:
    eff_dpr = _resolve_dpr(dpr)
    key = (name, color, int(size), eff_dpr)
    cached = _ICON_CACHE.get(key)
    if cached is not None:
        return cached

    qicon = QIcon()
    # Populate both requested DPR and 2x so icons stay crisp across scale factors.
    dprs = (eff_dpr,) if eff_dpr >= 2.0 else (eff_dpr, 2.0)
    for scale in dprs:
        qicon.addPixmap(pixmap(name, color, size, dpr=scale, opacity=1.0), QIcon.Mode.Normal)
        qicon.addPixmap(pixmap(name, color, size, dpr=scale, opacity=0.4), QIcon.Mode.Disabled)

    _ICON_CACHE[key] = qicon
    return qicon
