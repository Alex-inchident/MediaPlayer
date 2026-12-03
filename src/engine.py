import concurrent.futures
import json
import locale
import os
import random
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path

import mpv

from settings import SUB_AUTO_MODES, SettingsStore
from tags import read_tags

REPEAT_MODES = ("off", "all", "one")
PICTURE_PROPS = ("brightness", "contrast", "saturation", "gamma")
PICTURE_MIN = -100
PICTURE_MAX = 100
SUB_SIZE_MIN = 16
SUB_SIZE_MAX = 120
SUB_BORDER_STYLES = ("outline", "box", "background")
_BORDER_STYLE_TO_MPV = {
    "outline": "outline-and-shadow",
    "box": "opaque-box",
    "background": "background-box",
}
_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

DEFAULT_SUB_STYLE: dict[str, object] = {
    "enabled": True,
    "font": "",
    "size": 59,
    "bold": True,
    "italic": False,
    "spacing": 0.0,
    "color": "#ffffff",
    "opacity": 1.0,
    "outline_on": True,
    "outline_color": "#000000",
    "outline_size": 3.0,
    "shadow_on": True,
    "shadow_color": "#000000",
    "shadow_offset": 1.5,
    "bg_on": False,
    "bg_color": "#000000",
    "bg_opacity": 0.6,
    "border_style": "outline",
    "blur": 0.0,
    "margin_y": 22,
    "margin_x": 25,
    "position": 100,
    "force_style": False,
}

# Exact libmpv defaults restored when the master subtitle style switch is turned off.
_MPV_SUB_STYLE_DEFAULTS: tuple[tuple[str, object], ...] = (
    ("sub-font", "sans-serif"),
    ("sub-font-size", 55.0),
    ("sub-bold", False),
    ("sub-italic", False),
    ("sub-spacing", 0.0),
    ("sub-color", "#FFFFFFFF"),
    ("sub-border-color", "#FF000000"),
    ("sub-border-size", 3.0),
    ("sub-shadow-color", "#80F0F0F0"),
    ("sub-shadow-offset", 0.0),
    ("sub-back-color", "#00000000"),
    ("sub-border-style", "outline-and-shadow"),
    ("sub-blur", 0.0),
    ("sub-margin-y", 22),
    ("sub-margin-x", 25),
    ("sub-pos", 100.0),
    ("sub-ass-override", "no"),
)

_SUB_OPTION_PROBES: tuple[tuple[str, object], ...] = (
    ("sub-font", "sans-serif"),
    ("sub-font-size", 55.0),
    ("sub-bold", False),
    ("sub-italic", False),
    ("sub-spacing", 0.0),
    ("sub-color", "#FFFFFFFF"),
    ("sub-border-color", "#FF000000"),
    ("sub-border-size", 3.0),
    ("sub-shadow-color", "#80F0F0F0"),
    ("sub-shadow-offset", 0.0),
    ("sub-back-color", "#00000000"),
    ("sub-border-style", "outline-and-shadow"),
    ("sub-blur", 0.0),
    ("sub-margin-y", 22),
    ("sub-margin-x", 25),
    ("sub-pos", 100.0),
    ("sub-ass-override", "no"),
)

SUB_STYLE_PRESETS: list[dict[str, object]] = [
    {
        "name": "Clean",
        "style": {
            "size": 59,
            "bold": False,
            "italic": False,
            "spacing": 0.0,
            "color": "#ffffff",
            "opacity": 1.0,
            "outline_on": True,
            "outline_color": "#000000",
            "outline_size": 1.5,
            "shadow_on": True,
            "shadow_color": "#000000",
            "shadow_offset": 0.5,
            "bg_on": False,
            "bg_color": "#000000",
            "bg_opacity": 0.6,
            "border_style": "outline",
            "blur": 0.0,
        },
    },
    {
        "name": "Cinema",
        "style": {
            "size": 59,
            "bold": False,
            "italic": False,
            "spacing": 0.0,
            "color": "#f5e6c8",
            "opacity": 1.0,
            "outline_on": True,
            "outline_color": "#000000",
            "outline_size": 2.5,
            "shadow_on": True,
            "shadow_color": "#000000",
            "shadow_offset": 2.0,
            "bg_on": False,
            "bg_color": "#000000",
            "bg_opacity": 0.6,
            "border_style": "outline",
            "blur": 0.0,
        },
    },
    {
        "name": "Bold",
        "style": {
            "size": 66,
            "bold": True,
            "italic": False,
            "spacing": 0.0,
            "color": "#ffffff",
            "opacity": 1.0,
            "outline_on": True,
            "outline_color": "#000000",
            "outline_size": 3.5,
            "shadow_on": True,
            "shadow_color": "#000000",
            "shadow_offset": 1.0,
            "bg_on": False,
            "bg_color": "#000000",
            "bg_opacity": 0.6,
            "border_style": "outline",
            "blur": 0.0,
        },
    },
    {
        "name": "Boxed",
        "style": {
            "size": 59,
            "bold": False,
            "italic": False,
            "spacing": 0.0,
            "color": "#ffffff",
            "opacity": 1.0,
            "outline_on": False,
            "outline_color": "#000000",
            "outline_size": 0.0,
            "shadow_on": False,
            "shadow_color": "#000000",
            "shadow_offset": 0.0,
            "bg_on": True,
            "bg_color": "#000000",
            "bg_opacity": 0.6,
            "border_style": "box",
            "blur": 0.0,
        },
    },
    {
        "name": "Yellow",
        "style": {
            "size": 59,
            "bold": True,
            "italic": False,
            "spacing": 0.0,
            "color": "#ffe14d",
            "opacity": 1.0,
            "outline_on": True,
            "outline_color": "#000000",
            "outline_size": 3.0,
            "shadow_on": True,
            "shadow_color": "#000000",
            "shadow_offset": 1.0,
            "bg_on": False,
            "bg_color": "#000000",
            "bg_opacity": 0.6,
            "border_style": "outline",
            "blur": 0.0,
        },
    },
]

_BUILTIN_PRESET_NAMES = frozenset(str(p["name"]).casefold() for p in SUB_STYLE_PRESETS)


def _normalize_hex_color(value: object, fallback: str) -> str:
    if isinstance(value, str):
        cleaned = value.strip()
        if _HEX_COLOR_RE.match(cleaned):
            return cleaned.lower()
    return fallback


def _clamp_int(value: object, lo: int, hi: int, fallback: int) -> int:
    if isinstance(value, bool):
        return fallback
    try:
        return max(lo, min(hi, int(round(float(value)))))
    except (TypeError, ValueError):
        return fallback


def _clamp_float(value: object, lo: float, hi: float, fallback: float) -> float:
    if isinstance(value, bool):
        return fallback
    try:
        return round(max(lo, min(hi, float(value))), 2)
    except (TypeError, ValueError):
        return fallback


def _bool_or_default(raw: dict, key: str, default: bool) -> bool:
    val = raw.get(key, default)
    return val if isinstance(val, bool) else default


def _normalize_sub_style(raw: object) -> dict[str, object]:
    if not isinstance(raw, dict):
        return dict(DEFAULT_SUB_STYLE)

    # Migrate legacy v1 field names ("shadow", "background") only when new fields are absent.
    shadow_on_default = bool(DEFAULT_SUB_STYLE["shadow_on"])
    shadow_off_default = float(DEFAULT_SUB_STYLE["shadow_offset"])
    if "shadow" in raw and "shadow_offset" not in raw and "shadow_on" not in raw:
        legacy_shadow = _clamp_float(raw.get("shadow"), 0.0, 8.0, shadow_off_default)
        shadow_on_default = legacy_shadow > 0.0
        if legacy_shadow > 0.0:
            shadow_off_default = legacy_shadow

    bg_on_default = bool(DEFAULT_SUB_STYLE["bg_on"])
    bg_op_default = float(DEFAULT_SUB_STYLE["bg_opacity"])
    if "background" in raw and "bg_on" not in raw and "bg_opacity" not in raw:
        legacy_bg = _clamp_float(raw.get("background"), 0.0, 1.0, 0.0)
        bg_on_default = legacy_bg > 0.0
        if legacy_bg > 0.0:
            bg_op_default = legacy_bg

    font_raw = raw.get("font", DEFAULT_SUB_STYLE["font"])
    font = font_raw.strip() if isinstance(font_raw, str) else ""
    border_raw = str(raw.get("border_style", DEFAULT_SUB_STYLE["border_style"])).strip().lower()
    border_style = border_raw if border_raw in SUB_BORDER_STYLES else str(DEFAULT_SUB_STYLE["border_style"])

    return {
        "enabled": _bool_or_default(raw, "enabled", bool(DEFAULT_SUB_STYLE["enabled"])),
        "font": font,
        "size": _clamp_int(raw.get("size"), SUB_SIZE_MIN, SUB_SIZE_MAX, int(DEFAULT_SUB_STYLE["size"])),
        "bold": _bool_or_default(raw, "bold", bool(DEFAULT_SUB_STYLE["bold"])),
        "italic": _bool_or_default(raw, "italic", bool(DEFAULT_SUB_STYLE["italic"])),
        "spacing": _clamp_float(raw.get("spacing"), -2.0, 10.0, float(DEFAULT_SUB_STYLE["spacing"])),
        "color": _normalize_hex_color(raw.get("color"), str(DEFAULT_SUB_STYLE["color"])),
        "opacity": _clamp_float(raw.get("opacity"), 0.0, 1.0, float(DEFAULT_SUB_STYLE["opacity"])),
        "outline_on": _bool_or_default(raw, "outline_on", bool(DEFAULT_SUB_STYLE["outline_on"])),
        "outline_color": _normalize_hex_color(
            raw.get("outline_color"), str(DEFAULT_SUB_STYLE["outline_color"])
        ),
        "outline_size": _clamp_float(
            raw.get("outline_size"), 0.0, 8.0, float(DEFAULT_SUB_STYLE["outline_size"])
        ),
        "shadow_on": _bool_or_default(raw, "shadow_on", shadow_on_default),
        "shadow_color": _normalize_hex_color(
            raw.get("shadow_color"), str(DEFAULT_SUB_STYLE["shadow_color"])
        ),
        "shadow_offset": _clamp_float(raw.get("shadow_offset"), 0.0, 8.0, shadow_off_default),
        "bg_on": _bool_or_default(raw, "bg_on", bg_on_default),
        "bg_color": _normalize_hex_color(raw.get("bg_color"), str(DEFAULT_SUB_STYLE["bg_color"])),
        "bg_opacity": _clamp_float(raw.get("bg_opacity"), 0.0, 1.0, bg_op_default),
        "border_style": border_style,
        "blur": _clamp_float(raw.get("blur"), 0.0, 5.0, float(DEFAULT_SUB_STYLE["blur"])),
        "margin_y": _clamp_int(raw.get("margin_y"), 0, 150, int(DEFAULT_SUB_STYLE["margin_y"])),
        "margin_x": _clamp_int(raw.get("margin_x"), 0, 150, int(DEFAULT_SUB_STYLE["margin_x"])),
        "position": _clamp_int(raw.get("position"), 0, 100, int(DEFAULT_SUB_STYLE["position"])),
        "force_style": _bool_or_default(raw, "force_style", bool(DEFAULT_SUB_STYLE["force_style"])),
    }


