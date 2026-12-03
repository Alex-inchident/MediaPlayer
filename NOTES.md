# MediaPlayer — Project Notes (Phase 1 Prototype)

Phase 1 desktop media player prototype for Linux built with **PySide6** and **python-mpv** (`libmpv`), designed as a clean reference for a Phase 2 rebuild in **Flutter + `media_kit`**.

---

## 1. File List and Responsibilities

| File | Responsibility |
| --- | --- |
| `src/main.py` | Application entry point. Forces `QT_QPA_PLATFORM=xcb`, configures OpenGL `QSurfaceFormat(3.3 Core, swapInterval=0)`, applies Qt `Fusion` style and a pitch-black `#000000` `QPalette`, instantiates `PlayerWindow`, optionally opens CLI file/folder arguments, and starts the Qt event loop. |
| `src/engine.py` | Framework-agnostic playback core (zero Qt imports). Wraps `libmpv` (`vo="libmpv"`), owns the queue, repeat mode, shuffle play order/history, picture controls, tracks/subtitles/style, auto-load subtitles (`sub-auto`), language preference memory (`alang`/`slang`), frame stepping, PNG screenshots, A-B looping, background tag reading (`tags.py`), and `SettingsStore` integration; protects state with `RLock` and invokes callbacks outside locks. |
| `src/settings.py` | Pure-Python JSON settings store (zero Qt imports) at `~/.config/MediaPlayer/settings.json` (`XDG_CONFIG_HOME` honored). Provides atomic (`tempfile` + `os.replace`) single background writer coalescing + `flush()`/`close()`, corrupt-JSON fallback, one-time `sub_style.json` migration, window/audio/playback/subtitle/language prefs, and size-keyed resume positions (max 200 entries). |
| `src/icons.py` | Procedural Lucide-style SVG icon renderer/cache (`icon`, `pixmap`) using `QSvgRenderer` rendered at widget `devicePixelRatio` with normal/disabled states (including `"keyboard"` for the shortcuts button). Zero external image files. |
| `src/tags.py` | Pure-Python tag & duration reader (`read_tags`) using `mutagen(..., easy=True)` without artwork decoding so background queue metadata scanning stays fast and resilient. |
| `src/artwork.py` | Pure-Python cover art loader using `mutagen` and `pathlib`. Extracts embedded artwork (`pictures`, `APIC`, `covr`, `metadata_block_picture`) and falls back to local folder images (`cover`, `folder`, `front`, `album` in `.jpg`/`.jpeg`/`.png`). |
| `src/video_widget.py` | `VideoWidget(QOpenGLWidget)` OpenGL surface that owns `MpvRenderContext` lifecycle, marshals mpv `update_cb` to Qt via `QueuedConnection`, draws video frames via `engine.render(...)` (clearing idle black on size/DPR changes), and tracks `paintGL` timing for the `MP_PERF`/`F3` overlay. |
| `src/ui.py` | Complete PySide6 UI: `PlayerWindow`, `AudioView`, `QueuePanel`, `TracksPanel`, `PicturePanel`, `StylePanel`, `ShortcutsPanel`, `SHORTCUT_GROUPS`, `_FadeProxy`, `_AbsoluteSliderStyle`, `_SeekSlider` (with cached A-B loop range markers), `_PictureSlider`, `_EngineSignals`, QSS pitch-black theme (`#000000` / `#8a8a8a` / `#151515`), frameless move/resize/fullscreen handling, animations, auto-hide, settings restore, resume prompts, shortcuts, and drag-and-drop. |

---

## 2. Engine API Spec (`PlayerEngine` in `src/engine.py`)

