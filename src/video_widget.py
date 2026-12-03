from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QOpenGLContext
from PySide6.QtOpenGLWidgets import QOpenGLWidget

from engine import PlayerEngine

GL_COLOR_BUFFER_BIT = 0x00004000


class VideoWidget(QOpenGLWidget):
    # Marshal mpv render update notifications from mpv's thread onto Qt's main thread.
    _frame_ready = Signal()

    def __init__(self, engine: PlayerEngine, parent=None) -> None:
        super().__init__(parent)
        self._engine = engine
        self._has_media = False
        self._gl_ready = False
        self._frame_ready.connect(self.update, Qt.ConnectionType.QueuedConnection)

    def set_has_media(self, has_media: bool) -> None:
        self._has_media = has_media
        self.update()

    def initializeGL(self) -> None:
        ctx = QOpenGLContext.currentContext()
        if ctx is None:
            return
        # Prevent duplicate cleanup signals if initializeGL runs again on the same context.
        ctx.aboutToBeDestroyed.connect(self._cleanup_gl, Qt.ConnectionType.UniqueConnection)
        self._engine.create_render_context(
            lambda name: int(ctx.getProcAddress(name)),
            self._frame_ready.emit,
        )
        self._gl_ready = True

    def paintGL(self) -> None:
        ctx = QOpenGLContext.currentContext()
        if ctx is not None:
            funcs = ctx.functions()
            funcs.glClearColor(0.0, 0.0, 0.0, 1.0)
            funcs.glClear(GL_COLOR_BUFFER_BIT)

        if not self._has_media:
            return

        dpr = self.devicePixelRatioF()
        width = max(1, int(round(self.width() * dpr)))
        height = max(1, int(round(self.height() * dpr)))
        self._engine.render(self.defaultFramebufferObject(), width, height)

    def _cleanup_gl(self) -> None:
        if not self._gl_ready:
            return
        self._gl_ready = False
        self.makeCurrent()
        self._engine.free_render_context()
        self.doneCurrent()

    def shutdown_gl(self) -> None:
        # Disconnect signal and free GL context before window teardown completes.
        self._gl_ready = False
        try:
            self._frame_ready.disconnect(self.update)
        except RuntimeError:
            pass
        self.makeCurrent()
        self._engine.shutdown()
        self.doneCurrent()
