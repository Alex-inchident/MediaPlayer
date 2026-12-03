import ast
import json
import re
import threading
import time
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtTest import QTest

from conftest import SRC_DIR, make_test_audio, make_test_video
from engine import PlayerEngine
from settings import SettingsStore
from ui import SHORTCUT_GROUPS, PlayerWindow


def _wait_until(predicate, *, timeout: float = 8.0, qapp=None) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if qapp is not None:
            qapp.processEvents()
        if predicate():
            return True
        time.sleep(0.025)
    if qapp is not None:
        qapp.processEvents()
    return bool(predicate())


def _wait_loaded(
    engine: PlayerEngine,
    expected_path: Path | None = None,
    *,
    timeout: float = 8.0,
    qapp=None,
) -> None:
    def check() -> bool:
        with engine._lock:
            ok = (not engine._loading) and engine._has_loaded
            path_ok = expected_path is None or engine._last_path == str(expected_path)
            return ok and path_ok

    if not check():
        assert _wait_until(check, timeout=timeout, qapp=qapp), "Timed out waiting for mpv file load"


# ---------------------------------------------------------------------------
# Architecture & Settings Resilience
# ---------------------------------------------------------------------------

def test_core_modules_have_no_qt_imports():
    for module_name in ("engine.py", "settings.py", "tags.py", "artwork.py"):
        tree = ast.parse((SRC_DIR / module_name).read_text(encoding="utf-8"))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        assert not (imported & {"PySide6", "PyQt5", "PyQt6"}), (
            f"{module_name} must not import Qt bindings, found: {imported}"
        )


def test_corrupt_and_missing_settings_keys_sanitize_cleanly(tmp_path):
    cfg = tmp_path / "settings.json"
    cfg.write_text(
        json.dumps({
            "sub_auto": "invalid-mode",
            "preferred_audio_lang": 12345,
            "preferred_sub_lang": ["eng"],
        }),
        encoding="utf-8",
    )
    store = SettingsStore(path=cfg)
    try:
        assert store.get_sub_auto() == "fuzzy"
        assert store.get_preferred_audio_lang() is None
        assert store.get_preferred_sub_lang() is None

        # Explicit "" for preferred_sub_lang means "user turned subtitles Off".
        store.set_preferred_sub_lang("")
        store.set_preferred_audio_lang("jpn")
        store.set_sub_auto("exact")
        store.close()

        reloaded = SettingsStore(path=cfg)
        try:
            assert reloaded.get_sub_auto() == "exact"
            assert reloaded.get_preferred_audio_lang() == "jpn"
            assert reloaded.get_preferred_sub_lang() == ""
        finally:
            reloaded.close()
    finally:
        store.close()

    # Completely missing keys on an empty JSON file fall back to defaults cleanly.
    cfg_missing = tmp_path / "missing_keys.json"
    cfg_missing.write_text("{}", encoding="utf-8")
    store_missing = SettingsStore(path=cfg_missing)
    try:
        assert store_missing.get_sub_auto() == "fuzzy"
        assert store_missing.get_preferred_audio_lang() is None
        assert store_missing.get_preferred_sub_lang() is None
    finally:
        store_missing.close()


# ---------------------------------------------------------------------------
# TASK 1: Auto-load subtitles
# ---------------------------------------------------------------------------