Module constants:
- `REPEAT_MODES = ("off", "all", "one")`
- `SUB_AUTO_MODES = ("no", "exact", "fuzzy", "all")` (imported from `settings.py`; UI offers Off / Exact / Similar names)
- `PICTURE_PROPS = ("brightness", "contrast", "saturation", "gamma")`, clamped `[PICTURE_MIN, PICTURE_MAX]` (`-100..100`)
- `SUB_SIZE_MIN = 16`, `SUB_SIZE_MAX = 120`
- `DEFAULT_SUB_STYLE` & `SUB_STYLE_PRESETS` (`Clean`, `Cinema`, `Bold`, `Boxed`, `Yellow`)

### Callbacks (Set by UI; emitted from engine/mpv threads outside locks)

- `on_position: Callable[[float], None] | None` — Emits playback position in seconds when `time-pos` changes (throttled ~4/sec; immediate on `file-loaded` resume).
- `on_duration: Callable[[float], None] | None` — Emits track duration in seconds.
- `on_playing: Callable[[bool], None] | None` — Emits `True` when loaded and unpaused, or `False` when paused, stopped, or ended.
- `on_title: Callable[[str], None] | None` — Emits `media-title` (or `""` on idle).
- `on_volume: Callable[[float], None] | None` — Emits volume (`0.0`–`100.0`).
- `on_mute: Callable[[bool], None] | None` — Emits mute boolean.
- `on_media_kind: Callable[[str], None] | None` — Emits `"video"` or `"audio"` once non-albumart tracks are detected.
- `on_metadata: Callable[[dict[str, str]], None] | None` — Emits normalized `{"title", "artist", "album"}`.
- `on_tracks_changed: Callable[[dict[str, list[dict]]], None] | None` — Emits `{"audio": [...], "sub": [...]}` track descriptors.
- `on_sub_delay: Callable[[float], None] | None` — Emits subtitle delay in seconds.
- `on_sub_auto: Callable[[str], None] | None` — Emits `sub-auto` mode (`"no"`, `"exact"`, `"fuzzy"`, `"all"`) whenever changed via `set_sub_auto()`.
- `on_sub_style: Callable[[dict[str, object]], None] | None` — Emits a copy of the full subtitle style dict on every style change.
- `on_sub_presets_changed: Callable[[list[dict[str, object]]], None] | None` — Emits built-in + user subtitle presets whenever user presets change.
- `on_picture: Callable[[dict[str, int]], None] | None` — Emits `{"brightness", "contrast", "saturation", "gamma"}` on every picture change (outside lock).
- `on_shuffle: Callable[[bool], None] | None` — Emits shuffle state when toggled via `set_shuffle()` (outside lock).
- `on_speed: Callable[[float], None] | None` — Emits playback speed multiplier.
- `on_ended: Callable[[str], None] | None` — Emits `"eof"`, `"error"`, or `"stop"` when playback stops without advancing.
- `on_track_skipped: Callable[[str], None] | None` — Emits path when a queue entry fails in the middle of a queue and advances automatically.
- `on_queue_changed: Callable[[list[str]], None] | None` — Emits a copy of the visible ordered queue list.
- `on_queue_meta: Callable[[str, dict[str, object]], None] | None` — Emits `(path, meta)` as background `tags.py` or live mpv metadata populates.
- `on_index_changed: Callable[[int, str], None] | None` — Emits `(index, path)` (or `(-1, "")` when idle) whenever the active queue index changes.
- `on_screenshot: Callable[[str], None] | None` — Emits saved PNG file path when `screenshot()` succeeds.
- `on_screenshot_failed: Callable[[], None] | None` — Emits when `screenshot()` fails during video playback.
- `on_ab_loop: Callable[[float | None, float | None], None] | None` — Emits `(a, b)` whenever A-B loop state is set, updated, or cleared (including on new file load or stop).
- `resume_provider: Callable[[str], float | None] | None` — Optional hook queried once outside `self._lock` before loading a track when no explicit `start_position` was passed.

### Public Methods