def _format_argb_color(hex_rgb: str, opacity: float) -> str:
    alpha = int(round(max(0.0, min(1.0, opacity)) * 255))
    return f"#{alpha:02x}{hex_rgb[1:].lower()}"


def sub_style_config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME")
    root = Path(base) if base else (Path.home() / ".config")
    return root / "MediaPlayer" / "sub_style.json"


def _load_sub_style_store(
    settings: SettingsStore,
) -> tuple[dict[str, object] | None, dict[str, dict[str, object]]]:
    settings.migrate_sub_style(sub_style_config_path())
    raw_style = settings.get_sub_style()
    raw_presets = settings.get_sub_presets()

    user_presets: dict[str, dict[str, object]] = {}
    for raw_name, raw_pstyle in raw_presets.items():
        if not isinstance(raw_name, str) or not isinstance(raw_pstyle, dict):
            continue
        clean_name = raw_name.strip()
        if not clean_name or clean_name.casefold() in _BUILTIN_PRESET_NAMES:
            continue
        preset_style = _normalize_sub_style(raw_pstyle)
        preset_style["enabled"] = True
        user_presets[clean_name] = preset_style

    normalized_style = _normalize_sub_style(raw_style) if isinstance(raw_style, dict) else None
    return normalized_style, user_presets


def _save_sub_style_store(
    settings: SettingsStore,
    style: dict[str, object],
    user_presets: dict[str, dict[str, object]],
) -> None:
    settings.set_sub_style_store(style, user_presets)


_LANG_NAMES = {
    "en": "English", "eng": "English",
    "hi": "Hindi", "hin": "Hindi",
    "te": "Telugu", "tel": "Telugu",
    "ta": "Tamil", "tam": "Tamil",
    "ja": "Japanese", "jpn": "Japanese",
    "ko": "Korean", "kor": "Korean",
    "fr": "French", "fra": "French", "fre": "French",
    "de": "German", "deu": "German", "ger": "German",
    "es": "Spanish", "spa": "Spanish",
    "it": "Italian", "ita": "Italian",
    "pt": "Portuguese", "por": "Portuguese",
    "ru": "Russian", "rus": "Russian",
    "zh": "Chinese", "zho": "Chinese", "chi": "Chinese",
    "ar": "Arabic", "ara": "Arabic",
    "ml": "Malayalam", "mal": "Malayalam",
    "kn": "Kannada", "kan": "Kannada",
    "bn": "Bengali", "ben": "Bengali",
    "mr": "Marathi", "mar": "Marathi",
    "pa": "Punjabi", "pan": "Punjabi",
}

_SUB_CODEC_NAMES = {
    "subrip": "SRT",
    "ass": "ASS",
    "ssa": "SSA",
    "webvtt": "VTT",
    "hdmv_pgs_subtitle": "PGS",
    "dvd_subtitle": "VOBSUB",
    "mov_text": "TX3G",
}


def _format_channels(channels: int) -> str:
    if channels == 1:
        return "mono"
    if channels == 2:
        return "stereo"
    if channels == 6:
        return "5.1"
    if channels == 8:
        return "7.1"
    if channels > 0:
        return f"{channels}ch"
    return ""


def _format_track_label(
    track_id: int,
    ttype: str,
    lang: str,
    title: str,
    codec: str,
    channels: int = 0,
    external: bool = False,
) -> str:
    lang_clean = lang.strip()
    lang_key = lang_clean.casefold()
    lang_name = "" if lang_key in ("", "und") else _LANG_NAMES.get(lang_key, lang_clean)
    title_clean = title.strip()

    if lang_name:
        if (
            title_clean
            and title_clean.casefold() != lang_name.casefold()
            and not title_clean.casefold().startswith(lang_name.casefold())
        ):
            primary = f"{lang_name} ({title_clean})"
        elif title_clean and title_clean.casefold().startswith(lang_name.casefold()):
            primary = title_clean
        else:
            primary = lang_name
    elif title_clean:
        primary = title_clean
    else:
        return f"Track {track_id}"

    if ttype == "audio":
        parts = [p for p in (codec.upper() if codec else "", _format_channels(channels)) if p]
        detail = " ".join(parts)
    else:
        detail = _SUB_CODEC_NAMES.get(codec.lower(), codec.upper()) if codec else ""
        if not detail and external:
            detail = "External"

    return f"{primary} - {detail}" if detail else primary


def _is_known_lang(lang: str | None) -> str | None:
    if not isinstance(lang, str):
        return None
    cleaned = lang.strip()
    if not cleaned or cleaned.casefold() == "und":
        return None
    return cleaned


def _default_screenshot_dir() -> Path:
    env_dir = os.environ.get("XDG_PICTURES_DIR", "").strip()
    if env_dir:
        return Path(os.path.expandvars(os.path.expanduser(env_dir))) / "MediaPlayer"

    cfg_home = os.environ.get("XDG_CONFIG_HOME", "").strip()
    user_dirs = (Path(cfg_home) if cfg_home else (Path.home() / ".config")) / "user-dirs.dirs"
    try:
        for raw_line in user_dirs.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or not line.startswith("XDG_PICTURES_DIR="):
                continue
            val = line.split("=", 1)[1].strip().strip('"').strip("'")
            if val:
                val = val.replace("$HOME", str(Path.home()))
                return Path(os.path.expandvars(os.path.expanduser(val))) / "MediaPlayer"
    except OSError:
        pass
    return Path.home() / "Pictures" / "MediaPlayer"