def test_sub_auto_loads_sidecar_and_respects_mode(tmp_path, qapp):
    movie = make_test_video(tmp_path / "movie.mkv", duration=2.0)
    (tmp_path / "movie.srt").write_text(
        "1\n00:00:00,000 --> 00:00:02,000\nExact Sidecar\n",
        encoding="utf-8",
    )
    (tmp_path / "movie.en.srt").write_text(
        "1\n00:00:00,000 --> 00:00:02,000\nFuzzy Sidecar\n",
        encoding="utf-8",
    )

    cfg = tmp_path / "settings.json"
    store = SettingsStore(path=cfg)
    win = PlayerWindow(settings=store)
    try:
        win.show()
        QTest.qWaitForWindowActive(win, 2000)
        assert win._engine.get_sub_auto() == "fuzzy"

        win._engine.load(str(movie))
        _wait_loaded(win._engine, movie, qapp=qapp)
        assert _wait_until(lambda: len(win._engine.get_tracks()["sub"]) >= 2, timeout=5.0, qapp=qapp)
        subs = win._engine.get_tracks()["sub"]
        assert all(tr["external"] for tr in subs)

        # Turn auto-load off via UI radio button, reload, and verify sidecars do not auto-load.
        win._style_panel._sub_auto_buttons["no"].click()
        assert _wait_until(lambda: win._engine.get_sub_auto() == "no", timeout=2.0, qapp=qapp)
        win._engine.load(str(movie))
        _wait_loaded(win._engine, movie, qapp=qapp)
        assert _wait_until(lambda: win._has_media, timeout=3.0, qapp=qapp)
        assert win._engine.get_tracks()["sub"] == []
    finally:
        win.close()
        win._engine.shutdown()

    reloaded = SettingsStore(path=cfg)
    try:
        assert reloaded.get_sub_auto() == "no"
    finally:
        reloaded.close()


# ---------------------------------------------------------------------------
# TASK 2: Language memory
# ---------------------------------------------------------------------------

def test_language_memory_across_files_and_off_and_forget(tmp_path, qapp):
    file1 = make_test_video(
        tmp_path / "ep1.mkv",
        duration=2.5,
        audio_langs=("eng", "jpn"),
        sub_tracks=(("eng", "EN sub 1"), ("spa", "ES sub 1")),
        default_sub_index=0,
    )
    file2 = make_test_video(
        tmp_path / "ep2.mkv",
        duration=2.5,
        audio_langs=("jpn", "eng"),
        sub_tracks=(("spa", "ES sub 2"), ("eng", "EN sub 2")),
        default_sub_index=1,
    )
    file_no_match = make_test_video(
        tmp_path / "ep3.mkv",
        duration=2.0,
        audio_langs=("fra", "deu"),
        sub_tracks=(("fra", "FR sub 3"),),
    )

    cfg = tmp_path / "settings.json"
    store = SettingsStore(path=cfg)
    win = PlayerWindow(settings=store)
    try:
        win.show()
        QTest.qWaitForWindowActive(win, 2000)

        win._engine.load(str(file1))
        _wait_loaded(win._engine, file1, qapp=qapp)
        assert _wait_until(
            lambda: len(win._engine.get_tracks()["audio"]) >= 2 and len(win._engine.get_tracks()["sub"]) >= 2,
            timeout=5.0,
            qapp=qapp,
        )
        tracks1 = win._engine.get_tracks()
        jpn_audio_1 = next(t for t in tracks1["audio"] if t["lang"] == "jpn")
        spa_sub_1 = next(t for t in tracks1["sub"] if t["lang"] == "spa")

        win._engine.set_audio_track(jpn_audio_1["id"])
        win._engine.set_sub_track(spa_sub_1["id"])
        assert win._engine.get_preferred_languages() == ("jpn", "spa")

        # File 2 has reversed track order; language memory should pick jpn audio & spa sub.
        win._engine.load(str(file2))
        _wait_loaded(win._engine, file2, qapp=qapp)
        assert _wait_until(
            lambda: any(t["selected"] and t["lang"] == "jpn" for t in win._engine.get_tracks()["audio"])
            and any(t["selected"] and t["lang"] == "spa" for t in win._engine.get_tracks()["sub"]),
            timeout=5.0,
            qapp=qapp,
        )

        # Turning subtitles Off stores "" and keeps subtitles disabled on file 1 (even though s:0 is default).
        win._engine.set_sub_track(None)
        assert win._engine.get_preferred_languages() == ("jpn", "")
        win._engine.load(str(file1))
        _wait_loaded(win._engine, file1, qapp=qapp)
        assert _wait_until(
            lambda: any(t["selected"] and t["lang"] == "jpn" for t in win._engine.get_tracks()["audio"]),
            timeout=5.0,
            qapp=qapp,
        )
        assert not any(t["selected"] for t in win._engine.get_tracks()["sub"])

        # A file without the remembered audio language falls back cleanly to mpv's default.
        win._engine.load(str(file_no_match))
        _wait_loaded(win._engine, file_no_match, qapp=qapp)
        assert _wait_until(
            lambda: any(t["selected"] for t in win._engine.get_tracks()["audio"]),
            timeout=5.0,
            qapp=qapp,
        )

        # Forget language choices button clears memory and settings.json keys.
        win._style_panel._forget_lang_btn.click()
        qapp.processEvents()
        assert win._engine.get_preferred_languages() == (None, None)
    finally:
        win.close()
        win._engine.shutdown()

    reloaded = SettingsStore(path=cfg)
    try:
        assert reloaded.get_preferred_audio_lang() is None
        assert reloaded.get_preferred_sub_lang() is None
    finally:
        reloaded.close()