- **Lifecycle & Render Context:** `__init__(settings=None, screenshot_dir=None)`, `create_render_context(get_proc_address, on_update)`, `update_render_frame()`, `render(fbo, width, height)`, `report_swap()`, `free_render_context()`, `shutdown()` (flushes settings, frees GL ctx, stops mpv, clears all callbacks).
- **Queue, Navigation & Shuffle:**
  - `set_queue(paths, start_index=0, start_position=None)`, `enqueue(paths)`, `play_index(i, start_position=None)`, `load(path, start_position=None)`
  - `next()`, `previous()` (restarts at `0.0` if `> 3.0s`; when shuffled, pops `_play_history`), `remove_at(i)`, `move(from_i, to_i)`, `clear_queue()`
  - `get_queue()`, `get_index()`, `get_meta(path)`, `set_repeat(mode)`, `get_repeat()`
  - `set_shuffle(enabled)`, `get_shuffle()` — maintains hidden shuffled `_play_order` + `_play_history` without altering visible `_queue`; splices newly `enqueue`d items into remaining shuffled slots; remaps indices on `remove_at`/`move`; avoids repeating the last finished track on `repeat="all"` reshuffle when `len(queue) > 1`.
  - `can_next()`, `can_previous()` — exact availability checks respecting repeat and shuffle play position.
- **Playback, Seek, Frame Step, Loop & Screenshots:**
  - `toggle_pause()`, `seek_to(seconds)` (clamps `[0, dur - 0.5]`), `seek_by(delta)` (clamps at `dur - 0.5`), `get_position()`, `get_path()`, `set_volume(value)`, `get_volume()`, `set_mute(muted)`, `get_mute()`, `set_speed(speed)`, `get_speed()`
  - `frame_step()`, `frame_back_step()` — video-only; executes mpv `frame-step` / `frame-back-step` (which pauses playback) and refreshes `on_position`. No-op in idle or audio mode.
  - `screenshot() -> str | None` — video-only; saves PNG with subtitles included via `screenshot-to-file` into `$XDG_PICTURES_DIR/MediaPlayer` (falling back to `~/.config/user-dirs.dirs` then `~/Pictures/MediaPlayer`), named `<media name>_<hh-mm-ss>_<counter>.png`. Fires `on_screenshot(path)` or `on_screenshot_failed()`.
  - `cycle_ab_loop() -> tuple[float | None, float | None] | None`, `get_ab_loop()`, `clear_ab_loop()` — cycles `None` -> `(A, None)` -> `(A, B)` -> `(None, None)`, applying `ab-loop-a` / `ab-loop-b` on mpv. Swaps or enforces minimum span if B <= A; clears automatically on new file load or stop without altering seek clamps or EOF rules.
- **Tracks, Subtitles & Language Memory:**
  - `get_tracks()`, `set_audio_track(track_id)`, `set_sub_track(track_id)`, `add_subtitle(path)`, `cycle_audio()`, `cycle_sub()`, `set_sub_delay(seconds)`, `get_sub_delay()`
  - `set_sub_auto(mode)`, `get_sub_auto()` — applies mpv `sub-auto` (`"no"|"exact"|"fuzzy"|"all"`; default `"fuzzy"`) and persists in `settings.json`.
  - `get_preferred_languages()`, `forget_language_choices()` — picking an audio/subtitle track with a known language code persists `preferred_audio_lang`/`preferred_sub_lang` and updates mpv `alang`/`slang` live; turning subtitles Off stores `""` and sets `sid="no"` on subsequent files. Missing languages fall back to mpv defaults cleanly.
- **Subtitle Style & Presets:** `get_sub_style_support()`, `get_mpv_version()`, `apply_sub_style(style)`, `get_sub_style()`, `set_sub_style_value(key, value)`, `reset_sub_style()`, `set_sub_style_enabled(enabled)`, `get_sub_presets()`, `save_sub_preset(name)`, `delete_sub_preset(name)`, plus field accessors `set_sub_font`/`size`/`color`/`outline_color`/`outline_size`/`shadow`/`background`/`bold`/`position`/`force_style` and getters.
- **Picture Controls (session-only, never persisted):** `set_brightness(v)`, `get_brightness()`, `set_contrast(v)`, `get_contrast()`, `set_saturation(v)`, `get_saturation()`, `set_gamma(v)`, `get_gamma()`, `get_picture()`, `reset_picture()`.
- **Diagnostics:** `set_hwdec(mode)`, `get_hwdec()`, `get_perf_stats()`.

