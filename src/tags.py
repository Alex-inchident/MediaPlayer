import math

import mutagen


def _empty_tags() -> dict[str, object]:
    return {"title": "", "artist": "", "album": "", "duration": 0.0}


def _extract_text(raw: object) -> str:
    if raw is None:
        return ""
    if isinstance(raw, (list, tuple)):
        parts: list[str] = []
        for item in raw:
            text = _extract_text(item)
            if text:
                parts.append(text)
        return ", ".join(parts)
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace").strip()
    return str(raw).strip()


def read_tags(path: str) -> dict[str, object]:
    if not path:
        return _empty_tags()
    try:
        # easy=True exposes normalized text keys across MP3, FLAC, M4A/MP4, OGG, and Opus without loading picture frames.
        audio = mutagen.File(str(path), easy=True)
    except Exception:
        return _empty_tags()

    if audio is None:
        return _empty_tags()

    result = _empty_tags()
    try:
        info = getattr(audio, "info", None)
        raw_length = getattr(info, "length", 0.0) if info is not None else 0.0
        duration = float(raw_length) if raw_length is not None else 0.0
        if math.isfinite(duration) and duration > 0.0:
            result["duration"] = duration
    except Exception:
        result["duration"] = 0.0

    try:
        tags = getattr(audio, "tags", None)
        if tags is not None:
            items = tags.items() if hasattr(tags, "items") else ()
            lowered: dict[str, object] = {}
            for key, value in items:
                k = str(key).strip().lower()
                if k not in lowered:
                    lowered[k] = value
            for field in ("title", "artist", "album"):
                if field in lowered:
                    result[field] = _extract_text(lowered[field])
    except Exception:
        pass

    return result