# ---------------------------------------------------------------------------
# TASK 3: Frame stepping and screenshots (with real PlayerWindow + GL + mpv)
# ---------------------------------------------------------------------------

def test_frame_step_and_screenshot_real_mpv(tmp_path, qapp, monkeypatch):
    pics_root = tmp_path / "Pictures"
    monkeypatch.setenv("XDG_PICTURES_DIR", str(pics_root))

    video = make_test_video(
        tmp_path / "sample clip.mkv",
        duration=4.0,
        fps=24,
        audio_langs=("eng",),
        sub_tracks=(("eng", "Visible subtitle"),),
        default_sub_index=0,
    )
    audio = make_test_audio(tmp_path / "song.mp3", duration=2.0)

    cfg = tmp_path / "settings.json"
    store = SettingsStore(path=cfg)
    win = PlayerWindow(settings=store)
    screenshots_emitted: list[str] = []
    screenshot_failures = [0]
    win._engine.on_screenshot = lambda p: (
        screenshots_emitted.append(p),
        win._signals.screenshot_saved.emit(p),
    )
    win._engine.on_screenshot_failed = lambda: (
        screenshot_failures.__setitem__(0, screenshot_failures[0] + 1),
        win._signals.screenshot_failed.emit(),
    )

    try:
        win.show()
        QTest.qWaitForWindowActive(win, 2000)

        # Idle no-ops
        win._engine.frame_step()
        win._engine.frame_back_step()
        assert win._engine.screenshot() is None

        # Load real video into real OpenGL render context
        win._engine.load(str(video))
        _wait_loaded(win._engine, video, qapp=qapp)
        assert _wait_until(lambda: win._duration > 1.0 and win._is_playing, timeout=8.0, qapp=qapp)

        # Seek near middle and verify frame_step pauses playback and moves forward/back
        win._engine.seek_to(1.2)
        assert _wait_until(lambda: win._engine.get_position() >= 1.0, timeout=5.0, qapp=qapp)

        QTest.keyClick(win, Qt.Key.Key_Period)
        assert _wait_until(lambda: not win._is_playing, timeout=5.0, qapp=qapp)
        pos_after_first_step = win._engine.get_position()

        win._engine.frame_step()
        assert _wait_until(lambda: win._engine.get_position() > pos_after_first_step, timeout=4.0, qapp=qapp)
        pos_after_second_step = win._engine.get_position()

        QTest.keyClick(win, Qt.Key.Key_Comma)
        assert _wait_until(lambda: win._engine.get_position() < pos_after_second_step, timeout=4.0, qapp=qapp)

        # Take screenshot via Ctrl+S and verify valid PNG file + naming convention + counter increment
        QTest.keyClick(win, Qt.Key.Key_S, Qt.KeyboardModifier.ControlModifier)
        assert _wait_until(lambda: len(screenshots_emitted) == 1, timeout=6.0, qapp=qapp)

        first_png = Path(screenshots_emitted[0])
        assert first_png.parent == pics_root / "MediaPlayer"
        assert re.fullmatch(r"sample clip_\d{2}-\d{2}-\d{2}_1\.png", first_png.name)
        assert first_png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
        assert _wait_until(lambda: win._toast_label.text() == "Saved screenshot", timeout=3.0, qapp=qapp)

        # Second screenshot at same timestamp gets _2.png
        second_path = win._engine.screenshot()
        assert second_path is not None
        assert _wait_until(lambda: len(screenshots_emitted) == 2, timeout=6.0, qapp=qapp)
        assert Path(second_path).name == first_png.name.replace("_1.png", "_2.png")
        assert Path(second_path).read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"

        # Unwritable target fires on_screenshot_failed + toast
        blocking_file = tmp_path / "not_a_dir"
        blocking_file.write_text("x", encoding="utf-8")
        win._engine._screenshot_dir = blocking_file
        assert win._engine.screenshot() is None
        assert screenshot_failures[0] == 1
        assert _wait_until(lambda: win._toast_label.text() == "Screenshot failed", timeout=3.0, qapp=qapp)

        # Frame step and screenshot are no-ops on audio
        win._engine.load(str(audio))
        _wait_loaded(win._engine, audio, qapp=qapp)
        assert _wait_until(lambda: win._media_kind == "audio", timeout=5.0, qapp=qapp)
        assert win._engine.screenshot() is None
        win._engine.frame_step()
        assert win._is_playing
    finally:
        win.close()
        win._engine.shutdown()


