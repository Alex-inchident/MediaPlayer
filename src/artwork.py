import base64
from pathlib import Path

import mutagen
from mutagen.flac import Picture
from mutagen.id3 import APIC

_COVER_NAMES = ("cover", "folder", "front", "album")
_COVER_EXTS = (".jpg", ".jpeg", ".png")


def _extract_embedded(media_path: str) -> bytes | None:
    audio = mutagen.File(media_path)
    if audio is None:
        return None

    # FLAC stores images in audio.pictures rather than tags.
    pictures = getattr(audio, "pictures", None)
    if pictures:
        front = next((p for p in pictures if getattr(p, "type", None) == 3), pictures[0])
        if getattr(front, "data", None):
            return bytes(front.data)

    tags = getattr(audio, "tags", None)
    if tags is None:
        return None

    # MP3 / ID3 APIC frames.
    if hasattr(tags, "getall"):
        apics = tags.getall("APIC")
        if apics:
            front = next((a for a in apics if getattr(a, "type", None) == 3), apics[0])
            if getattr(front, "data", None):
                return bytes(front.data)
    for frame in tags.values() if hasattr(tags, "values") else ():
        if isinstance(frame, APIC) and getattr(frame, "data", None):
            return bytes(frame.data)

    # MP4 / M4A covr atom.
    covr = tags.get("covr") if hasattr(tags, "get") else None
    if covr:
        first = covr[0]
        if first:
            return bytes(first)

    # OGG Vorbis / Opus base64-encoded FLAC picture blocks.
    raw_blocks = tags.get("metadata_block_picture") if hasattr(tags, "get") else None
    if raw_blocks:
        for encoded in raw_blocks:
            try:
                pic = Picture(base64.b64decode(encoded))
                if pic.data:
                    return bytes(pic.data)
            except Exception:
                continue

    return None


def _find_folder_cover(media_path: str) -> bytes | None:
    folder = Path(media_path).parent
    if not folder.is_dir():
        return None

    candidates: dict[tuple[str, str], Path] = {}
    for entry in folder.iterdir():
        if not entry.is_file():
            continue
        stem = entry.stem.lower()
        ext = entry.suffix.lower()
        if stem in _COVER_NAMES and ext in _COVER_EXTS:
            candidates[(stem, ext)] = entry

    for name in _COVER_NAMES:
        for ext in _COVER_EXTS:
            match = candidates.get((name, ext))
            if match is not None:
                return match.read_bytes()

    return None


def find_artwork(media_path: str) -> bytes | None:
    try:
        embedded = _extract_embedded(media_path)
        if embedded:
            return embedded
    except Exception:
        # Malformed tags should still fall back to folder cover art.
        pass

    try:
        return _find_folder_cover(media_path)
    except Exception:
        return None
