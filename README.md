# MediaPlayer

MediaPlayer is a minimal, pitch-black Linux desktop audio and video player built with PySide6 and `python-mpv` (`libmpv`), featuring a frameless OpenGL video surface, queue management with shuffle/repeat, audio/subtitle track switching, live subtitle styling with presets, video picture controls, and persistent settings/resume playback.

> **Note:** This is a **Phase 1 prototype** designed as a working reference for a Phase 2 rebuild in Flutter + `media_kit`.

## System Dependencies

Install `mpv` and `libmpv` development headers (required at runtime by `python-mpv`):

```bash
# Ubuntu / Debian
sudo apt update && sudo apt install -y mpv libmpv-dev

# Fedora
sudo dnf install -y mpv mpv-libs-devel

# Arch Linux
sudo pacman -S mpv
```

## Running

Using `uv`:

```bash
uv sync
uv run python src/main.py [file_or_folder ...]
```

Or using a Python virtual environment (`>= 3.13`):

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install pyside6 python-mpv mutagen
python src/main.py [file_or_folder ...]
```

## Keyboard Shortcuts

See the full keyboard shortcut table and architecture notes in [NOTES.md](NOTES.md#keyboard-shortcuts).