---

## 3. Settings Persistence (`src/settings.py`)

Stored atomically at `~/.config/MediaPlayer/settings.json` (`$XDG_CONFIG_HOME/MediaPlayer/settings.json` when set) via a single coalescing background writer thread with explicit `flush()` / `close()` on exit:

| Key | Type & Default | Notes |
| --- | --- | --- |
| `volume` | `float` (`100.0`) | Clamped `0.0..100.0`, restored at startup. |
| `mute` | `bool` (`false`) | Restored at startup. |
| `repeat` | `str` (`"off"`) | One of `"off"`, `"all"`, `"one"`. Restored at startup. |
| `shuffle` | `bool` (`false`) | Restored at startup. |
| `window` | `dict` (`960x580`, `x: null`, `y: null`, `maximized: false`) | Position/size saved with 500ms trailing debounce; restored if the top 32px title bar lies inside an available screen, else centered on primary screen. |
| `last_folder` | `str` (`""`) | Updated whenever a file/folder/subtitle dialog is accepted; used as starting dir if valid on disk. |
| `sub_auto` | `str` (`"fuzzy"`) | One of `"no"`, `"exact"`, `"fuzzy"`, `"all"`. Applied to mpv `sub-auto` at startup and persisted on change. |
| `preferred_audio_lang` | `str \| null` (`null`) | Remembered ISO/known audio language code for `alang`; `null` clears preference (mpv default). |
| `preferred_sub_lang` | `str \| null` (`null`) | Remembered subtitle language code for `slang`, `""` if user turned subtitles Off (`sid="no"` on subsequent files), or `null` for mpv default. |
| `sub_style` | `dict \| null` | Active subtitle style; one-time migrated from legacy `sub_style.json` -> `sub_style.json.migrated`. |
| `sub_presets` | `dict` (`{}`) | User-saved subtitle presets; migrated alongside `sub_style`. |
| `resume` | `dict[str, dict]` (`{}`) | Keyed by `f"{abspath(path)}\|{getsize(path)}"`, storing `{"pos", "dur", "ts"}` for files with `duration > 300s`. Max `200` entries (oldest `ts` pruned). Saved every 5s while playing, on pause, track change, and quit; reopened files start at `max(0, saved - 2)` via `resume_provider` + `"Resumed at MM:SS"` toast; deleted if within last `30s` or on `eof`. |

Queue items and autoplay are intentionally **not** saved or restored at startup. Picture controls (`brightness`, `contrast`, `saturation`, `gamma`) are session-only and always start at `0`.

---

## 4. UI Structure, Panels, and Shortcuts (`src/ui.py`)

### Visual Hierarchy

