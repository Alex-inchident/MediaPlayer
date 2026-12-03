import os
import subprocess
import sys
from pathlib import Path

import pytest

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


def run_ffmpeg(args: list[str]) -> None:
    res = subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(f"ffmpeg failed ({res.returncode}): {res.stderr}")


def make_test_video(
    out_path: Path,
    *,
    duration: float = 3.0,
    fps: int = 24,
    audio_langs: tuple[str, ...] = ("eng",),
    sub_tracks: tuple[tuple[str, str], ...] = (),
    default_sub_index: int | None = None,
) -> Path:
    """Create a real synthetic MKV/MP4 video with configurable audio/subtitle streams."""
    cmd: list[str] = [
        "-f", "lavfi",
        "-i", f"testsrc2=size=320x180:rate={fps}:duration={duration}",
    ]
    for i, _lang in enumerate(audio_langs):
        freq = 440 + i * 220
        cmd.extend(["-f", "lavfi", "-i", f"sine=frequency={freq}:duration={duration}"])

    sub_files: list[Path] = []
    for idx, (lang, text) in enumerate(sub_tracks):
        srt_path = out_path.with_suffix(f"._tmp_{idx}.srt")
        srt_path.write_text(
            f"1\n00:00:00,000 --> 00:00:{int(duration):02d},000\n{text}\n",
            encoding="utf-8",
        )
        sub_files.append(srt_path)
        cmd.extend(["-i", str(srt_path)])

    cmd.extend(["-map", "0:v:0", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "12"])
    for i, lang in enumerate(audio_langs):
        cmd.extend(["-map", f"{1 + i}:a:0"])
        cmd.extend([f"-metadata:s:a:{i}", f"language={lang}"])
    if audio_langs:
        cmd.extend(["-c:a", "aac", "-b:a", "64k"])

    sub_input_offset = 1 + len(audio_langs)
    for idx, (lang, _text) in enumerate(sub_tracks):
        cmd.extend(["-map", f"{sub_input_offset + idx}:0"])
        cmd.extend([f"-metadata:s:s:{idx}", f"language={lang}"])
        if default_sub_index is not None and idx == default_sub_index:
            cmd.extend([f"-disposition:s:{idx}", "default"])
        else:
            cmd.extend([f"-disposition:s:{idx}", "0"])
    if sub_tracks:
        cmd.extend(["-c:s", "srt"])

    cmd.append(str(out_path))
    try:
        run_ffmpeg(cmd)
    finally:
        for p in sub_files:
            p.unlink(missing_ok=True)
    return out_path


def make_test_audio(out_path: Path, *, duration: float = 2.0, freq: int = 440) -> Path:
    run_ffmpeg([
        "-f", "lavfi",
        "-i", f"sine=frequency={freq}:duration={duration}",
        "-c:a", "libmp3lame",
        "-b:a", "96k",
        str(out_path),
    ])
    return out_path


@pytest.fixture(scope="session")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "xcb")
    from PySide6.QtGui import QSurfaceFormat
    from PySide6.QtWidgets import QApplication

    fmt = QSurfaceFormat()
    fmt.setRenderableType(QSurfaceFormat.RenderableType.OpenGL)
    fmt.setVersion(3, 3)
    fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
    fmt.setSwapInterval(0)
    QSurfaceFormat.setDefaultFormat(fmt)

    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app
