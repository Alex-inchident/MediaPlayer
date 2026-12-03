import atexit
import json
import os
import tempfile
import threading
import time
import weakref
from pathlib import Path

APP_DIR_NAME = "MediaPlayer"
REPEAT_MODES = ("off", "all", "one")
SUB_AUTO_MODES = ("no", "exact", "fuzzy", "all")
MAX_RESUME_ENTRIES = 200
RESUME_MIN_DURATION_S = 300.0
RESUME_NEAR_END_S = 30.0
RESUME_REWIND_S = 2.0


def settings_config_path(app_name: str = APP_DIR_NAME) -> Path:
    base = os.environ.get("XDG_CONFIG_HOME")
    root = Path(base) if base else (Path.home() / ".config")
    return root / app_name / "settings.json"


def resume_key_for_path(path: str) -> str | None:
    if not path:
        return None
    abs_path = os.path.abspath(path)
    try:
        size = os.path.getsize(abs_path)
    except OSError:
        return None
    return f"{abs_path}|{int(size)}"


def _default_window() -> dict[str, object]:
    return {
        "width": 960,
        "height": 580,
        "x": None,
        "y": None,
        "maximized": False,
    }


def _default_settings() -> dict[str, object]:
    return {
        "volume": 100.0,
        "mute": False,
        "repeat": "off",
        "shuffle": False,
        "window": _default_window(),
        "last_folder": "",
        "include_subfolders": False,
        "sub_auto": "fuzzy",
        "preferred_audio_lang": None,
        "preferred_sub_lang": None,
        "sub_style": None,
        "sub_presets": {},
        "resume": {},
    }


def _clamp_float(value: object, lo: float, hi: float, fallback: float) -> float:
    if isinstance(value, bool):
        return fallback
    try:
        return max(lo, min(hi, float(value)))
    except (TypeError, ValueError):
        return fallback