```text
PlayerWindow (QMainWindow, frameless, min 640x360, #000000)
└── centralWidget (QVBoxLayout, 6px resize margin when windowed; 0px when maximized/fullscreen)
    └── _stage (QWidget)
        ├── _stack (QStackedLayout)
        │   ├── VideoWidget (_video_frame, QOpenGLWidget)   [shown for video or idle]
        │   └── AudioView (_audio_view)                     [shown for audio: art / music-note SVG + tags]
        ├── _queue_panel (QueuePanel, 320px right drawer)   [visible queue order, drag reorder, Clear]
        ├── _tracks_panel (TracksPanel, 320px right popup)  [Audio, Subtitles, Delay, Speed]
        ├── _picture_panel (PicturePanel, 320px right popup)[Brightness, Contrast, Saturation, Gamma + Reset]
        ├── _style_panel (StylePanel, 340px right popup)    [Master toggle, presets, font/color/layout, Advanced: Force + Auto-load subs + Forget language choices]
        ├── _shortcuts_panel (ShortcutsPanel, 340px right popup) [Grouped shortcut cheat sheet built from SHORTCUT_GROUPS]
        ├── _title_bar (32px top gradient overlay)          [title + Open, Tracks, Picture*, Queue, Shortcuts, FS | - / max / x]
        ├── _controls_bar (bottom gradient overlay)
        │   ├── Seek row: current time, _SeekSlider (with A-B loop range & marks), total time
        │   └── Button row: Prev, Play/Pause, Next, Repeat, Shuffle, Vol + QSlider
        ├── _toast_label / _toast_proxy                     [centered feedback pill]
        └── _perf_label                                     [F3 / MP_PERF=1 overlay]
```
\* `_picture_btn` is shown only while video media is active (hidden in idle and audio modes). Only one right-side panel (`Queue`, `Tracks`, `Picture`, `Style`, `Shortcuts`) can be open at a time. The top-bar keyboard icon button has tooltip `"Shortcuts (F1)"`.

### Keyboard Shortcuts (Single Source of Truth: `SHORTCUT_GROUPS`)

All shortcuts are defined once in `SHORTCUT_GROUPS` in `src/ui.py`; both `ShortcutsPanel` rendering and `_bind_shortcuts()` registration read from that single structure so the cheat sheet cannot drift from active `QShortcut` bindings.

| Group | Key | Action |
| --- | --- | --- |
| Playback | `Space` | Play / Pause |
| Playback | `Left` / `Right` | Seek -5s / +5s |
| Playback | `Up` / `Down` | Volume +5% / -5% |
| Playback | `M` | Toggle Mute |
| Playback | `.` / `,` | Frame step forward / Frame step back (video only, pauses playback) |
| Playback | `L` | Cycle A-B loop (`Loop A set` / `Loop A-B on` / `Loop off`) |
| Playback | `[` / `]` / `Backspace` | Speed -0.25x / +0.25x / Reset 1x |
| Queue | `O` / `Shift+O` | Open file(s) / Open folder (`Shift` in folder dialog adds to queue) |
| Queue | `N` / `P` | Next / Previous track |
| Queue | `R` | Cycle Repeat (`off` -> `all` -> `one`) |
| Queue | `H` | Toggle Shuffle (`Shuffle on` / `Shuffle off` toast) |
| Queue | `Q` | Toggle Queue drawer |
| Audio and subtitles | `T` / `Shift+T` | Toggle Tracks popup / Toggle custom subtitle style |
| Audio and subtitles | `A` / `S` | Cycle Audio track / Cycle Subtitle track |
| Audio and subtitles | `Shift+S` | Toggle Subtitle Style popup |
| Audio and subtitles | `Z` / `X` | Subtitle delay -0.1s / +0.1s (video only) |
| Audio and subtitles | `Shift+Z` / `Shift+X` | Subtitle size -2 / +2 (video only; clamped to `SUB_SIZE_MIN..SUB_SIZE_MAX`) |
| Picture | `E` | Toggle Picture popup (video only) |
| Picture | `1` / `2` | Contrast -2 / +2 (video only, with toast) |
| Picture | `3` / `4` | Brightness -2 / +2 (video only, with toast) |
| Picture | `5` / `6` | Gamma -2 / +2 (video only, with toast) |
| Picture | `7` / `8` | Saturation -2 / +2 (video only, with toast) |
| Window | `F11` | Toggle Fullscreen |
| Window | `Esc` | Close active side panel (`Style` -> `Tracks` -> `Picture` -> `Shortcuts` -> `Queue`), else exit fullscreen (focused `QLineEdit` consumes `Esc` first via `clearFocus()`) |
| Other | `Ctrl+S` | Save screenshot PNG with subtitles (video only, `Saved screenshot` / `Screenshot failed` toast) |
| Other | `F1` / `?` | Toggle Shortcuts cheat sheet panel (`?` binds both `?` and `Shift+?` on one `QShortcut`) |
| Other | `F3` | Toggle Performance overlay |

