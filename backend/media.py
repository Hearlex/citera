"""Audio ingestion, ffmpeg OGG transcoding and folder import."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any

from backend.config import IMPORT_DIR
from backend.db import Database

SUPPORTED_AUDIO_EXTS = {".mp3", ".wav", ".ogg", ".flac", ".m4a", ".aac", ".opus", ".webm"}


def compute_sha256(file_path: Path) -> str:
    digest = hashlib.sha256()
    with file_path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def probe_duration_ms(file_path: Path) -> int:
    """Read audio duration in milliseconds via ffprobe."""
    try:
        res = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(file_path),
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=20,
        )
        if res.returncode == 0 and res.stdout.strip():
            return max(0, int(round(float(res.stdout.strip()) * 1000)))
    except Exception:
        pass
    return 0


def transcode_to_ogg(source_path: Path, target_ogg: Path) -> tuple[Path, int]:
    """Transcode source audio into compact OGG (Opus, fallback Vorbis) via ffmpeg."""
    target_ogg.parent.mkdir(parents=True, exist_ok=True)
    commands = [
        [
            "ffmpeg",
            "-y",
            "-i",
            str(source_path),
            "-vn",
            "-ac",
            "2",  # surround / quad field recordings play as stereo in the browser
            "-c:a",
            "libopus",
            "-b:a",
            "112k",
            str(target_ogg),
        ],
        [
            "ffmpeg",
            "-y",
            "-i",
            str(source_path),
            "-vn",
            "-ac",
            "2",
            "-c:a",
            "libvorbis",
            "-q:a",
            "5",
            str(target_ogg),
        ],
    ]
    for cmd in commands:
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=900)  # long ambience recordings
            if res.returncode == 0 and target_ogg.exists() and target_ogg.stat().st_size > 0:
                duration_ms = probe_duration_ms(target_ogg) or probe_duration_ms(source_path)
                return target_ogg, duration_ms
        except Exception:
            continue

    # Fallback: copy original if already ogg or ffmpeg unavailable
    shutil.copy2(source_path, target_ogg)
    return target_ogg, probe_duration_ms(source_path)


def ingest_audio_file(
    *,
    db: Database,
    source_path: Path,
    original_filename: str,
    title: str,
    kind: str,
    tags: list[str] | None = None,
    loopable: bool | None = None,
    deduplicate: bool = False,
    credit: str = "",
    artist: str = "",
    source_hash: str = "",
) -> dict[str, Any]:
    """Store original file in library/<id>/, transcode to OGG, and register in SQLite."""
    source_hash = source_hash or compute_sha256(source_path)
    if deduplicate:
        existing = db.find_track_by_hash(source_hash)
        if existing:
            return existing

    track_id = uuid.uuid4().hex[:12]
    track_dir = db.library_dir / track_id
    track_dir.mkdir(parents=True, exist_ok=True)

    ext = Path(original_filename).suffix.lower() or source_path.suffix.lower() or ".bin"
    stored_original = track_dir / f"original{ext}"
    shutil.copy2(source_path, stored_original)

    target_ogg = track_dir / "audio.ogg"
    _, duration_ms = transcode_to_ogg(stored_original, target_ogg)

    is_loopable = loopable if loopable is not None else (kind == "ambience")
    return db.create_track(
        track_id=track_id,
        title=title or Path(original_filename).stem,
        kind=kind,
        original_filename=original_filename,
        original_path=str(stored_original.relative_to(db.library_dir)),
        ogg_path=str(target_ogg.relative_to(db.library_dir)),
        duration_ms=duration_ms,
        tags=tags or [],
        loopable=is_loopable,
        source_hash=source_hash,
        credit=credit,
        artist=artist,
    )


def import_local_folder(
    *,
    db: Database,
    folder_path: Path | None = None,
    default_kind: str = "music",
    progress: Any = None,
    on_track: Any = None,
) -> dict[str, Any]:
    """Scan a folder recursively and import new audio (sound-pack layout and citera.json metadata)."""
    from backend.soundpacks import import_soundpacks

    return import_soundpacks(
        db=db, root=folder_path or IMPORT_DIR, default_kind=default_kind, progress=progress, on_track=on_track
    )
