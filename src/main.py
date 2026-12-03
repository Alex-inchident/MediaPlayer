import os
import sys

# Force X11 backend before importing PySide6 because libmpv wid embedding requires X11.
os.environ.setdefault("QT_QPA_PLATFORM", "xcb")

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

from ui import PlayerWindow


def main() -> int:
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
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
