import os
import sys

# Force X11 backend before importing PySide6 because libmpv wid embedding requires X11.
os.environ.setdefault("QT_QPA_PLATFORM", "xcb")

from PySide6.QtGui import QColor, QPalette, QSurfaceFormat
from PySide6.QtWidgets import QApplication

from ui import PlayerWindow, collect_media_paths


def main() -> int:
    fmt = QSurfaceFormat()
    # Let the X11 compositor handle display vsync instead of blocking Qt's UI thread in swapBuffers.
    fmt.setSwapInterval(0)
    fmt.setVersion(3, 3)
    fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
    QSurfaceFormat.setDefaultFormat(fmt)

    app = QApplication(sys.argv)
    # Fusion avoids native desktop theme overrides that reintroduce gray OS chrome.
    app.setStyle("Fusion")

    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor("#000000"))
    palette.setColor(QPalette.ColorRole.WindowText, QColor("#ffffff"))
    palette.setColor(QPalette.ColorRole.Base, QColor("#000000"))
    palette.setColor(QPalette.ColorRole.Text, QColor("#ffffff"))
    palette.setColor(QPalette.ColorRole.Button, QColor("#000000"))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor("#ffffff"))
    app.setPalette(palette)

    window = PlayerWindow()
    window.show()

    if len(sys.argv) > 1:
        media_paths = collect_media_paths(sys.argv[1:])
        if media_paths:
            from_folder = any(os.path.isdir(p) for p in sys.argv[1:])
            window.open_paths(media_paths, from_folder=from_folder)

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
