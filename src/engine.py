import locale
import threading
from collections.abc import Callable

import mpv

REPEAT_MODES = ("off", "all", "one")


class PlayerEngine:
    def __init__(self) -> None:
        # libmpv requires the C numeric locale for consistent decimal parsing.
        locale.setlocale(locale.LC_NUMERIC, "C")

        self.on_position: Callable[[float], None] | None = None
        self.on_duration: Callable[[float], None] | None = None
        self.on_playing: Callable[[bool], None] | None = None
        self.on_title: Callable[[str], None] | None = None
        self.on_volume: Callable[[float], None] | None = None
        self.on_media_kind: Callable[[str], None] | None = None
        self.on_metadata: Callable[[dict[str, str]], None] | None = None
        self.on_ended: Callable[[str], None] | None = None
        self.on_queue_changed: Callable[[list[str]], None] | None = None
        self.on_index_changed: Callable[[int, str], None] | None = None

        self._lock = threading.RLock()
        self._closed = False
        self._has_loaded = False
        self._pending_kind_emit = False
        self._current_kind: str | None = None
        self._last_path: str | None = None
        self._last_position = 0.0
        self._latest_tracks: list[dict] = []

        self._queue: list[str] = []
        self._current_index = -1
        self._repeat = "off"
        self._error_streak = 0

        self._render_ctx: mpv.MpvRenderContext | None = None
        # Keep ctypes callback alive for the lifetime of the render context.
        self._proc_addr_fn = None

        self._mpv = mpv.MPV(
            vo="libmpv",
            osc=False,
            input_default_bindings=False,
            input_vo_keyboard=False,
            # Keep mpv from rendering embedded cover art; AudioView displays artwork instead.
            audio_display="no",
        )

        self._mpv.observe_property("time-pos", self._handle_position)
        self._mpv.observe_property("duration", self._handle_duration)
        self._mpv.observe_property("pause", self._handle_pause)
        self._mpv.observe_property("media-title", self._handle_title)
        self._mpv.observe_property("volume", self._handle_volume)
        self._mpv.observe_property("track-list", self._handle_track_list)
        self._mpv.observe_property("metadata", self._handle_metadata)
        self._mpv.observe_property("idle-active", self._handle_idle)

        self._file_loaded_cb = self._mpv.event_callback("file-loaded")(self._handle_file_loaded)
        self._end_file_cb = self._mpv.event_callback("end-file")(self._handle_end_file)

    def create_render_context(
        self,
        get_proc_address: Callable[[bytes], int],
        on_update: Callable[[], None],
    ) -> None:
        if self._render_ctx is not None:
            return
        self._proc_addr_fn = mpv.MpvGlGetProcAddressFn(
            lambda _ctx, name: get_proc_address(name)
        )
        self._render_ctx = mpv.MpvRenderContext(
            self._mpv,
            "opengl",
            opengl_init_params={"get_proc_address": self._proc_addr_fn},
        )
        self._render_ctx.update_cb = on_update

    def render(self, fbo: int, width: int, height: int) -> None:
        if self._render_ctx is None:
            return
        # flip_y aligns mpv's top-left coordinates with OpenGL's bottom-left FBO origin.
        self._render_ctx.render(
            opengl_fbo={"fbo": int(fbo), "w": int(width), "h": int(height)},
            flip_y=True,
        )

    def free_render_context(self) -> None:
        if self._render_ctx is not None:
            self._render_ctx.update_cb = None
            self._render_ctx.free()
            self._render_ctx = None
            self._proc_addr_fn = None

    def _emit_queue_changed(self) -> None:
        cb = self.on_queue_changed
        if cb is not None:
            cb(list(self._queue))

    def _emit_index_changed(self) -> None:
        cb = self.on_index_changed
        if cb is not None:
            idx = self._current_index
            path = self._queue[idx] if 0 <= idx < len(self._queue) else ""
            cb(idx, path)

    def _play_at(self, index: int) -> None:
        with self._lock:
            if not (0 <= index < len(self._queue)):
                return
            path = self._queue[index]
            self._current_index = index
            self._last_path = path
            self._last_position = 0.0
            self._has_loaded = False
            self._pending_kind_emit = True
            self._latest_tracks = []
        self._emit_index_changed()
        self._mpv.pause = False
        self._mpv.play(path)

    def _stop_to_idle(self, reason: str = "stop") -> None:
        with self._lock:
            self._current_index = -1
            self._has_loaded = False
            self._current_kind = None
            self._last_position = 0.0
            self._latest_tracks = []
        self._mpv.stop()
        self._emit_index_changed()
        playing_cb = self.on_playing
        if playing_cb is not None:
            playing_cb(False)
        ended_cb = self.on_ended
        if ended_cb is not None:
            ended_cb(reason)

    def _handle_position(self, _name: str, value: float | None) -> None:
        pos = float(value) if value is not None else 0.0
        self._last_position = pos
        cb = self.on_position
        if cb is not None:
            cb(pos)

    def _handle_duration(self, _name: str, value: float | None) -> None:
        cb = self.on_duration
        if cb is not None:
            cb(float(value) if value is not None else 0.0)

    def _handle_pause(self, _name: str, value: bool | None) -> None:
        cb = self.on_playing
        if cb is not None and value is not None:
            cb(self._has_loaded and not bool(value))

    def _handle_title(self, _name: str, value: str | None) -> None:
        cb = self.on_title
        if cb is not None:
            cb(str(value) if value is not None else "")

    def _handle_volume(self, _name: str, value: float | None) -> None:
        cb = self.on_volume
        if cb is not None and value is not None:
            cb(float(value))

    def _emit_kind_from_tracks(self, tracks: list[dict]) -> None:
        cb = self.on_media_kind
        if cb is None:
            return
        has_real_track = any(
            t.get("type") == "audio" or (t.get("type") == "video" and not t.get("albumart", False))
            for t in tracks
        )
        # Ignore intermediate empty or albumart-only lists while a file is still loading.
        if not has_real_track:
            return
        has_video = any(
            t.get("type") == "video" and not t.get("albumart", False)
            for t in tracks
        )
        kind = "video" if has_video else "audio"
        if self._pending_kind_emit or kind != self._current_kind:
            self._pending_kind_emit = False
            self._current_kind = kind
            cb(kind)

    def _handle_track_list(self, _name: str, tracks: list[dict] | None) -> None:
        self._latest_tracks = list(tracks) if tracks else []
        if not self._has_loaded:
            return
        self._emit_kind_from_tracks(self._latest_tracks)

    def _handle_metadata(self, _name: str, value: dict | None) -> None:
        cb = self.on_metadata
        if cb is None:
            return
        if not value:
            cb({"title": "", "artist": "", "album": ""})
            return
        lowered = {str(k).lower(): str(v) for k, v in value.items() if v is not None}
        cb(
            {
                "title": lowered.get("title", ""),
                "artist": lowered.get("artist", ""),
                "album": lowered.get("album", ""),
            }
        )

    def _handle_idle(self, _name: str, idle: bool | None) -> None:
        if idle:
            self._has_loaded = False
            self._current_kind = None
            title_cb = self.on_title
            if title_cb is not None:
                title_cb("")
            meta_cb = self.on_metadata
            if meta_cb is not None:
                meta_cb({"title": "", "artist": "", "album": ""})

    def _handle_file_loaded(self, _event) -> None:
        with self._lock:
            self._has_loaded = True
            self._error_streak = 0
        cb = self.on_playing
        if cb is not None:
            cb(True)
        self._emit_kind_from_tracks(self._latest_tracks)

    def _handle_end_file(self, event) -> None:
        info = event.as_dict()
        raw_reason = info.get("reason", b"")
        reason = raw_reason.decode("utf-8", errors="replace") if isinstance(raw_reason, bytes) else str(raw_reason)
        if reason not in ("eof", "error"):
            return

        next_index: int | None = None
        with self._lock:
            self._has_loaded = False
            self._current_kind = None

            if reason == "eof":
                self._error_streak = 0
                if self._repeat == "one" and 0 <= self._current_index < len(self._queue):
                    next_index = self._current_index
                elif 0 <= self._current_index + 1 < len(self._queue):
                    next_index = self._current_index + 1
                elif self._repeat == "all" and self._queue:
                    next_index = 0
            else:
                self._error_streak += 1
                if 0 <= self._current_index + 1 < len(self._queue):
                    candidate = self._current_index + 1
                elif self._repeat == "all" and len(self._queue) > 1:
                    candidate = 0
                else:
                    candidate = -1
                # Stop once every track in the queue has failed in a row so broken queues never loop.
                if candidate != -1 and self._error_streak < len(self._queue):
                    next_index = candidate

            if next_index is None:
                self._current_index = -1

        if next_index is not None:
            self._play_at(next_index)
            return

        self._emit_index_changed()
        playing_cb = self.on_playing
        if playing_cb is not None:
            playing_cb(False)
        ended_cb = self.on_ended
        if ended_cb is not None:
            ended_cb(reason)

    def set_queue(self, paths: list[str], start_index: int = 0) -> None:
        cleaned = [str(p) for p in paths if p]
        if not cleaned:
            self.clear_queue()
            return
        with self._lock:
            self._queue = cleaned
            self._error_streak = 0
            target = max(0, min(len(self._queue) - 1, int(start_index)))
        self._emit_queue_changed()
        self._play_at(target)

    def enqueue(self, paths: list[str]) -> None:
        cleaned = [str(p) for p in paths if p]
        if not cleaned:
            return
        start_at: int | None = None
        with self._lock:
            was_idle = self._current_index < 0 or (not self._has_loaded and bool(self._mpv.idle_active))
            insert_at = len(self._queue)
            self._queue.extend(cleaned)
            if was_idle:
                self._error_streak = 0
                start_at = insert_at
        self._emit_queue_changed()
        if start_at is not None:
            self._play_at(start_at)

    def play_index(self, i: int) -> None:
        with self._lock:
            if not (0 <= i < len(self._queue)):
                return
            self._error_streak = 0
        self._play_at(i)

    def next(self) -> None:
        target: int | None = None
        with self._lock:
            if not self._queue or self._current_index < 0:
                return
            if self._current_index + 1 < len(self._queue):
                target = self._current_index + 1
            elif self._repeat == "all":
                target = 0
            if target is not None:
                self._error_streak = 0
        if target is not None:
            self._play_at(target)

    def previous(self) -> None:
        restart_same = False
        target: int | None = None
        with self._lock:
            if not self._queue or self._current_index < 0:
                return
            pos = self._mpv.time_pos
            current_pos = float(pos) if pos is not None else self._last_position
            if current_pos > 3.0 or self._current_index == 0:
                restart_same = True
                target = self._current_index
            else:
                target = self._current_index - 1
            self._error_streak = 0

        if restart_same and self._has_loaded:
            self.seek_to(0.0)
        elif target is not None:
            self._play_at(target)

    def remove_at(self, i: int) -> None:
        play_next: int | None = None
        stop_reason: str | None = None
        emit_idx = False
        with self._lock:
            if not (0 <= i < len(self._queue)):
                return
            self._queue.pop(i)
            if not self._queue:
                self._last_path = None
                stop_reason = "stop"
            elif i < self._current_index:
                self._current_index -= 1
                emit_idx = True
            elif i == self._current_index:
                if i < len(self._queue):
                    play_next = i
                elif self._repeat == "all":
                    play_next = 0
                else:
                    stop_reason = "stop"
                self._error_streak = 0
            else:
                emit_idx = True

        self._emit_queue_changed()
        if stop_reason is not None:
            self._stop_to_idle(stop_reason)
        elif play_next is not None:
            self._play_at(play_next)
        elif emit_idx:
            self._emit_index_changed()

    def move(self, from_i: int, to_i: int) -> None:
        with self._lock:
            n = len(self._queue)
            if not (0 <= from_i < n and 0 <= to_i < n) or from_i == to_i:
                return
            item = self._queue.pop(from_i)
            self._queue.insert(to_i, item)
            if self._current_index == from_i:
                self._current_index = to_i
            elif from_i < self._current_index <= to_i:
                self._current_index -= 1
            elif to_i <= self._current_index < from_i:
                self._current_index += 1
        self._emit_queue_changed()
        self._emit_index_changed()

    def clear_queue(self) -> None:
        with self._lock:
            self._queue.clear()
            self._last_path = None
            self._error_streak = 0
        self._emit_queue_changed()
        self._stop_to_idle("stop")

    def get_queue(self) -> list[str]:
        with self._lock:
            return list(self._queue)

    def get_index(self) -> int:
        with self._lock:
            return self._current_index

    def set_repeat(self, mode: str) -> None:
        if mode in REPEAT_MODES:
            with self._lock:
                self._repeat = mode

    def get_repeat(self) -> str:
        with self._lock:
            return self._repeat

    def load(self, path: str) -> None:
        self.set_queue([path], 0)

    def toggle_pause(self) -> None:
        if self._mpv.idle_active or not self._has_loaded:
            with self._lock:
                if not self._queue:
                    return
                if 0 <= self._current_index < len(self._queue):
                    idx = self._current_index
                elif self._last_path and self._last_path in self._queue:
                    idx = self._queue.index(self._last_path)
                else:
                    idx = 0
                self._error_streak = 0
            self._play_at(idx)
            return
        self._mpv.pause = not bool(self._mpv.pause)

    def seek_to(self, seconds: float) -> None:
        if self._mpv.idle_active or not self._has_loaded:
            return
        target = max(0.0, float(seconds))
        dur = self._mpv.duration
        # Keep seeks short of EOF so dragging the slider to the far right does not end playback.
        if dur is not None and dur > 0.5:
            target = min(target, float(dur) - 0.5)
        try:
            self._mpv.seek(target, reference="absolute")
        except Exception:
            # Seeking can fail transiently while media is loading or ending.
            pass

    def seek_by(self, delta: float) -> None:
        if self._mpv.idle_active or not self._has_loaded:
            return
        try:
            self._mpv.seek(float(delta), reference="relative")
        except Exception:
            pass

    def set_volume(self, value: float) -> None:
        self._mpv.volume = max(0.0, min(100.0, float(value)))

    def get_volume(self) -> float:
        vol = self._mpv.volume
        return float(vol) if vol is not None else 100.0

    def get_path(self) -> str | None:
        with self._lock:
            return self._last_path

    def shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        # Free render context and terminate mpv before clearing callbacks so in-flight events do not race.
        self.free_render_context()
        self._mpv.terminate()
        self.on_position = None
        self.on_duration = None
        self.on_playing = None
        self.on_title = None
        self.on_volume = None
        self.on_media_kind = None
        self.on_metadata = None
        self.on_ended = None
        self.on_queue_changed = None
        self.on_index_changed = None