# ---------------------------------------------------------------------------
# TASK 4: A-B loop
# ---------------------------------------------------------------------------

def test_ab_loop_cycles_wraps_clears_and_respects_seek_clamp(tmp_path, qapp):
    vid1 = make_test_video(tmp_path / "loop1.mkv", duration=4.0)
    vid2 = make_test_video(tmp_path / "loop2.mkv", duration=3.0)

    cfg = tmp_path / "settings.json"
    store = SettingsStore(path=cfg)
    win = PlayerWindow(settings=store)

    try:
        win.show()
        QTest.qWaitForWindowActive(win, 2000)

        # Idle A-B cycle is a no-op
        assert win._engine.cycle_ab_loop() is None

        win._engine.load(str(vid1))
        _wait_loaded(win._engine, vid1, qapp=qapp)
        assert _wait_until(lambda: win._duration >= 3.5 and win._is_playing, timeout=8.0, qapp=qapp)

        win._engine.seek_to(0.4)
        assert _wait_until(lambda: win._engine.get_position() >= 0.35, timeout=5.0, qapp=qapp)
        QTest.keyClick(win, Qt.Key.Key_L)
        assert _wait_until(lambda: win._ab_loop[0] is not None and win._ab_loop[1] is None, timeout=3.0, qapp=qapp)
        assert win._toast_label.text() == "Loop A set"
        a_val = win._ab_loop[0]

        win._engine.seek_to(0.95)
        assert _wait_until(lambda: win._engine.get_position() >= 0.9, timeout=5.0, qapp=qapp)
        QTest.keyClick(win, Qt.Key.Key_L)
        assert _wait_until(lambda: win._ab_loop[1] is not None, timeout=3.0, qapp=qapp)
        assert win._toast_label.text() == "Loop A-B on"
        b_val = win._ab_loop[1]
        assert b_val > a_val

        # SeekSlider displays A-B marks matching the loop fractions.
        assert win._seek_slider._loop_fracs is not None
        assert win._seek_slider._loop_fracs[0] == pytest.approx(a_val / win._duration, abs=0.02)
        assert win._seek_slider._loop_fracs[1] == pytest.approx(b_val / win._duration, abs=0.02)

        # Position actually wraps back near A while playing past B.
        wrapped_to_a = _wait_until(
            lambda: a_val - 0.15 <= win._engine.get_position() <= a_val + 0.35,
            timeout=5.0,
            qapp=qapp,
        )
        assert wrapped_to_a

        # Seeking clamp remains dur - 0.5 while A-B loop is set.
        win._engine.seek_to(10.0)
        dur = float(win._engine._mpv.duration or 4.0)
        assert win._engine.get_position() <= dur - 0.2

        # Third L clears the loop.
        QTest.keyClick(win, Qt.Key.Key_L)
        assert _wait_until(lambda: win._ab_loop == (None, None), timeout=3.0, qapp=qapp)
        assert win._toast_label.text() == "Loop off"
        assert win._seek_slider._loop_fracs == (None, None)

        # Loading a new file clears an active A-B loop and seek slider range.
        win._engine.seek_to(0.5)
        assert _wait_until(lambda: win._engine.get_position() >= 0.4, timeout=3.0, qapp=qapp)
        win._engine.cycle_ab_loop()
        assert _wait_until(lambda: win._ab_loop[0] is not None, timeout=3.0, qapp=qapp)
        win._engine.load(str(vid2))
        _wait_loaded(win._engine, vid2, qapp=qapp)
        assert _wait_until(lambda: win._ab_loop == (None, None), timeout=3.0, qapp=qapp)
        assert win._seek_slider._loop_fracs == (None, None)
    finally:
        win.close()
        win._engine.shutdown()