---

## 5. Known Quirks and Decisions

- **X11 / `xcb` & `libmpv` render API (`src/main.py`, `src/video_widget.py`):** Renders via `MpvRenderContext` into `VideoWidget(QOpenGLWidget)` with `advanced_control=True` and `swapInterval(0)` so compositor vsync does not stall Qt's UI thread while floating translucent Qt bars/panels composite cleanly over video. Because `vo="libmpv"` requires an initialized `MpvRenderContext`, video playback tests run with a real `VideoWidget` / `PlayerWindow` GL surface rather than a headless engine without GL.
- **Snapshot proxy animations (`_FadeProxy`):** Overlays animate captured pixmaps via `_FadeProxy` + `QPainter.setOpacity` (no `QGraphicsEffect`) and resize/re-raise cleanly; toggling fullscreen closes all panels immediately via `_hide_*_instantly()`.
- **Real `QFileDialog` (`DontUseNativeDialog`):** Avoids GTK3/portal modal stalls on X11 while playback runs, sets `set_redraw_paused(True)` while open, and remembers `last_folder`.
- **Single-source-of-truth Engine <-> UI boundary:** Engine callbacks fire outside `engine._lock`, marshaled to Qt's main thread via `_EngineSignals`. Sliders/buttons use `Qt.NoFocus` so arrow keys always drive seek/volume rather than widget focus. `_SeekSlider` repaints its A-B loop overlay only when loop fractions or slider width change.

---

## 6. Features: Existing vs. Implemented

- Video & audio playback via `libmpv` OpenGL render API with frameless pitch-black (`#000000`) theme and Lucide SVG icon set (`icons.py`)
- Cover artwork extraction (`artwork.py`) and fast non-blocking background queue tag loading (`tags.py`)
- Floating auto-hiding overlays, centered toast notifications, and `F3`/`MP_PERF=1` performance overlay
- Slide-out Queue drawer (`QueuePanel`) with drag reordering, scroll preservation, click-to-play, hover delete, and `Clear`
- Tracks & Speed popup (`TracksPanel`) with `.srt`/`.ass`/`.ssa`/`.vtt` external subtitle loading, delay controls, and speed presets
- Auto-loading sidecar subtitles (`sub-auto`, default `"fuzzy"`, Advanced UI selector `Off` / `Exact` / `Similar names`)
- Audio/subtitle language memory (`alang` / `slang` / `"Off"` remembrance + `"Forget language choices"` button)
- Subtitle styling panel (`StylePanel`) with mpv capability probing, lazy font loading, hex/color pickers, presets, and master toggle
- Video Picture popup (`PicturePanel`) with live Brightness/Contrast/Saturation/Gamma sliders, double-click per-slider reset, `Reset` all, and `1`–`8`/`E` shortcuts (session-only)
- Frame-by-frame stepping (`.` / `,`), subtitled PNG screenshots (`Ctrl+S`), and A-B loop (`L`) with seek bar markers and highlight band
- Grouped shortcuts cheat sheet (`ShortcutsPanel`, `F1` / `?` / top-bar button) built from single-source `SHORTCUT_GROUPS`
- Engine-owned Shuffle mode (`H` / shuffle button) preserving visible queue order with play history and clean `repeat="all"` reshuffling
- Coalesced background `SettingsStore` (`settings.py`) for volume, mute, repeat, shuffle, `sub_auto`, preferred languages, screen-validated window geometry, `last_folder`, subtitle style/presets (`sub_style.json` migration), and size-keyed resume playback for media > 5 min (`-2s` rewind + toast)
- CLI file/folder arguments (`sys.argv`) and drag-and-drop (`Shift` to enqueue)