class PlayerEngine:
    def __init__(
        self,
        settings: SettingsStore | None = None,
        screenshot_dir: Path | None = None,
    ) -> None:
        # libmpv requires the C numeric locale for consistent decimal parsing.
        locale.setlocale(locale.LC_NUMERIC, "C")

        self.on_position: Callable[[float], None] | None = None
        self.on_duration: Callable[[float], None] | None = None
        self.on_playing: Callable[[bool], None] | None = None
        self.on_title: Callable[[str], None] | None = None
        self.on_volume: Callable[[float], None] | None = None
        self.on_mute: Callable[[bool], None] | None = None
        self.on_media_kind: Callable[[str], None] | None = None
        self.on_metadata: Callable[[dict[str, str]], None] | None = None
        self.on_tracks_changed: Callable[[dict[str, list[dict]]], None] | None = None
        self.on_sub_delay: Callable[[float], None] | None = None
        self.on_sub_auto: Callable[[str], None] | None = None
        self.on_sub_style: Callable[[dict[str, object]], None] | None = None
        self.on_sub_presets_changed: Callable[[list[dict[str, object]]], None] | None = None
        self.on_picture: Callable[[dict[str, int]], None] | None = None
        self.on_shuffle: Callable[[bool], None] | None = None
        self.on_speed: Callable[[float], None] | None = None
        self.on_ended: Callable[[str], None] | None = None
        self.on_track_skipped: Callable[[str], None] | None = None
        self.on_queue_changed: Callable[[list[str]], None] | None = None
        self.on_queue_meta: Callable[[str, dict[str, object]], None] | None = None
        self.on_index_changed: Callable[[int, str], None] | None = None
        self.on_screenshot: Callable[[str], None] | None = None
        self.on_screenshot_failed: Callable[[], None] | None = None
        self.on_ab_loop: Callable[[float | None, float | None], None] | None = None
        self.resume_provider: Callable[[str], float | None] | None = None

        self._lock = threading.RLock()
        self._closed = False
        self._has_loaded = False
        self._loading = False
        self._pause_after_load = False
        self._pending_start_position: float | None = None
        self._active_entry_id: int | None = None
        self._play_gen = 0
        self._pending_kind_emit = False
        self._current_kind: str | None = None
        self._last_path: str | None = None
        self._last_position = 0.0
        self._last_pos_emit_ts = 0.0
        self._latest_tracks: list[dict] = []
        self._last_emitted_tracks: dict[str, list[dict]] | None = None
        self._latest_metadata: dict[str, str] = {"title": "", "artist": "", "album": ""}
        # Picture adjustments are session-only and always start neutral.
        self._picture: dict[str, int] = {prop: 0 for prop in PICTURE_PROPS}
        self._ab_loop_a: float | None = None
        self._ab_loop_b: float | None = None
        self._screenshot_dir: Path | None = (
            Path(screenshot_dir) if screenshot_dir is not None else None
        )

        self._settings = settings if settings is not None else SettingsStore()
        self._sub_auto: str = self._settings.get_sub_auto()
        self._preferred_audio_lang: str | None = self._settings.get_preferred_audio_lang()
        self._preferred_sub_lang: str | None = self._settings.get_preferred_sub_lang()
        loaded_style, loaded_presets = _load_sub_style_store(self._settings)
        self._sub_style: dict[str, object] = (
            loaded_style if loaded_style is not None else dict(DEFAULT_SUB_STYLE)
        )
        self._user_presets: dict[str, dict[str, object]] = loaded_presets
        self._supported_sub_options: dict[str, bool] = {}
        self._mpv_version = "unknown"

        self._queue: list[str] = []
        self._current_index = -1
        self._repeat = "off"
        self._shuffle = False
        self._play_order: list[int] = []
        self._play_pos = -1
        self._play_history: list[int] = []
        self._error_streak = 0

        self._meta_cache: dict[str, dict[str, object]] = {}
        self._mpv_meta_paths: set[str] = set()
        self._tag_in_flight: set[str] = set()
        self._tag_futures: list[concurrent.futures.Future] = []
        self._tag_gen = 0
        self._tag_executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=2,
            thread_name_prefix="tag-reader",
        )
        self._screenshot_inflight: set[str] = set()
        # Run screenshot-to-file off the Qt UI thread because vo=libmpv needs render callbacks serviced while capturing.
        self._screenshot_executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="screenshot",
        )

        self._render_ctx: mpv.MpvRenderContext | None = None
        # Keep ctypes callback alive for the lifetime of the render context.
        self._proc_addr_fn = None

        self._mpv = mpv.MPV(
            vo="libmpv",
            hwdec="auto-safe",
            osc=False,
            input_default_bindings=False,
            input_vo_keyboard=False,
            # Keep mpv from rendering embedded cover art; AudioView displays artwork instead.
            audio_display="no",
        )
        self._probe_sub_options()
        self._apply_sub_style_to_mpv(self._sub_style)
        self._apply_sub_auto_to_mpv(self._sub_auto)
        self._apply_lang_prefs_to_mpv(reset_track_ids=True)

        self._mpv.observe_property("time-pos", self._handle_position)
        self._mpv.observe_property("duration", self._handle_duration)
        self._mpv.observe_property("pause", self._handle_pause)
        self._mpv.observe_property("media-title", self._handle_title)
        self._mpv.observe_property("volume", self._handle_volume)
        self._mpv.observe_property("mute", self._handle_mute)
        self._mpv.observe_property("track-list", self._handle_track_list)
        self._mpv.observe_property("sub-delay", self._handle_sub_delay)
        self._mpv.observe_property("speed", self._handle_speed)
        self._mpv.observe_property("metadata", self._handle_metadata)
        self._mpv.observe_property("idle-active", self._handle_idle)

        self._start_file_cb = self._mpv.event_callback("start-file")(self._handle_start_file)
        self._file_loaded_cb = self._mpv.event_callback("file-loaded")(self._handle_file_loaded)
        self._end_file_cb = self._mpv.event_callback("end-file")(self._handle_end_file)

    def create_render_context(
        self,
        get_proc_address: Callable[[bytes], int],
        on_update: Callable[[], None],
    ) -> None:
        with self._lock:
            if self._render_ctx is not None:
                return
            self._proc_addr_fn = mpv.MpvGlGetProcAddressFn(
                lambda _ctx, name: get_proc_address(name)
            )
            self._render_ctx = mpv.MpvRenderContext(
                self._mpv,
                "opengl",
                opengl_init_params={"get_proc_address": self._proc_addr_fn},
                # Avoid blocking the Qt UI thread inside mpv render/vsync waits.
                advanced_control=True,
            )
            self._render_ctx.update_cb = on_update

    def update_render_frame(self) -> bool:
        with self._lock:
            if self._render_ctx is None:
                return False
            return bool(self._render_ctx.update())

    def render(self, fbo: int, width: int, height: int) -> None:
        with self._lock:
            if self._render_ctx is None:
                return
            # flip_y aligns mpv's top-left coordinates with OpenGL's bottom-left FBO origin.
            self._render_ctx.render(
                opengl_fbo={"fbo": int(fbo), "w": int(width), "h": int(height)},
                flip_y=True,
                block_for_target_time=False,
            )

    def report_swap(self) -> None:
        with self._lock:
            if self._render_ctx is not None:
                self._render_ctx.report_swap()

    def free_render_context(self) -> None:
        with self._lock:
            if self._render_ctx is not None:
                self._render_ctx.update_cb = None
                self._render_ctx.free()
                self._render_ctx = None
                self._proc_addr_fn = None

    @staticmethod
    def _normalize_metadata(value: dict | None) -> dict[str, str]:
        if not value:
            return {"title": "", "artist": "", "album": ""}
        lowered = {str(k).lower(): str(v) for k, v in value.items() if v is not None}
        return {
            "title": lowered.get("title", ""),
            "artist": lowered.get("artist", ""),
            "album": lowered.get("album", ""),
        }

    def _emit_queue_changed(self) -> None:
        with self._lock:
            cb = self.on_queue_changed
            queue_copy = list(self._queue)
        if cb is not None:
            cb(queue_copy)

    def _emit_index_changed(self) -> None:
        with self._lock:
            cb = self.on_index_changed
            idx = self._current_index
            path = self._queue[idx] if 0 <= idx < len(self._queue) else ""
        if cb is not None:
            cb(idx, path)

    def _cancel_pending_tags_locked(self) -> None:
        self._tag_gen += 1
        for fut in self._tag_futures:
            fut.cancel()
        self._tag_futures.clear()
        self._tag_in_flight.clear()

    def _collect_uncached_locked(self) -> tuple[int, list[str]]:
        n = len(self._queue)
        if n == 0:
            return self._tag_gen, []
        start = self._current_index if 0 <= self._current_index < n else 0
        # Scan from the playing index outward so nearby queue rows populate first.
        ordered = list(range(start, n)) + list(range(0, start))
        to_read: list[str] = []
        for idx in ordered:
            path = self._queue[idx]
            if (
                path
                and path not in self._meta_cache
                and path not in self._tag_in_flight
            ):
                self._tag_in_flight.add(path)
                to_read.append(path)
        return self._tag_gen, to_read

    def _submit_tag_tasks(self, tag_gen: int, paths: list[str]) -> None:
        if not paths:
            return
        with self._lock:
            if self._closed or self._tag_gen != tag_gen:
                return
            self._tag_futures = [f for f in self._tag_futures if not f.done()]
        for path in paths:
            with self._lock:
                if self._closed or self._tag_gen != tag_gen:
                    self._tag_in_flight.discard(path)
                    continue
            try:
                fut = self._tag_executor.submit(self._read_tags_worker, tag_gen, path)
            except RuntimeError:
                with self._lock:
                    self._tag_in_flight.discard(path)
                return
            with self._lock:
                if self._closed or self._tag_gen != tag_gen:
                    fut.cancel()
                    self._tag_in_flight.discard(path)
                else:
                    self._tag_futures.append(fut)

    def _read_tags_worker(self, tag_gen: int, path: str) -> None:
        with self._lock:
            if self._closed or tag_gen != self._tag_gen or path not in self._queue:
                self._tag_in_flight.discard(path)
                return
        tags = read_tags(path)
        cb = None
        payload: dict[str, object] | None = None
        with self._lock:
            self._tag_in_flight.discard(path)
            if self._closed or tag_gen != self._tag_gen or path not in self._queue:
                return
            # Live tags reported by mpv take precedence over disk tags for the same path.
            if path in self._mpv_meta_paths:
                return
            self._meta_cache[path] = dict(tags)
            cb = self.on_queue_meta
            payload = dict(tags)
        if cb is not None and payload is not None:
            cb(path, payload)

    def _record_mpv_meta_locked(
        self,
        path: str,
        meta: dict[str, str],
        raw_duration: object = None,
    ) -> tuple[Callable[[str, dict[str, object]], None] | None, str, dict[str, object]] | None:
        existing = self._meta_cache.get(path)
        try:
            dur = float(raw_duration) if raw_duration is not None else 0.0
        except (TypeError, ValueError):
            dur = 0.0
        if dur <= 0.0 and existing is not None:
            dur = float(existing.get("duration", 0.0) or 0.0)
        entry: dict[str, object] = {
            "title": str(meta.get("title", "")),
            "artist": str(meta.get("artist", "")),
            "album": str(meta.get("album", "")),
            "duration": dur,
        }
        self._meta_cache[path] = entry
        self._mpv_meta_paths.add(path)
        if path in self._queue:
            return self.on_queue_meta, path, dict(entry)
        return None

    def get_meta(self, path: str) -> dict[str, object] | None:
        with self._lock:
            cached = self._meta_cache.get(str(path))
            return dict(cached) if cached is not None else None

    def _clear_ab_loop_state_locked(self) -> bool:
        had = self._ab_loop_a is not None or self._ab_loop_b is not None
        self._ab_loop_a = None
        self._ab_loop_b = None
        return had

    def _clear_ab_loop_on_mpv(self) -> None:
        for prop in ("ab-loop-a", "ab-loop-b"):
            try:
                self._mpv._set_property(prop, "no")
            except Exception:
                pass

    def _apply_sub_auto_to_mpv(self, mode: str) -> None:
        try:
            self._mpv._set_property("sub-auto", mode)
        except Exception:
            pass

    def _apply_lang_prefs_to_mpv(self, *, reset_track_ids: bool = False) -> None:
        with self._lock:
            if self._closed:
                return
            audio_pref = self._preferred_audio_lang
            sub_pref = self._preferred_sub_lang
        try:
            self._mpv._set_property("alang", audio_pref if audio_pref else "")
        except Exception:
            pass
        try:
            self._mpv._set_property("slang", sub_pref if sub_pref else "")
        except Exception:
            pass
        if reset_track_ids:
            # Clear per-file track overrides so alang/slang (or sid=no) take effect on the next file.
            try:
                self._mpv.aid = "auto"
            except Exception:
                pass
            try:
                self._mpv.sid = "no" if sub_pref == "" else "auto"
            except Exception:
                pass

    def _prepare_play_locked(
        self,
        index: int,
        start_position: float | None = None,
    ) -> tuple[
        Callable[[int, str], None] | None,
        int,
        str,
        int,
        float | None,
        Callable[[str], float | None] | None,
        Callable[[float | None, float | None], None] | None,
    ] | None:
        if not (0 <= index < len(self._queue)):
            return None
        path = self._queue[index]
        self._current_index = index
        self._last_path = path
        self._last_position = 0.0
        self._last_pos_emit_ts = 0.0
        self._has_loaded = False
        self._loading = True
        self._pause_after_load = False
        explicit_start = float(start_position) if start_position is not None else None
        self._pending_start_position = (
            explicit_start if (explicit_start is not None and explicit_start > 0.0) else None
        )
        self._active_entry_id = None
        self._pending_kind_emit = True
        self._latest_tracks = []
        self._last_emitted_tracks = None
        self._latest_metadata = {"title": "", "artist": "", "album": ""}
        ab_clear_cb = self.on_ab_loop if self._clear_ab_loop_state_locked() else None
        self._play_gen += 1
        # Ask resume_provider only when the caller did not specify a start position.
        provider = self.resume_provider if explicit_start is None else None
        return self.on_index_changed, index, path, self._play_gen, explicit_start, provider, ab_clear_cb

    def _dispatch_play(
        self,
        pending: tuple[
            Callable[[int, str], None] | None,
            int,
            str,
            int,
            float | None,
            Callable[[str], float | None] | None,
            Callable[[float | None, float | None], None] | None,
        ] | None,
    ) -> None:
        if pending is None:
            return
        idx_cb, index, path, gen, explicit_start, provider, ab_clear_cb = pending
        with self._lock:
            if self._closed or self._play_gen != gen:
                return
        if ab_clear_cb is not None:
            ab_clear_cb(None, None)
        if explicit_start is None and provider is not None:
            # Query resume outside self._lock so settings I/O or UI signals never deadlock with engine callbacks.
            try:
                provided = provider(path)
            except Exception:
                provided = None
            if provided is not None:
                start_val = float(provided)
                with self._lock:
                    if self._closed or self._play_gen != gen:
                        return
                    self._pending_start_position = start_val if start_val > 0.0 else None
        with self._lock:
            if self._closed or self._play_gen != gen:
                return
        if idx_cb is not None:
            idx_cb(index, path)
        with self._lock:
            if self._closed or self._play_gen != gen:
                return
        self._clear_ab_loop_on_mpv()
        self._apply_lang_prefs_to_mpv(reset_track_ids=True)
        self._mpv.pause = False
        self._mpv.play(path)

    def _play_at(self, index: int) -> None:
        with self._lock:
            pending = self._prepare_play_locked(index)
        self._dispatch_play(pending)

    def _stop_to_idle(self, reason: str = "stop") -> None:
        with self._lock:
            self._current_index = -1
            self._play_pos = -1
            self._play_history.clear()
            self._has_loaded = False
            self._loading = False
            self._pause_after_load = False
            self._pending_start_position = None
            self._active_entry_id = None
            self._play_gen += 1
            self._current_kind = None
            self._last_position = 0.0
            self._last_pos_emit_ts = 0.0
            self._latest_tracks = []
            self._last_emitted_tracks = None
            self._latest_metadata = {"title": "", "artist": "", "album": ""}
            ab_clear_cb = self.on_ab_loop if self._clear_ab_loop_state_locked() else None
            idx_cb = self.on_index_changed
            playing_cb = self.on_playing
            tracks_cb = self.on_tracks_changed
            ended_cb = self.on_ended
        self._clear_ab_loop_on_mpv()
        self._mpv.stop()
        if ab_clear_cb is not None:
            ab_clear_cb(None, None)
        if idx_cb is not None:
            idx_cb(-1, "")
        if playing_cb is not None:
            playing_cb(False)
        if tracks_cb is not None:
            tracks_cb({"audio": [], "sub": []})
        if ended_cb is not None:
            ended_cb(reason)

    def _handle_position(self, _name: str, value: float | None) -> None:
        pos = float(value) if value is not None else 0.0
        now = time.monotonic()
        with self._lock:
            # Ignore pre-load time-pos resets so resumed files do not flash 0:00 before seeking.
            if self._loading or (value is None and not self._has_loaded):
                return
            self._last_position = pos
            # Forward at most every 100ms so 60fps playback does not flood Qt with signal wakeups.
            if (now - self._last_pos_emit_ts) < 0.1:
                return
            self._last_pos_emit_ts = now
            cb = self.on_position
        if cb is not None:
            cb(pos)

    def _handle_duration(self, _name: str, value: float | None) -> None:
        dur = float(value) if value is not None else 0.0
        with self._lock:
            cb = self.on_duration
        if cb is not None:
            cb(dur)

    def _handle_pause(self, _name: str, value: bool | None) -> None:
        with self._lock:
            # Ignore pause notifications until file-loaded so the button does not flicker during loads.
            if value is None or self._loading or not self._has_loaded:
                return
            playing = not bool(value)
            cb = self.on_playing
        if cb is not None:
            cb(playing)

    def _handle_title(self, _name: str, value: str | None) -> None:
        with self._lock:
            if self._loading:
                return
            cb = self.on_title
        if cb is not None:
            cb(str(value) if value is not None else "")

    def _handle_volume(self, _name: str, value: float | None) -> None:
        if value is None:
            return
        with self._lock:
            cb = self.on_volume
        if cb is not None:
            cb(float(value))

    def _handle_mute(self, _name: str, value: bool | None) -> None:
        if value is None:
            return
        with self._lock:
            cb = self.on_mute
        if cb is not None:
            cb(bool(value))

    def _handle_sub_delay(self, _name: str, value: float | None) -> None:
        if value is None:
            return
        delay = round(float(value), 1)
        with self._lock:
            cb = self.on_sub_delay
        if cb is not None:
            cb(delay)

    def _handle_speed(self, _name: str, value: float | None) -> None:
        if value is None:
            return
        speed = round(float(value), 2)
        with self._lock:
            cb = self.on_speed
        if cb is not None:
            cb(speed)

    @staticmethod
    def _parse_tracks(raw_tracks: list[dict] | None) -> dict[str, list[dict]]:
        audio: list[dict] = []
        sub: list[dict] = []
        if not raw_tracks:
            return {"audio": audio, "sub": sub}
        for t in raw_tracks:
            ttype = t.get("type")
            if ttype not in ("audio", "sub"):
                continue
            track_id = int(t.get("id", 0))
            title = str(t.get("title") or "")
            lang = str(t.get("lang") or "")
            codec = str(t.get("codec") or "")
            selected = bool(t.get("selected", False))
            external = bool(t.get("external", False))
            if ttype == "audio":
                raw_ch = t.get("demux-channel-count") or t.get("audio-channels") or 0
                channels = int(raw_ch) if raw_ch else 0
                label = _format_track_label(track_id, "audio", lang, title, codec, channels, external)
                audio.append({
                    "id": track_id,
                    "title": title,
                    "lang": lang,
                    "codec": codec,
                    "channels": channels,
                    "selected": selected,
                    "external": external,
                    "label": label,
                })
            else:
                label = _format_track_label(track_id, "sub", lang, title, codec, 0, external)
                sub.append({
                    "id": track_id,
                    "title": title,
                    "lang": lang,
                    "codec": codec,
                    "selected": selected,
                    "external": external,
                    "label": label,
                })
        return {"audio": audio, "sub": sub}

    @staticmethod
    def _copy_tracks(tracks: dict[str, list[dict]]) -> dict[str, list[dict]]:
        return {
            "audio": [dict(item) for item in tracks.get("audio", ())],
            "sub": [dict(item) for item in tracks.get("sub", ())],
        }

    def _classify_kind_locked(self, tracks: list[dict]) -> str | None:
        has_real_track = any(
            t.get("type") == "audio" or (t.get("type") == "video" and not t.get("albumart", False))
            for t in tracks
        )
        # Ignore intermediate empty or albumart-only lists while a file is still loading.
        if not has_real_track:
            return None
        has_video = any(
            t.get("type") == "video" and not t.get("albumart", False)
            for t in tracks
        )
        kind = "video" if has_video else "audio"
        if self._pending_kind_emit or kind != self._current_kind:
            self._pending_kind_emit = False
            self._current_kind = kind
            return kind
        return None

    def _handle_track_list(self, _name: str, tracks: list[dict] | None) -> None:
        kind: str | None = None
        kind_cb = None
        parsed_to_emit: dict[str, list[dict]] | None = None
        tracks_cb = None
        with self._lock:
            self._latest_tracks = list(tracks) if tracks else []
            if not self._loading and self._has_loaded:
                kind = self._classify_kind_locked(self._latest_tracks)
                kind_cb = self.on_media_kind
                parsed = self._parse_tracks(self._latest_tracks)
                if parsed != self._last_emitted_tracks:
                    self._last_emitted_tracks = parsed
                    parsed_to_emit = self._copy_tracks(parsed)
                    tracks_cb = self.on_tracks_changed
        if kind_cb is not None and kind is not None:
            kind_cb(kind)
        if tracks_cb is not None and parsed_to_emit is not None:
            tracks_cb(parsed_to_emit)

    def _handle_metadata(self, _name: str, value: dict | None) -> None:
        meta = self._normalize_metadata(value)
        try:
            raw_dur = self._mpv.duration
        except Exception:
            raw_dur = None
        queue_meta_emit = None
        with self._lock:
            self._latest_metadata = meta
            if self._loading or not self._has_loaded:
                return
            cb = self.on_metadata
            if self._last_path and any(meta.values()):
                queue_meta_emit = self._record_mpv_meta_locked(self._last_path, meta, raw_dur)
        if cb is not None:
            cb(dict(meta))
        if queue_meta_emit is not None:
            qm_cb, qm_path, qm_payload = queue_meta_emit
            if qm_cb is not None:
                qm_cb(qm_path, qm_payload)

    def _handle_idle(self, _name: str, idle: bool | None) -> None:
        if not idle:
            return
        with self._lock:
            # Stale idle events from a previous track must not clear a track currently loading.
            if self._loading:
                return
            self._has_loaded = False
            self._current_kind = None
            self._latest_tracks = []
            self._last_emitted_tracks = None
            self._latest_metadata = {"title": "", "artist": "", "album": ""}
            ab_clear_cb = self.on_ab_loop if self._clear_ab_loop_state_locked() else None
            title_cb = self.on_title
            meta_cb = self.on_metadata
            tracks_cb = self.on_tracks_changed
        self._clear_ab_loop_on_mpv()
        if ab_clear_cb is not None:
            ab_clear_cb(None, None)
        if title_cb is not None:
            title_cb("")
        if meta_cb is not None:
            meta_cb({"title": "", "artist": "", "album": ""})
        if tracks_cb is not None:
            tracks_cb({"audio": [], "sub": []})

    def _handle_start_file(self, event) -> None:
        with self._lock:
            if self._closed:
                return
        entry_id = event.as_dict().get("playlist_entry_id")
        mpv_path = self._mpv.path
        with self._lock:
            # Track only the entry ID of the most recently requested file so stale end-file events are ignored.
            if self._last_path is not None and (mpv_path is None or mpv_path == self._last_path):
                self._active_entry_id = entry_id

    def _handle_file_loaded(self, _event) -> None:
        with self._lock:
            if self._closed:
                return
        mpv_path = self._mpv.path
        raw_meta = self._mpv.metadata
        raw_tracks = self._mpv.track_list
        try:
            raw_dur = self._mpv.duration
        except Exception:
            raw_dur = None
        meta = self._normalize_metadata(raw_meta)
        queue_meta_emit = None
        with self._lock:
            if self._closed or self._active_entry_id is None or (mpv_path is not None and mpv_path != self._last_path):
                return
            self._loading = False
            self._has_loaded = True
            self._error_streak = 0
            pause_after_load = self._pause_after_load
            self._pause_after_load = False
            pending_start = self._pending_start_position
            self._pending_start_position = None
            self._latest_metadata = meta
            if raw_tracks is not None:
                self._latest_tracks = list(raw_tracks)
            kind = self._classify_kind_locked(self._latest_tracks)
            parsed = self._parse_tracks(self._latest_tracks)
            self._last_emitted_tracks = parsed
            tracks_to_emit = self._copy_tracks(parsed)
            if self._last_path and any(meta.values()):
                queue_meta_emit = self._record_mpv_meta_locked(self._last_path, meta, raw_dur)
            playing_cb = self.on_playing
            kind_cb = self.on_media_kind
            meta_cb = self.on_metadata
            tracks_cb = self.on_tracks_changed
        if pause_after_load:
            self._mpv.pause = True
        if pending_start is not None and pending_start > 0.0:
            target = pending_start
            if raw_dur is not None and float(raw_dur) > 0.0:
                target = min(target, max(0.0, float(raw_dur) - 0.5))
            if target > 0.0:
                try:
                    self._mpv.seek(target, reference="absolute", precision="exact")
                    with self._lock:
                        self._last_position = target
                        self._last_pos_emit_ts = time.monotonic()
                        pos_cb = self.on_position
                    if pos_cb is not None:
                        pos_cb(target)
                except Exception:
                    pass
        if playing_cb is not None:
            playing_cb(not pause_after_load)
        if kind_cb is not None and kind is not None:
            kind_cb(kind)
        # Emit metadata on every file-loaded so consecutive untagged files never keep stale tags.
        if meta_cb is not None:
            meta_cb(dict(meta))
        if queue_meta_emit is not None:
            qm_cb, qm_path, qm_payload = queue_meta_emit
            if qm_cb is not None:
                qm_cb(qm_path, qm_payload)
        if tracks_cb is not None:
            tracks_cb(tracks_to_emit)

    def _rebuild_play_order_locked(
        self,
        anchor_index: int | None = None,
        avoid_first: int | None = None,
    ) -> None:
        n = len(self._queue)
        if not self._shuffle or n == 0:
            self._play_order = []
            self._play_pos = -1
            return
        if anchor_index is not None and 0 <= anchor_index < n:
            rest = [idx for idx in range(n) if idx != anchor_index]
            random.shuffle(rest)
            self._play_order = [anchor_index] + rest
            self._play_pos = 0
            return
        order = list(range(n))
        random.shuffle(order)
        # Prevent repeating the last finished track immediately after a repeat-all reshuffle.
        if avoid_first is not None and n > 1 and order[0] == avoid_first:
            swap_i = random.randrange(1, n)
            order[0], order[swap_i] = order[swap_i], order[0]
        self._play_order = order
        self._play_pos = 0 if 0 <= self._current_index < n else -1

    def _advance_next_locked(
        self,
        *,
        push_history: bool = True,
        error_mode: bool = False,
    ) -> int | None:
        n = len(self._queue)
        if n == 0 or self._current_index < 0:
            return None
        if not self._shuffle:
            if self._current_index + 1 < n:
                return self._current_index + 1
            if self._repeat == "all":
                if error_mode and n <= 1:
                    return None
                return 0
            return None

        if 0 <= self._play_pos and self._play_pos + 1 < len(self._play_order):
            if push_history:
                self._play_history.append(self._current_index)
            self._play_pos += 1
            return self._play_order[self._play_pos]
        if self._repeat == "all":
            if error_mode and n <= 1:
                return None
            if push_history:
                self._play_history.append(self._current_index)
            self._rebuild_play_order_locked(avoid_first=self._current_index)
            self._play_pos = 0
            return self._play_order[0]
        return None

    def _handle_end_file(self, event) -> None:
        info = event.as_dict()
        raw_reason = info.get("reason", b"")
        reason = raw_reason.decode("utf-8", errors="replace") if isinstance(raw_reason, bytes) else str(raw_reason)
        if reason not in ("eof", "error"):
            return
        entry_id = info.get("playlist_entry_id")

        pending_play = None
        idx_cb = None
        playing_cb = None
        tracks_cb = None
        ended_cb = None
        skipped_cb = None
        ab_clear_cb = None
        skipped_path = ""
        with self._lock:
            if self._active_entry_id is None or entry_id != self._active_entry_id:
                return
            self._active_entry_id = None
            self._has_loaded = False
            self._loading = False
            self._pause_after_load = False
            self._pending_start_position = None
            self._current_kind = None
            self._latest_tracks = []
            self._last_emitted_tracks = None
            self._latest_metadata = {"title": "", "artist": "", "album": ""}

            next_index: int | None = None
            if reason == "eof":
                self._error_streak = 0
                if self._repeat == "one" and 0 <= self._current_index < len(self._queue):
                    next_index = self._current_index
                else:
                    next_index = self._advance_next_locked(push_history=True, error_mode=False)
            else:
                self._error_streak += 1
                candidate = self._advance_next_locked(push_history=True, error_mode=True)
                # Stop once every track in the queue has failed in a row so broken queues never loop.
                if candidate is not None and self._error_streak < len(self._queue):
                    next_index = candidate

            if next_index is not None:
                if reason == "error" and 0 <= self._current_index < len(self._queue):
                    skipped_path = self._queue[self._current_index]
                    skipped_cb = self.on_track_skipped
                same_track_repeat = reason == "eof" and next_index == self._current_index
                pending_play = self._prepare_play_locked(
                    next_index,
                    start_position=0.0 if same_track_repeat else None,
                )
            else:
                self._current_index = -1
                self._play_pos = -1
                self._play_history.clear()
                self._play_gen += 1
                ab_clear_cb = self.on_ab_loop if self._clear_ab_loop_state_locked() else None
                idx_cb = self.on_index_changed
                playing_cb = self.on_playing
                tracks_cb = self.on_tracks_changed
                ended_cb = self.on_ended

        if pending_play is not None:
            if skipped_cb is not None and skipped_path:
                skipped_cb(skipped_path)
            self._dispatch_play(pending_play)
            return

        self._clear_ab_loop_on_mpv()
        if ab_clear_cb is not None:
            ab_clear_cb(None, None)
        if idx_cb is not None:
            idx_cb(-1, "")
        if playing_cb is not None:
            playing_cb(False)
        if tracks_cb is not None:
            tracks_cb({"audio": [], "sub": []})
        if ended_cb is not None:
            ended_cb(reason)

    def set_queue(
        self,
        paths: list[str],
        start_index: int = 0,
        start_position: float | None = None,
    ) -> None:
        cleaned = [str(p) for p in paths if p]
        if not cleaned:
            self.clear_queue()
            return
        with self._lock:
            self._cancel_pending_tags_locked()
            self._queue = cleaned
            self._error_streak = 0
            self._play_history.clear()
            target = max(0, min(len(self._queue) - 1, int(start_index)))
            if self._shuffle:
                self._rebuild_play_order_locked(anchor_index=target)
            else:
                self._play_order = []
                self._play_pos = -1
            queue_cb = self.on_queue_changed
            queue_copy = list(self._queue)
            pending_play = self._prepare_play_locked(target, start_position=start_position)
            tag_gen, to_read = self._collect_uncached_locked()
        if queue_cb is not None:
            queue_cb(queue_copy)
        self._dispatch_play(pending_play)
        self._submit_tag_tasks(tag_gen, to_read)

    def enqueue(self, paths: list[str]) -> None:
        cleaned = [str(p) for p in paths if p]
        if not cleaned:
            return
        idle_active = bool(self._mpv.idle_active)
        pending_play = None
        with self._lock:
            was_idle = self._current_index < 0 or (
                not self._loading and not self._has_loaded and idle_active
            )
            insert_at = len(self._queue)
            self._queue.extend(cleaned)
            new_indices = list(range(insert_at, len(self._queue)))
            if self._shuffle:
                if was_idle:
                    self._play_history.clear()
                    self._rebuild_play_order_locked(anchor_index=insert_at)
                else:
                    # Splice newly added items into random spots after the current play position.
                    rem_start = max(0, self._play_pos + 1)
                    for new_idx in new_indices:
                        ins_pos = random.randint(rem_start, len(self._play_order))
                        self._play_order.insert(ins_pos, new_idx)
            queue_cb = self.on_queue_changed
            queue_copy = list(self._queue)
            if was_idle:
                self._error_streak = 0
                pending_play = self._prepare_play_locked(insert_at)
            tag_gen, to_read = self._collect_uncached_locked()
        if queue_cb is not None:
            queue_cb(queue_copy)
        self._dispatch_play(pending_play)
        self._submit_tag_tasks(tag_gen, to_read)

    def play_index(self, i: int, start_position: float | None = None) -> None:
        with self._lock:
            if not (0 <= i < len(self._queue)):
                return
            if self._shuffle:
                if 0 <= self._current_index < len(self._queue) and i != self._current_index:
                    self._play_history.append(self._current_index)
                if i in self._play_order:
                    self._play_pos = self._play_order.index(i)
                else:
                    self._rebuild_play_order_locked(anchor_index=i)
            self._error_streak = 0
            pending_play = self._prepare_play_locked(i, start_position=start_position)
        self._dispatch_play(pending_play)

    def next(self) -> None:
        pending_play = None
        with self._lock:
            target = self._advance_next_locked(push_history=True, error_mode=False)
            if target is not None:
                self._error_streak = 0
                pending_play = self._prepare_play_locked(target)
        self._dispatch_play(pending_play)

    def previous(self) -> None:
        mpv_pos = self._mpv.time_pos
        restart_same = False
        has_loaded = False
        pending_play = None
        with self._lock:
            if not self._queue or self._current_index < 0:
                return
            has_loaded = self._has_loaded
            current_pos = float(mpv_pos) if mpv_pos is not None else self._last_position
            if current_pos > 3.0:
                restart_same = True
                target = self._current_index
            elif self._shuffle:
                if self._play_history:
                    target = self._play_history.pop()
                    if self._play_pos > 0 and self._play_order[self._play_pos - 1] == target:
                        self._play_pos -= 1
                    elif target in self._play_order:
                        self._play_pos = self._play_order.index(target)
                else:
                    restart_same = True
                    target = self._current_index
            elif self._current_index > 0:
                target = self._current_index - 1
            elif self._repeat == "all":
                target = len(self._queue) - 1
            else:
                restart_same = True
                target = 0
            self._error_streak = 0
            if not (restart_same and has_loaded):
                pending_play = self._prepare_play_locked(
                    target,
                    start_position=0.0 if restart_same else None,
                )

        if restart_same and has_loaded:
            self.seek_to(0.0)
        else:
            self._dispatch_play(pending_play)

    def remove_at(self, i: int) -> None:
        pending_play = None
        stop_reason: str | None = None
        emit_idx = False
        with self._lock:
            if not (0 <= i < len(self._queue)):
                return
            self._queue.pop(i)
            old_current = self._current_index
            old_play_pos = self._play_pos
            if self._shuffle:
                self._play_order = [
                    (idx - 1 if idx > i else idx)
                    for idx in self._play_order
                    if idx != i
                ]
                self._play_history = [
                    (idx - 1 if idx > i else idx)
                    for idx in self._play_history
                    if idx != i
                ]
            queue_cb = self.on_queue_changed
            queue_copy = list(self._queue)
            if not self._queue:
                self._cancel_pending_tags_locked()
                self._last_path = None
                self._play_order = []
                self._play_pos = -1
                self._play_history.clear()
                stop_reason = "stop"
            elif i < old_current:
                self._current_index -= 1
                if self._shuffle:
                    self._play_pos = self._play_order.index(self._current_index)
                emit_idx = True
            elif i == old_current:
                if self._shuffle:
                    if 0 <= old_play_pos < len(self._play_order):
                        self._play_pos = old_play_pos
                        pending_play = self._prepare_play_locked(self._play_order[self._play_pos])
                    elif self._repeat == "all" and self._play_order:
                        self._rebuild_play_order_locked()
                        self._play_pos = 0
                        pending_play = self._prepare_play_locked(self._play_order[0])
                    else:
                        self._play_pos = -1
                        stop_reason = "stop"
                else:
                    if i < len(self._queue):
                        pending_play = self._prepare_play_locked(i)
                    elif self._repeat == "all":
                        pending_play = self._prepare_play_locked(0)
                    else:
                        stop_reason = "stop"
                self._error_streak = 0
            else:
                if self._shuffle and 0 <= self._current_index < len(self._queue):
                    self._play_pos = self._play_order.index(self._current_index)
                emit_idx = True

        if queue_cb is not None:
            queue_cb(queue_copy)
        if stop_reason is not None:
            self._stop_to_idle(stop_reason)
        elif pending_play is not None:
            self._dispatch_play(pending_play)
        elif emit_idx:
            self._emit_index_changed()

    def move(self, from_i: int, to_i: int) -> None:
        def remap(idx: int) -> int:
            if idx == from_i:
                return to_i
            if from_i < idx <= to_i:
                return idx - 1
            if to_i <= idx < from_i:
                return idx + 1
            return idx

        with self._lock:
            n = len(self._queue)
            if not (0 <= from_i < n and 0 <= to_i < n) or from_i == to_i:
                return
            item = self._queue.pop(from_i)
            self._queue.insert(to_i, item)
            if self._current_index >= 0:
                self._current_index = remap(self._current_index)
            if self._shuffle:
                self._play_order = [remap(idx) for idx in self._play_order]
                self._play_history = [remap(idx) for idx in self._play_history]
                if 0 <= self._current_index < len(self._queue):
                    self._play_pos = self._play_order.index(self._current_index)
        self._emit_queue_changed()
        self._emit_index_changed()

    def clear_queue(self) -> None:
        with self._lock:
            self._cancel_pending_tags_locked()
            self._queue.clear()
            self._play_order.clear()
            self._play_pos = -1
            self._play_history.clear()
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

    def set_shuffle(self, enabled: bool) -> None:
        flag = bool(enabled)
        with self._lock:
            if self._closed or self._shuffle == flag:
                return
            self._shuffle = flag
            self._play_history.clear()
            if flag:
                anchor = self._current_index if 0 <= self._current_index < len(self._queue) else None
                self._rebuild_play_order_locked(anchor_index=anchor)
            else:
                self._play_order = []
                self._play_pos = -1
            cb = self.on_shuffle
        if cb is not None:
            cb(flag)

    def get_shuffle(self) -> bool:
        with self._lock:
            return self._shuffle

    def can_next(self) -> bool:
        with self._lock:
            if not self._queue or self._current_index < 0:
                return False
            if self._repeat == "all":
                return True
            if self._shuffle:
                return 0 <= self._play_pos and self._play_pos + 1 < len(self._play_order)
            return self._current_index + 1 < len(self._queue)

    def can_previous(self) -> bool:
        with self._lock:
            return bool(self._queue and self._current_index >= 0)

    def get_position(self) -> float:
        with self._lock:
            if self._closed or self._loading or not self._has_loaded:
                return 0.0
            fallback = self._last_position
        try:
            pos = self._mpv.time_pos
        except Exception:
            pos = None
        return float(pos) if pos is not None else fallback

    def load(self, path: str, start_position: float | None = None) -> None:
        self.set_queue([path], 0, start_position=start_position)

    def toggle_pause(self) -> None:
        idle_active = bool(self._mpv.idle_active)
        pending_play = None
        should_toggle_mpv = False
        with self._lock:
            if self._loading:
                # Defer pause/unpause until file-loaded rather than restarting the load.
                self._pause_after_load = not self._pause_after_load
                return
            if idle_active or not self._has_loaded:
                if not self._queue:
                    return
                # Start from track 0 (or fresh shuffled order) when a finished queue left index at -1.
                if self._shuffle and self._current_index < 0:
                    self._rebuild_play_order_locked()
                    self._play_pos = 0
                    start_idx = self._play_order[0]
                else:
                    start_idx = self._current_index if 0 <= self._current_index < len(self._queue) else 0
                self._error_streak = 0
                pending_play = self._prepare_play_locked(start_idx)
            else:
                should_toggle_mpv = True

        if pending_play is not None:
            self._dispatch_play(pending_play)
        elif should_toggle_mpv:
            self._mpv.pause = not bool(self._mpv.pause)

    def seek_to(self, seconds: float) -> None:
        idle_active = bool(self._mpv.idle_active)
        dur = self._mpv.duration
        with self._lock:
            if idle_active or self._loading or not self._has_loaded:
                return
            self._last_pos_emit_ts = 0.0
        target = max(0.0, float(seconds))
        # Clamp only against known positive durations so unknown/zero durations never clamp to 0.
        if dur is not None and float(dur) > 0.0:
            target = min(target, max(0.0, float(dur) - 0.5))
        try:
            # Exact seeking avoids snapping back to an earlier keyframe on long-GOP videos.
            self._mpv.seek(target, reference="absolute", precision="exact")
        except Exception:
            # Seeking can fail transiently while media is loading or ending.
            pass

    def seek_by(self, delta: float) -> None:
        idle_active = bool(self._mpv.idle_active)
        pos = self._mpv.time_pos
        dur = self._mpv.duration
        with self._lock:
            if idle_active or self._loading or not self._has_loaded:
                return
            last_pos = self._last_position
            self._last_pos_emit_ts = 0.0
        amount = float(delta)
        if dur is not None and float(dur) > 0.0:
            max_pos = max(0.0, float(dur) - 0.5)
            current = float(pos) if pos is not None else last_pos
            if amount > 0.0:
                remaining = max_pos - current
                # Stop at dur - 0.5 without seeking backwards or crossing EOF.
                if remaining <= 0.0:
                    return
                amount = min(amount, remaining)
        try:
            # Relative exact seek relies on mpv's live position and prevents backward keyframe snaps.
            self._mpv.seek(amount, reference="relative", precision="exact")
        except Exception:
            pass

    def set_volume(self, value: float) -> None:
        self._mpv.volume = max(0.0, min(100.0, float(value)))

    def get_volume(self) -> float:
        vol = self._mpv.volume
        return float(vol) if vol is not None else 100.0

    def set_mute(self, muted: bool) -> None:
        self._mpv.mute = bool(muted)

    def get_mute(self) -> bool:
        return bool(self._mpv.mute)

    def get_tracks(self) -> dict[str, list[dict]]:
        with self._lock:
            if self._loading or not self._has_loaded:
                return {"audio": [], "sub": []}
            return self._parse_tracks(self._latest_tracks)

    def _track_lang_by_id_locked(self, ttype: str, track_id: int, raw_tracks: list[dict] | None) -> str | None:
        source = raw_tracks if raw_tracks is not None else self._latest_tracks
        for t in self._parse_tracks(source).get(ttype, ()):
            if t["id"] == track_id:
                return _is_known_lang(str(t.get("lang", "")))
        return None

    def _remember_audio_lang(self, lang: str | None) -> None:
        known = _is_known_lang(lang)
        if known is None:
            return
        with self._lock:
            if self._closed:
                return
            self._preferred_audio_lang = known
        self._settings.set_preferred_audio_lang(known)
        try:
            self._mpv._set_property("alang", known)
        except Exception:
            pass

    def _remember_sub_lang(self, lang_or_off: str | None) -> None:
        if lang_or_off == "":
            val = ""
        else:
            known = _is_known_lang(lang_or_off)
            if known is None:
                return
            val = known
        with self._lock:
            if self._closed:
                return
            self._preferred_sub_lang = val
        self._settings.set_preferred_sub_lang(val)
        try:
            self._mpv._set_property("slang", val)
        except Exception:
            pass

    def set_audio_track(self, track_id: int) -> None:
        try:
            raw_tracks = self._mpv.track_list
        except Exception:
            raw_tracks = None
        with self._lock:
            if self._loading or not self._has_loaded:
                return
            lang = self._track_lang_by_id_locked("audio", int(track_id), raw_tracks)
        self._mpv.aid = int(track_id)
        if lang is not None:
            self._remember_audio_lang(lang)

    def set_sub_track(self, track_id: int | None) -> None:
        try:
            raw_tracks = self._mpv.track_list
        except Exception:
            raw_tracks = None
        with self._lock:
            if self._loading or not self._has_loaded:
                return
            lang = (
                ""
                if track_id is None
                else self._track_lang_by_id_locked("sub", int(track_id), raw_tracks)
            )
        if track_id is None:
            self._mpv.sid = "no"
            self._remember_sub_lang("")
        else:
            self._mpv.sub_visibility = True
            self._mpv.sid = int(track_id)
            if lang is not None:
                self._remember_sub_lang(lang)

    def add_subtitle(self, path: str) -> None:
        if not path:
            return
        idle_active = bool(self._mpv.idle_active)
        with self._lock:
            if idle_active or self._loading or not self._has_loaded:
                return
        try:
            self._mpv.sub_visibility = True
            self._mpv.sub_add(str(path), "select")
        except Exception:
            pass

    def cycle_audio(self) -> str | None:
        raw_tracks = self._mpv.track_list
        with self._lock:
            if self._loading or not self._has_loaded:
                return None
            audio_tracks = self._parse_tracks(raw_tracks or self._latest_tracks)["audio"]
        if len(audio_tracks) <= 1:
            return None
        cur_idx = next((i for i, t in enumerate(audio_tracks) if t["selected"]), -1)
        next_track = audio_tracks[(cur_idx + 1) % len(audio_tracks)]
        self._mpv.aid = int(next_track["id"])
        self._remember_audio_lang(str(next_track.get("lang", "")))
        return str(next_track["label"])

    def cycle_sub(self) -> str | None:
        raw_tracks = self._mpv.track_list
        with self._lock:
            if self._loading or not self._has_loaded:
                return None
            sub_tracks = self._parse_tracks(raw_tracks or self._latest_tracks)["sub"]
        if not sub_tracks:
            return None
        cur_idx = next((i for i, t in enumerate(sub_tracks) if t["selected"]), None)
        if cur_idx is None:
            next_sub = sub_tracks[0]
            self._mpv.sub_visibility = True
            self._mpv.sid = int(next_sub["id"])
            self._remember_sub_lang(str(next_sub.get("lang", "")))
            return str(next_sub["label"])
        if cur_idx + 1 < len(sub_tracks):
            next_sub = sub_tracks[cur_idx + 1]
            self._mpv.sub_visibility = True
            self._mpv.sid = int(next_sub["id"])
            self._remember_sub_lang(str(next_sub.get("lang", "")))
            return str(next_sub["label"])
        self._mpv.sid = "no"
        self._remember_sub_lang("")
        return "Off"

    def set_sub_auto(self, mode: str) -> None:
        if mode not in SUB_AUTO_MODES:
            return
        with self._lock:
            if self._closed or self._sub_auto == mode:
                return
            self._sub_auto = mode
            cb = self.on_sub_auto
        self._apply_sub_auto_to_mpv(mode)
        self._settings.set_sub_auto(mode)
        if cb is not None:
            cb(mode)

    def get_sub_auto(self) -> str:
        with self._lock:
            return self._sub_auto

    def get_preferred_languages(self) -> tuple[str | None, str | None]:
        with self._lock:
            return self._preferred_audio_lang, self._preferred_sub_lang

    def forget_language_choices(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._preferred_audio_lang = None
            self._preferred_sub_lang = None
        self._settings.set_preferred_audio_lang(None)
        self._settings.set_preferred_sub_lang(None)
        self._apply_lang_prefs_to_mpv(reset_track_ids=False)

    def frame_step(self) -> None:
        with self._lock:
            if self._closed or self._loading or not self._has_loaded or self._current_kind != "video":
                return
            self._last_pos_emit_ts = 0.0
        try:
            if self._mpv.idle_active:
                return
            self._mpv.command("frame-step")
            new_pos = self._mpv.time_pos
        except Exception:
            return
        if new_pos is not None:
            val = float(new_pos)
            with self._lock:
                self._last_position = val
                cb = self.on_position
            if cb is not None:
                cb(val)

    def frame_back_step(self) -> None:
        with self._lock:
            if self._closed or self._loading or not self._has_loaded or self._current_kind != "video":
                return
            self._last_pos_emit_ts = 0.0
        try:
            if self._mpv.idle_active:
                return
            self._mpv.command("frame-back-step")
            new_pos = self._mpv.time_pos
        except Exception:
            return
        if new_pos is not None:
            val = float(new_pos)
            with self._lock:
                self._last_position = val
                cb = self.on_position
            if cb is not None:
                cb(val)

    def screenshot(self) -> str | None:
        with self._lock:
            if self._closed or self._loading or not self._has_loaded or self._current_kind != "video":
                return None
            last_path = self._last_path
            base_dir = (
                self._screenshot_dir
                if self._screenshot_dir is not None
                else _default_screenshot_dir()
            )
        try:
            if self._mpv.idle_active:
                return None
        except Exception:
            return None

        pos_s = max(0, int(self.get_position()))
        hh, rem = divmod(pos_s, 3600)
        mm, ss = divmod(rem, 60)
        ts = f"{hh:02d}-{mm:02d}-{ss:02d}"
        raw_stem = Path(last_path).stem if last_path else "media"
        safe_stem = re.sub(r'[\\/:*?"<>|\x00]+', "_", raw_stem).strip().strip(".") or "media"

        try:
            base_dir.mkdir(parents=True, exist_ok=True)
            with self._lock:
                if self._closed:
                    return None
                counter = 1
                while True:
                    candidate = base_dir / f"{safe_stem}_{ts}_{counter}.png"
                    cand_str = str(candidate)
                    if cand_str not in self._screenshot_inflight and not candidate.exists():
                        self._screenshot_inflight.add(cand_str)
                        break
                    counter += 1
        except Exception:
            with self._lock:
                cb_fail = self.on_screenshot_failed
            if cb_fail is not None:
                cb_fail()
            return None

        def _capture_worker(target: Path, target_str: str) -> None:
            ok = False
            try:
                with self._lock:
                    if self._closed:
                        return
                self._mpv.command("screenshot-to-file", target_str, "subtitles")
                ok = target.is_file() and target.stat().st_size > 0
            except Exception:
                ok = False
            finally:
                with self._lock:
                    self._screenshot_inflight.discard(target_str)
                    if self._closed:
                        cb_ok = None
                        cb_fail = None
                    else:
                        cb_ok = self.on_screenshot
                        cb_fail = self.on_screenshot_failed
            if ok:
                if cb_ok is not None:
                    cb_ok(target_str)
            elif cb_fail is not None:
                cb_fail()

        try:
            self._screenshot_executor.submit(_capture_worker, candidate, cand_str)
        except Exception:
            with self._lock:
                self._screenshot_inflight.discard(cand_str)
                cb_fail = self.on_screenshot_failed
            if cb_fail is not None:
                cb_fail()
            return None

        return cand_str

    def get_ab_loop(self) -> tuple[float | None, float | None]:
        with self._lock:
            return self._ab_loop_a, self._ab_loop_b

    def clear_ab_loop(self) -> None:
        with self._lock:
            if self._closed:
                return
            had = self._clear_ab_loop_state_locked()
            cb = self.on_ab_loop
        self._clear_ab_loop_on_mpv()
        if had and cb is not None:
            cb(None, None)

    def cycle_ab_loop(self) -> tuple[float | None, float | None] | None:
        with self._lock:
            if self._closed or self._loading or not self._has_loaded:
                return None
        try:
            if self._mpv.idle_active:
                return None
            dur = self._mpv.duration
        except Exception:
            return None

        pos = round(max(0.0, self.get_position()), 3)
        with self._lock:
            if self._closed or self._loading or not self._has_loaded:
                return None
            cur_a, cur_b = self._ab_loop_a, self._ab_loop_b
            cb = self.on_ab_loop
            if cur_a is None:
                self._ab_loop_a = pos
                self._ab_loop_b = None
                new_a, new_b = pos, None
            elif cur_b is None:
                a_val = cur_a
                b_val = pos
                if b_val < a_val:
                    a_val, b_val = b_val, a_val
                elif abs(b_val - a_val) < 0.01:
                    limit = float(dur) if dur is not None and float(dur) > 0.0 else None
                    b_val = round(min(limit, a_val + 0.05) if limit is not None else a_val + 0.05, 3)
                self._ab_loop_a = a_val
                self._ab_loop_b = b_val
                new_a, new_b = a_val, b_val
            else:
                self._ab_loop_a = None
                self._ab_loop_b = None
                new_a, new_b = None, None

        try:
            self._mpv._set_property("ab-loop-a", new_a if new_a is not None else "no")
            self._mpv._set_property("ab-loop-b", new_b if new_b is not None else "no")
        except Exception:
            pass
        if cb is not None:
            cb(new_a, new_b)
        return new_a, new_b

    def set_sub_delay(self, seconds: float) -> None:
        self._mpv.sub_delay = round(float(seconds), 1)

    def get_sub_delay(self) -> float:
        with self._lock:
            if self._closed:
                return 0.0
        try:
            val = self._mpv.sub_delay
        except mpv.ShutdownError:
            return 0.0
        return round(float(val), 1) if val is not None else 0.0

    def _probe_sub_options(self) -> None:
        try:
            ver = self._mpv._get_property("mpv-version")
            self._mpv_version = str(ver) if ver else "unknown"
        except Exception:
            self._mpv_version = "unknown"

        supported: dict[str, bool] = {}
        for opt, probe_val in _SUB_OPTION_PROBES:
            try:
                self._mpv._set_property(opt, probe_val)
                self._mpv._get_property(opt)
                supported[opt] = True
            except Exception:
                supported[opt] = False
        self._supported_sub_options = supported

    def get_sub_style_support(self) -> dict[str, bool]:
        with self._lock:
            return dict(self._supported_sub_options)

    def get_mpv_version(self) -> str:
        with self._lock:
            return self._mpv_version

    def _set_mpv_option(self, opt: str, val: object) -> None:
        if not self._supported_sub_options.get(opt, False):
            return
        try:
            self._mpv._set_property(opt, val)
        except Exception:
            pass

    def _apply_sub_style_to_mpv(self, style: dict[str, object]) -> None:
        with self._lock:
            if self._closed:
                return
        if not bool(style.get("enabled", True)):
            # Reset every style property to mpv's built-in defaults so subtitles render unstyled.
            for opt, default_val in _MPV_SUB_STYLE_DEFAULTS:
                self._set_mpv_option(opt, default_val)
            return

        font = str(style["font"])
        outline_size = float(style["outline_size"]) if style["outline_on"] else 0.0
        shadow_offset = float(style["shadow_offset"]) if style["shadow_on"] else 0.0
        back_color = (
            _format_argb_color(str(style["bg_color"]), float(style["bg_opacity"]))
            if style["bg_on"]
            else "#00000000"
        )
        border_style = _BORDER_STYLE_TO_MPV.get(
            str(style["border_style"]), "outline-and-shadow"
        )
        pairs: tuple[tuple[str, object], ...] = (
            ("sub-font", font if font else "sans-serif"),
            ("sub-font-size", int(style["size"])),
            ("sub-bold", bool(style["bold"])),
            ("sub-italic", bool(style["italic"])),
            ("sub-spacing", float(style["spacing"])),
            ("sub-color", _format_argb_color(str(style["color"]), float(style["opacity"]))),
            ("sub-border-color", _format_argb_color(str(style["outline_color"]), 1.0)),
            ("sub-border-size", outline_size),
            ("sub-shadow-color", _format_argb_color(str(style["shadow_color"]), 1.0)),
            ("sub-shadow-offset", shadow_offset),
            ("sub-back-color", back_color),
            ("sub-border-style", border_style),
            ("sub-blur", float(style["blur"])),
            ("sub-margin-y", int(style["margin_y"])),
            ("sub-margin-x", int(style["margin_x"])),
            ("sub-pos", int(style["position"])),
            ("sub-ass-override", "force" if style["force_style"] else "no"),
        )
        for opt, val in pairs:
            self._set_mpv_option(opt, val)

    def _commit_sub_style(self, candidate: dict[str, object]) -> None:
        normalized = _normalize_sub_style(candidate)
        with self._lock:
            if self._closed:
                return
            self._sub_style = normalized
            cb = self.on_sub_style
            snap = dict(self._sub_style)
            presets_snap = {k: dict(v) for k, v in self._user_presets.items()}
        self._apply_sub_style_to_mpv(snap)
        _save_sub_style_store(self._settings, snap, presets_snap)
        if cb is not None:
            cb(snap)

    def _presets_snapshot_locked(self) -> list[dict[str, object]]:
        items: list[dict[str, object]] = [
            {"name": str(p["name"]), "style": dict(p["style"]), "user": False}
            for p in SUB_STYLE_PRESETS
        ]
        for name, pstyle in self._user_presets.items():
            items.append({"name": name, "style": dict(pstyle), "user": True})
        return items

    def apply_sub_style(self, style: dict[str, object]) -> None:
        self._commit_sub_style(style)

    def get_sub_style(self) -> dict[str, object]:
        with self._lock:
            return dict(self._sub_style)

    def set_sub_style_value(self, key: str, value: object) -> None:
        if key not in DEFAULT_SUB_STYLE:
            return
        with self._lock:
            candidate = dict(self._sub_style)
        candidate[key] = value
        self._commit_sub_style(candidate)

    def reset_sub_style(self) -> None:
        self._commit_sub_style(dict(DEFAULT_SUB_STYLE))

    def set_sub_style_enabled(self, enabled: bool) -> None:
        self.set_sub_style_value("enabled", bool(enabled))

    def get_sub_presets(self) -> list[dict[str, object]]:
        with self._lock:
            return self._presets_snapshot_locked()

    def save_sub_preset(self, name: str) -> bool:
        clean_name = name.strip() if isinstance(name, str) else ""
        if not clean_name or clean_name.casefold() in _BUILTIN_PRESET_NAMES:
            return False
        with self._lock:
            if self._closed:
                return False
            # Case-insensitive user preset replacement updates the existing entry cleanly.
            existing_key = next(
                (k for k in self._user_presets if k.casefold() == clean_name.casefold()),
                None,
            )
            if existing_key is not None and existing_key != clean_name:
                del self._user_presets[existing_key]
            preset_style = dict(self._sub_style)
            preset_style["enabled"] = True
            self._user_presets[clean_name] = preset_style
            style_snap = dict(self._sub_style)
            presets_snap = {k: dict(v) for k, v in self._user_presets.items()}
            cb = self.on_sub_presets_changed
            payload = self._presets_snapshot_locked()
        _save_sub_style_store(self._settings, style_snap, presets_snap)
        if cb is not None:
            cb(payload)
        return True

    def delete_sub_preset(self, name: str) -> bool:
        clean_name = name.strip() if isinstance(name, str) else ""
        if not clean_name or clean_name.casefold() in _BUILTIN_PRESET_NAMES:
            return False
        with self._lock:
            if self._closed:
                return False
            target_key = next(
                (k for k in self._user_presets if k.casefold() == clean_name.casefold()),
                None,
            )
            if target_key is None:
                return False
            del self._user_presets[target_key]
            style_snap = dict(self._sub_style)
            presets_snap = {k: dict(v) for k, v in self._user_presets.items()}
            cb = self.on_sub_presets_changed
            payload = self._presets_snapshot_locked()
        _save_sub_style_store(self._settings, style_snap, presets_snap)
        if cb is not None:
            cb(payload)
        return True

    def set_sub_font(self, family: str) -> None:
        self.set_sub_style_value("font", family.strip() if isinstance(family, str) else "")

    def get_sub_font(self) -> str:
        with self._lock:
            return str(self._sub_style["font"])

    def set_sub_size(self, size: int) -> None:
        self.set_sub_style_value("size", size)

    def get_sub_size(self) -> int:
        with self._lock:
            return int(self._sub_style["size"])

    def set_sub_color(self, color: str) -> None:
        self.set_sub_style_value("color", color)

    def get_sub_color(self) -> str:
        with self._lock:
            return str(self._sub_style["color"])

    def set_sub_outline_color(self, color: str) -> None:
        self.set_sub_style_value("outline_color", color)

    def get_sub_outline_color(self) -> str:
        with self._lock:
            return str(self._sub_style["outline_color"])

    def set_sub_outline_size(self, size: float) -> None:
        self.set_sub_style_value("outline_size", size)

    def get_sub_outline_size(self) -> float:
        with self._lock:
            return float(self._sub_style["outline_size"])

    def set_sub_shadow(self, offset: float) -> None:
        with self._lock:
            candidate = dict(self._sub_style)
        val = float(offset)
        candidate["shadow_on"] = val > 0.0
        if val > 0.0:
            candidate["shadow_offset"] = val
        self._commit_sub_style(candidate)

    def get_sub_shadow(self) -> float:
        with self._lock:
            return float(self._sub_style["shadow_offset"]) if self._sub_style["shadow_on"] else 0.0

    def set_sub_background(self, opacity: float) -> None:
        with self._lock:
            candidate = dict(self._sub_style)
        val = float(opacity)
        candidate["bg_on"] = val > 0.0
        if val > 0.0:
            candidate["bg_opacity"] = val
        self._commit_sub_style(candidate)

    def get_sub_background(self) -> float:
        with self._lock:
            return float(self._sub_style["bg_opacity"]) if self._sub_style["bg_on"] else 0.0

    def set_sub_bold(self, bold: bool) -> None:
        self.set_sub_style_value("bold", bool(bold))

    def get_sub_bold(self) -> bool:
        with self._lock:
            return bool(self._sub_style["bold"])

    def set_sub_position(self, pos: int) -> None:
        self.set_sub_style_value("position", pos)

    def get_sub_position(self) -> int:
        with self._lock:
            return int(self._sub_style["position"])

    def set_sub_force_style(self, force: bool) -> None:
        self.set_sub_style_value("force_style", bool(force))

    def get_sub_force_style(self) -> bool:
        with self._lock:
            return bool(self._sub_style["force_style"])

    def _set_picture_prop(self, prop: str, value: int | float) -> None:
        clamped = _clamp_int(value, PICTURE_MIN, PICTURE_MAX, 0)
        with self._lock:
            if self._closed or self._picture.get(prop) == clamped:
                return
            self._picture[prop] = clamped
            snap = dict(self._picture)
            cb = self.on_picture
        try:
            self._mpv._set_property(prop, clamped)
        except Exception:
            pass
        if cb is not None:
            cb(snap)

    def set_brightness(self, value: int | float) -> None:
        self._set_picture_prop("brightness", value)

    def get_brightness(self) -> int:
        with self._lock:
            return int(self._picture["brightness"])

    def set_contrast(self, value: int | float) -> None:
        self._set_picture_prop("contrast", value)

    def get_contrast(self) -> int:
        with self._lock:
            return int(self._picture["contrast"])

    def set_saturation(self, value: int | float) -> None:
        self._set_picture_prop("saturation", value)

    def get_saturation(self) -> int:
        with self._lock:
            return int(self._picture["saturation"])

    def set_gamma(self, value: int | float) -> None:
        self._set_picture_prop("gamma", value)

    def get_gamma(self) -> int:
        with self._lock:
            return int(self._picture["gamma"])

    def get_picture(self) -> dict[str, int]:
        with self._lock:
            return dict(self._picture)

    def reset_picture(self) -> None:
        with self._lock:
            if self._closed:
                return
            changed = any(self._picture[p] != 0 for p in PICTURE_PROPS)
            if not changed:
                return
            for prop in PICTURE_PROPS:
                self._picture[prop] = 0
            snap = dict(self._picture)
            cb = self.on_picture
        for prop in PICTURE_PROPS:
            try:
                self._mpv._set_property(prop, 0)
            except Exception:
                pass
        if cb is not None:
            cb(snap)

    def set_speed(self, speed: float) -> None:
        self._mpv.speed = max(0.25, min(3.0, round(float(speed), 2)))

    def get_speed(self) -> float:
        with self._lock:
            if self._closed:
                return 1.0
        try:
            val = self._mpv.speed
        except mpv.ShutdownError:
            return 1.0
        return round(float(val), 2) if val is not None else 1.0

    def get_path(self) -> str | None:
        with self._lock:
            return self._last_path

    def set_hwdec(self, mode: str) -> None:
        with self._lock:
            if self._closed:
                return
        try:
            self._mpv.hwdec = str(mode)
        except Exception:
            pass

    def get_hwdec(self) -> str:
        with self._lock:
            if self._closed:
                return "no"
        try:
            return str(self._mpv.hwdec or "no")
        except Exception:
            return "no"

    def get_perf_stats(self) -> dict[str, object]:
        with self._lock:
            if self._closed:
                return {
                    "vf_fps": 0.0,
                    "frame_drops": 0,
                    "vo_delayed": 0,
                    "hwdec": "no",
                }
        try:
            vf_fps = float(self._mpv._get_property("estimated-vf-fps") or 0.0)
        except Exception:
            vf_fps = 0.0
        try:
            drops = int(self._mpv._get_property("frame-drop-count") or 0)
        except Exception:
            drops = 0
        try:
            delayed = int(self._mpv._get_property("vo-delayed-frame-count") or 0)
        except Exception:
            delayed = 0
        try:
            hwdec = str(self._mpv._get_property("hwdec-current") or "no")
        except Exception:
            hwdec = "no"
        return {
            "vf_fps": vf_fps,
            "frame_drops": drops,
            "vo_delayed": delayed,
            "hwdec": hwdec,
        }

    def shutdown(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._cancel_pending_tags_locked()
        self._settings.flush()
        self._tag_executor.shutdown(wait=False, cancel_futures=True)
        self._screenshot_executor.shutdown(wait=False, cancel_futures=True)
        # Free render context and drain mpv's event thread before terminate() so in-flight callbacks never hit a freed handle.
        self.free_render_context()
        try:
            self._mpv.quit()
            self._mpv.wait_for_shutdown(timeout=1.0)
        except Exception:
            pass
        self._mpv.terminate()
        with self._lock:
            self.on_position = None
            self.on_duration = None
            self.on_playing = None
            self.on_title = None
            self.on_volume = None
            self.on_mute = None
            self.on_media_kind = None
            self.on_metadata = None
            self.on_tracks_changed = None
            self.on_sub_delay = None
            self.on_sub_auto = None
            self.on_sub_style = None
            self.on_sub_presets_changed = None
            self.on_picture = None
            self.on_shuffle = None
            self.on_speed = None
            self.on_ended = None
            self.on_track_skipped = None
            self.on_queue_changed = None
            self.on_queue_meta = None
            self.on_index_changed = None
            self.on_screenshot = None
            self.on_screenshot_failed = None
            self.on_ab_loop = None
            self.resume_provider = None