# ---------------------------------------------------------------------------
# TASK 5: Shortcuts cheat sheet & Single Source of Truth + UI Panel controls
# ---------------------------------------------------------------------------

def test_shortcuts_sheet_matches_registered_bindings_and_panel_behavior(tmp_path, qapp):
    cfg = tmp_path / "settings.json"
    store = SettingsStore(path=cfg)
    win = PlayerWindow(settings=store)
    try:
        win.show()
        QTest.qWaitForWindowActive(win, 2000)

        # Single source of truth: displayed key caps in ShortcutsPanel == registered QShortcuts.
        sheet_caps = win._shortcuts_panel.displayed_caps()
        reg_caps = [cap for cap, _sc in win._shortcuts]
        reg_seqs = [sc.key().toString() for _cap, sc in win._shortcuts]
        expected_seqs = [
            QKeySequence(binding["seq"]).toString()
            for _grp, entries in SHORTCUT_GROUPS
            for entry in entries
            for binding in entry["bindings"]
        ]
        assert sheet_caps == reg_caps
        assert reg_seqs == expected_seqs
        assert len(reg_seqs) == len(set(reg_seqs)), "Duplicate shortcut sequence detected"
        assert win._shortcuts_btn.toolTip() == "Shortcuts (F1)"

        # F1 opens ShortcutsPanel, Esc closes it.
        QTest.keyClick(win, Qt.Key.Key_F1)
        assert _wait_until(lambda: win._shortcuts_open and win._shortcuts_panel.isVisible(), timeout=3.0, qapp=qapp)
        QTest.keyClick(win, Qt.Key.Key_Escape)
        assert _wait_until(lambda: not win._shortcuts_open, timeout=3.0, qapp=qapp)

        # "?" (both Shift+? and unshifted ?) opens ShortcutsPanel, clicking video area closes it.
        QTest.keyClick(win, Qt.Key.Key_Question, Qt.KeyboardModifier.ShiftModifier)
        assert _wait_until(lambda: win._shortcuts_open and win._shortcuts_panel.isVisible(), timeout=3.0, qapp=qapp)
        QTest.mouseClick(win._video_frame, Qt.MouseButton.LeftButton)
        assert _wait_until(lambda: not win._shortcuts_open, timeout=3.0, qapp=qapp)

        QTest.keyClick(win, Qt.Key.Key_Question)
        assert _wait_until(lambda: win._shortcuts_open and win._shortcuts_panel.isVisible(), timeout=3.0, qapp=qapp)
        win._shortcuts_btn.click()
        assert _wait_until(lambda: not win._shortcuts_open, timeout=3.0, qapp=qapp)

        # Opening StylePanel closes ShortcutsPanel (mutual exclusivity) and Advanced UI works.
        win._open_shortcuts_panel()
        assert win._shortcuts_open
        win._open_style_panel()
        assert win._style_open and not win._shortcuts_open

        win._style_panel._sub_auto_buttons["exact"].click()
        qapp.processEvents()
        assert win._engine.get_sub_auto() == "exact"

        win._engine._remember_audio_lang("jpn")
        win._style_panel._forget_lang_btn.click()
        qapp.processEvents()
        assert win._engine.get_preferred_languages() == (None, None)

        # Fullscreen transition closes ShortcutsPanel instantly.
        win._open_shortcuts_panel()
        assert win._shortcuts_open
        win.toggle_fullscreen()
        assert not win._shortcuts_open
        assert not win._shortcuts_panel.isVisible()
        assert _wait_until(lambda: not win._transitioning, timeout=2.0, qapp=qapp)
        if win.is_fullscreen:
            win.toggle_fullscreen()
            assert _wait_until(lambda: not win._transitioning, timeout=2.0, qapp=qapp)
    finally:
        win.close()
        win._engine.shutdown()

