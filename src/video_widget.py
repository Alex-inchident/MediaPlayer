import time
from collections import deque

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QOpenGLContext
from PySide6.QtOpenGLWidgets import QOpenGLWidget

from engine import PlayerEngine

GL_COLOR_BUFFER_BIT = 0x00004000
GL_RENDERER = 0x1F01
GL_VERSION = 0x1F02


class VideoWidget(QOpenGLWidget):
    # Marshal mpv render update notifications from mpv's thread onto Qt's main thread.
    _frame_ready = Signal()
    gl_initialized = Signal()

    def __init__(self, engine: PlayerEngine, parent=None) -> None:
        super().__init__(parent)
        self._engine = engine
        self._has_media = False
        self._gl_ready = False
        self._redraw_paused = False
        self._pending_frame = False
        self._has_rendered_frame = False
        self._cleared_black = False
        self._last_fbo = 0
        self._last_render_size = (0, 0)
        self._last_logical_size = (0, 0)
        self._last_dpr = 0.0
        self._report_swap_pending = False
        self._perf_enabled = False
        self._gl_renderer = "unknown"
        self._gl_version = "unknown"
        self._paintgl_samples: deque[tuple[float, float]] = deque()
        self.setUpdateBehavior(QOpenGLWidget.UpdateBehavior.PartialUpdate)
        self._frame_ready.connect(self._on_frame_ready, Qt.ConnectionType.QueuedConnection)
        self.frameSwapped.connect(self._on_frame_swapped)

    def _on_frame_swapped(self) -> None:
        if self._gl_ready and self._report_swap_pending:
            self._report_swap_pending = False
            self._engine.report_swap()

    def set_perf_enabled(self, enabled: bool) -> None:
        self._perf_enabled = bool(enabled)
        if not self._perf_enabled:
            self._paintgl_samples.clear()

    def get_gl_info(self) -> tuple[str, str]:
        return self._gl_renderer, self._gl_version

    def drain_paintgl_samples(self) -> list[tuple[float, float]]:
        samples = list(self._paintgl_samples)
        self._paintgl_samples.clear()
        return samples

    def _on_frame_ready(self) -> None:
        # Consume mpv's update flag on the main thread; only schedule paintGL on real video frames.
        if self._redraw_paused:
            return
        if self._engine.update_render_frame():
            self._pending_frame = True
            self.update()

    def set_redraw_paused(self, paused: bool) -> None:
        self._redraw_paused = paused
        if not paused and self._has_media:
            if self._engine.update_render_frame():
                self._pending_frame = True
                self.update()

    def set_has_media(self, has_media: bool) -> None:
        if self._has_media == has_media and (has_media or self._cleared_black):
            return
        self._has_media = has_media
        if not has_media:
            self._cleared_black = False
            self._has_rendered_frame = False
            self._pending_frame = False
        else:
            self._pending_frame = True
        self.update()

    def initializeGL(self) -> None:
        ctx = QOpenGLContext.currentContext()
        if ctx is None:
            return
        funcs = ctx.functions()
        try:
            self._gl_renderer = str(funcs.glGetString(GL_RENDERER) or "unknown")
            self._gl_version = str(funcs.glGetString(GL_VERSION) or "unknown")
        except Exception:
            pass
        self._last_fbo = 0
        self._last_render_size = (0, 0)
        self._last_logical_size = (0, 0)
        self._last_dpr = 0.0
        self._has_rendered_frame = False
        self._cleared_black = False
        self._report_swap_pending = False
        # Prevent duplicate cleanup signals if initializeGL runs again on the same context.
        ctx.aboutToBeDestroyed.connect(self._cleanup_gl, Qt.ConnectionType.UniqueConnection)
        self._engine.create_render_context(
            lambda name: int(ctx.getProcAddress(name)),
            self._frame_ready.emit,
        )
        self._gl_ready = True
        self.gl_initialized.emit()

    def paintGL(self) -> None:
        perf = self._perf_enabled
        t0 = time.perf_counter() if perf else 0.0

        dpr = float(self.devicePixelRatioF())
        logical_size = (self.width(), self.height())
        width = max(1, int(round(logical_size[0] * dpr)))
        height = max(1, int(round(logical_size[1] * dpr)))
        fbo = int(self.defaultFramebufferObject())
        surface_changed = (
            (fbo != self._last_fbo)
            or ((width, height) != self._last_render_size)
            or (logical_size != self._last_logical_size)
            or (dpr != self._last_dpr)
        )

        if not self._has_media:
            if not self._cleared_black or surface_changed:
                ctx = QOpenGLContext.currentContext()
                if ctx is not None:
                    funcs = ctx.functions()
                    funcs.glClearColor(0.0, 0.0, 0.0, 1.0)
                    funcs.glClear(GL_COLOR_BUFFER_BIT)
                self._cleared_black = True
                self._last_fbo = fbo
                self._last_render_size = (width, height)
                self._last_logical_size = logical_size
                self._last_dpr = dpr
            if perf:
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                self._paintgl_samples.append((time.monotonic(), elapsed_ms))
            return

        if not self._pending_frame and not surface_changed and self._has_rendered_frame:
            if perf:
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                self._paintgl_samples.append((time.monotonic(), elapsed_ms))
            return

        ctx = QOpenGLContext.currentContext()
        if ctx is not None:
            funcs = ctx.functions()
            funcs.glClearColor(0.0, 0.0, 0.0, 1.0)
            funcs.glClear(GL_COLOR_BUFFER_BIT)

        self._pending_frame = False
        self._cleared_black = False
        self._last_fbo = fbo
        self._last_render_size = (width, height)
        self._last_logical_size = logical_size
        self._last_dpr = dpr
        self._engine.render(fbo, width, height)
        self._report_swap_pending = True
        self._has_rendered_frame = True

        if perf:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self._paintgl_samples.append((time.monotonic(), elapsed_ms))

    def _cleanup_gl(self) -> None:
        if not self._gl_ready:
            return
        self._gl_ready = False
        self._report_swap_pending = False
        self.makeCurrent()
        self._engine.free_render_context()
        self.doneCurrent()

    def shutdown_gl(self) -> None:
        # Disconnect signal and free GL context before window teardown completes.
        self._gl_ready = False
        self._report_swap_pending = False
        try:
            self._frame_ready.disconnect(self._on_frame_ready)
        except RuntimeError:
            pass
        self.makeCurrent()
        self._engine.shutdown()
        self.doneCurrent()