def _int_or_none(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return None


def _sanitize_window(raw: object) -> dict[str, object]:
    defaults = _default_window()
    if not isinstance(raw, dict):
        return defaults
    w = _int_or_none(raw.get("width"))
    h = _int_or_none(raw.get("height"))
    x = _int_or_none(raw.get("x"))
    y = _int_or_none(raw.get("y"))
    maximized = raw.get("maximized")
    return {
        "width": max(640, min(16384, w)) if w is not None else int(defaults["width"]),
        "height": max(360, min(16384, h)) if h is not None else int(defaults["height"]),
        "x": x,
        "y": y,
        "maximized": maximized if isinstance(maximized, bool) else False,
    }


def _sanitize_resume(raw: object) -> dict[str, dict[str, float]]:
    if not isinstance(raw, dict):
        return {}
    cleaned: dict[str, dict[str, float]] = {}
    for key, val in raw.items():
        if not isinstance(key, str) or "|" not in key or not isinstance(val, dict):
            continue
        pos = _clamp_float(val.get("pos"), 0.0, 1e9, -1.0)
        if pos <= 0.0:
            continue
        ts = _clamp_float(val.get("ts"), 0.0, 1e12, 0.0)
        entry: dict[str, float] = {"pos": round(pos, 2), "ts": ts}
        dur = _clamp_float(val.get("dur"), 0.0, 1e9, 0.0)
        if dur > 0.0:
            entry["dur"] = round(dur, 2)
        cleaned[key] = entry
    return _prune_resume_dict(cleaned)


def _prune_resume_dict(entries: dict[str, dict[str, float]]) -> dict[str, dict[str, float]]:
    if len(entries) <= MAX_RESUME_ENTRIES:
        return entries
    # Keep most recently updated entries so old watched files age out first.
    ordered = sorted(entries.items(), key=lambda kv: float(kv[1].get("ts", 0.0)))
    return dict(ordered[-MAX_RESUME_ENTRIES:])


class SettingsStore:
    def __init__(
        self,
        path: Path | None = None,
        *,
        debounce_seconds: float = 1.0,
    ) -> None:
        self._path = Path(path) if path is not None else settings_config_path()
        self._debounce_seconds = max(0.0, float(debounce_seconds))
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        # Serialize disk writes separately from _lock so callers never block on fsync.
        self._io_lock = threading.Lock()
        self._dirty = False
        self._next_write_at = 0.0
        self._last_write_ts = -1e9
        self._closed = False
        self._stop_writer = False
        self._data: dict[str, object] = _default_settings()
        self._load()
        self._writer_thread = threading.Thread(
            target=self._writer_loop,
            name="settings-writer",
            daemon=True,
        )
        self._writer_thread.start()
        self_ref = weakref.ref(self)
        atexit.register(lambda ref=self_ref: (obj := ref()) is not None and obj.close())

    @property
    def path(self) -> Path:
        return self._path

    def _sanitize_loaded(self, raw: object) -> dict[str, object]:
        data = _default_settings()
        if not isinstance(raw, dict):
            return data

        data["volume"] = round(_clamp_float(raw.get("volume"), 0.0, 100.0, 100.0), 1)
        mute = raw.get("mute")
        data["mute"] = mute if isinstance(mute, bool) else False
        repeat = raw.get("repeat")
        data["repeat"] = repeat if repeat in REPEAT_MODES else "off"
        shuffle = raw.get("shuffle")
        data["shuffle"] = shuffle if isinstance(shuffle, bool) else False
        data["window"] = _sanitize_window(raw.get("window"))
        last_folder = raw.get("last_folder")
        data["last_folder"] = str(last_folder) if isinstance(last_folder, str) else ""
        include_subfolders = raw.get("include_subfolders")
        data["include_subfolders"] = include_subfolders if isinstance(include_subfolders, bool) else False
        sub_auto = raw.get("sub_auto")
        data["sub_auto"] = sub_auto if sub_auto in SUB_AUTO_MODES else "fuzzy"
        pal = raw.get("preferred_audio_lang")
        data["preferred_audio_lang"] = pal.strip() if isinstance(pal, str) and pal.strip() else None
        psl = raw.get("preferred_sub_lang")
        # Preserve "" as explicit "no subtitles"; corrupt non-strings reset to None.
        data["preferred_sub_lang"] = psl.strip() if isinstance(psl, str) else None

        sub_style = raw.get("sub_style")
        data["sub_style"] = dict(sub_style) if isinstance(sub_style, dict) else None
        sub_presets = raw.get("sub_presets")
        if isinstance(sub_presets, dict):
            data["sub_presets"] = {
                str(k): dict(v)
                for k, v in sub_presets.items()
                if isinstance(k, str) and isinstance(v, dict)
            }

        data["resume"] = _sanitize_resume(raw.get("resume"))
        return data

    def _load(self) -> None:
        try:
            text = self._path.read_text(encoding="utf-8")
            parsed = json.loads(text)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
            self._data = _default_settings()
            return
        self._data = self._sanitize_loaded(parsed)

    def migrate_sub_style(self, legacy_path: Path) -> bool:
        with self._io_lock:
            with self._lock:
                if self._closed or self._data.get("sub_style") is not None:
                    return False
                if not legacy_path.is_file():
                    return False
                try:
                    parsed = json.loads(legacy_path.read_text(encoding="utf-8"))
                except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
                    return False
                if not isinstance(parsed, dict):
                    return False

                raw_presets = parsed.get("user_presets")
                style_payload = {k: v for k, v in parsed.items() if k != "user_presets"}
                self._data["sub_style"] = style_payload
                if isinstance(raw_presets, dict):
                    self._data["sub_presets"] = {
                        str(k): dict(v)
                        for k, v in raw_presets.items()
                        if isinstance(k, str) and isinstance(v, dict)
                    }
                payload = json.dumps(self._data, indent=2)
                self._dirty = False

            if self._write_payload_sync(payload):
                with self._lock:
                    self._last_write_ts = time.monotonic()
            # Rename after atomic save so migration runs at most once.
            try:
                migrated_path = legacy_path.with_name(f"{legacy_path.name}.migrated")
                os.replace(legacy_path, migrated_path)
            except OSError:
                pass
            return True

    def _write_payload_sync(self, payload: str) -> bool:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(
                prefix=f".{self._path.name}.",
                suffix=".tmp",
                dir=str(self._path.parent),
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(payload)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp_name, self._path)
            finally:
                if os.path.exists(tmp_name):
                    try:
                        os.unlink(tmp_name)
                    except OSError:
                        pass
            return True
        except OSError:
            return False

    def _writer_loop(self) -> None:
        while True:
            with self._cond:
                while not self._stop_writer:
                    if not self._dirty:
                        self._cond.wait()
                        continue
                    delay = self._next_write_at - time.monotonic()
                    if delay > 0.0:
                        self._cond.wait(timeout=delay)
                        continue
                    break
                if self._stop_writer:
                    return
            with self._io_lock:
                with self._lock:
                    if self._stop_writer or not self._dirty:
                        continue
                    payload = json.dumps(self._data, indent=2)
                    self._dirty = False
                if self._write_payload_sync(payload):
                    with self._lock:
                        self._last_write_ts = time.monotonic()

    def _schedule_save_locked(self) -> None:
        if self._closed:
            return
        now = time.monotonic()
        if not self._dirty:
            self._dirty = True
            if self._debounce_seconds <= 0.0:
                self._next_write_at = now
            else:
                elapsed = now - self._last_write_ts
                if elapsed >= self._debounce_seconds:
                    self._next_write_at = now
                else:
                    self._next_write_at = now + max(0.01, self._debounce_seconds - elapsed)
        self._cond.notify_all()

    def flush(self) -> None:
        with self._io_lock:
            with self._lock:
                if self._closed or not self._dirty:
                    return
                payload = json.dumps(self._data, indent=2)
                self._dirty = False
            if self._write_payload_sync(payload):
                with self._lock:
                    self._last_write_ts = time.monotonic()

    def close(self) -> None:
        with self._cond:
            if self._closed:
                return
            self._closed = True
            self._stop_writer = True
            self._cond.notify_all()
        writer = self._writer_thread
        if writer is not None and writer.is_alive() and threading.current_thread() is not writer:
            writer.join(timeout=5.0)
        with self._io_lock:
            with self._lock:
                if not self._dirty:
                    return
                payload = json.dumps(self._data, indent=2)
                self._dirty = False
            if self._write_payload_sync(payload):
                with self._lock:
                    self._last_write_ts = time.monotonic()

    def get_volume(self) -> float:
        with self._lock:
            return float(self._data["volume"])

    def set_volume(self, value: float) -> None:
        clamped = round(_clamp_float(value, 0.0, 100.0, 100.0), 1)
        with self._lock:
            if self._closed or self._data["volume"] == clamped:
                return
            self._data["volume"] = clamped
            self._schedule_save_locked()

    def get_mute(self) -> bool:
        with self._lock:
            return bool(self._data["mute"])

    def set_mute(self, muted: bool) -> None:
        val = bool(muted)
        with self._lock:
            if self._closed or self._data["mute"] == val:
                return
            self._data["mute"] = val
            self._schedule_save_locked()

    def get_repeat(self) -> str:
        with self._lock:
            return str(self._data["repeat"])

    def set_repeat(self, mode: str) -> None:
        if mode not in REPEAT_MODES:
            return
        with self._lock:
            if self._closed or self._data["repeat"] == mode:
                return
            self._data["repeat"] = mode
            self._schedule_save_locked()

    def get_shuffle(self) -> bool:
        with self._lock:
            return bool(self._data["shuffle"])

    def set_shuffle(self, enabled: bool) -> None:
        val = bool(enabled)
        with self._lock:
            if self._closed or self._data["shuffle"] == val:
                return
            self._data["shuffle"] = val
            self._schedule_save_locked()

    def get_window(self) -> dict[str, object]:
        with self._lock:
            win = self._data["window"]
            return dict(win) if isinstance(win, dict) else _default_window()

    def set_window(
        self,
        width: int,
        height: int,
        x: int | None,
        y: int | None,
        maximized: bool,
    ) -> None:
        cleaned = {
            "width": max(640, int(width)),
            "height": max(360, int(height)),
            "x": int(x) if x is not None else None,
            "y": int(y) if y is not None else None,
            "maximized": bool(maximized),
        }
        with self._lock:
            if self._closed or self._data["window"] == cleaned:
                return
            self._data["window"] = cleaned
            self._schedule_save_locked()

    def get_last_folder(self) -> str:
        with self._lock:
            return str(self._data.get("last_folder", ""))

    def set_last_folder(self, folder: str) -> None:
        cleaned = str(folder) if folder else ""
        with self._lock:
            if self._closed or self._data.get("last_folder") == cleaned:
                return
            self._data["last_folder"] = cleaned
            self._schedule_save_locked()

    def get_include_subfolders(self) -> bool:
        with self._lock:
            return bool(self._data.get("include_subfolders", False))

    def set_include_subfolders(self, enabled: bool) -> None:
        val = bool(enabled)
        with self._lock:
            if self._closed or self._data.get("include_subfolders") == val:
                return
            self._data["include_subfolders"] = val
            self._schedule_save_locked()

    def get_sub_auto(self) -> str:
        with self._lock:
            val = self._data.get("sub_auto")
            return str(val) if val in SUB_AUTO_MODES else "fuzzy"

    def set_sub_auto(self, mode: str) -> None:
        if mode not in SUB_AUTO_MODES:
            return
        with self._lock:
            if self._closed or self._data.get("sub_auto") == mode:
                return
            self._data["sub_auto"] = mode
            self._schedule_save_locked()

    def get_preferred_audio_lang(self) -> str | None:
        with self._lock:
            val = self._data.get("preferred_audio_lang")
            return val if isinstance(val, str) and val else None

    def set_preferred_audio_lang(self, lang: str | None) -> None:
        cleaned = lang.strip() if isinstance(lang, str) and lang.strip() else None
        with self._lock:
            if self._closed or self._data.get("preferred_audio_lang") == cleaned:
                return
            self._data["preferred_audio_lang"] = cleaned
            self._schedule_save_locked()

    def get_preferred_sub_lang(self) -> str | None:
        with self._lock:
            val = self._data.get("preferred_sub_lang")
            return val if isinstance(val, str) else None

    def set_preferred_sub_lang(self, lang: str | None) -> None:
        cleaned = lang.strip() if isinstance(lang, str) else None
        with self._lock:
            if self._closed or self._data.get("preferred_sub_lang") == cleaned:
                return
            self._data["preferred_sub_lang"] = cleaned
            self._schedule_save_locked()

    def get_sub_style(self) -> dict[str, object] | None:
        with self._lock:
            style = self._data.get("sub_style")
            return dict(style) if isinstance(style, dict) else None

    def get_sub_presets(self) -> dict[str, dict[str, object]]:
        with self._lock:
            presets = self._data.get("sub_presets")
            if not isinstance(presets, dict):
                return {}
            return {k: dict(v) for k, v in presets.items() if isinstance(v, dict)}

    def set_sub_style_store(
        self,
        style: dict[str, object],
        user_presets: dict[str, dict[str, object]],
    ) -> None:
        style_copy = dict(style)
        presets_copy = {str(k): dict(v) for k, v in user_presets.items()}
        with self._lock:
            if self._closed:
                return
            self._data["sub_style"] = style_copy
            self._data["sub_presets"] = presets_copy
            self._schedule_save_locked()

    def save_resume(self, path: str, position: float, duration: float) -> bool:
        if duration <= RESUME_MIN_DURATION_S:
            return False
        key = resume_key_for_path(path)
        if key is None:
            return False
        pos = max(0.0, float(position))
        dur = float(duration)
        with self._lock:
            if self._closed:
                return False
            resume = self._data.get("resume")
            if not isinstance(resume, dict):
                resume = {}
                self._data["resume"] = resume
            if pos <= 0.0 or pos >= dur - RESUME_NEAR_END_S:
                if key in resume:
                    del resume[key]
                    self._schedule_save_locked()
                return False
            resume[key] = {
                "pos": round(pos, 2),
                "dur": round(dur, 2),
                "ts": time.time(),
            }
            if len(resume) > MAX_RESUME_ENTRIES:
                self._data["resume"] = _prune_resume_dict(resume)
            self._schedule_save_locked()
            return True

    def delete_resume(self, path: str) -> None:
        key = resume_key_for_path(path)
        if key is None:
            return
        with self._lock:
            if self._closed:
                return
            resume = self._data.get("resume")
            if not isinstance(resume, dict):
                return
            if key in resume:
                del resume[key]
                self._schedule_save_locked()

    def get_resume(self, path: str) -> float | None:
        raw = self.get_resume_raw(path)
        if raw is None or raw <= RESUME_REWIND_S:
            return None
        return round(max(0.0, raw - RESUME_REWIND_S), 2)

    def get_resume_raw(self, path: str) -> float | None:
        key = resume_key_for_path(path)
        if key is None:
            return None
        with self._lock:
            resume = self._data.get("resume")
            if not isinstance(resume, dict):
                return None
            entry = resume.get(key)
            if not isinstance(entry, dict):
                return None
            pos = _clamp_float(entry.get("pos"), 0.0, 1e9, 0.0)
            dur = _clamp_float(entry.get("dur"), 0.0, 1e9, 0.0)
            if pos <= 0.0:
                return None
            if dur > 0.0 and (dur <= RESUME_MIN_DURATION_S or pos >= dur - RESUME_NEAR_END_S):
                if not self._closed:
                    del resume[key]
                    self._schedule_save_locked()
                return None
            return pos
