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
            "-c:a",
            "libvorbis",
            "-q:a",
            "5",
            str(target_ogg),
        ],
    ]
    for cmd in commands:
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=120)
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
) -> dict[str, Any]:
    """Store original file in library/<id>/, transcode to OGG, and register in SQLite."""
    source_hash = compute_sha256(source_path)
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
    )


def _infer_kind_from_path(path: Path, default_kind: str) -> str:
    parts = {p.lower() for p in path.parts}
    if parts & {"ambience", "ambient", "kornyezet", "környezet"}:
        return "ambience"
    if parts & {"sfx", "effektek", "effects", "effect"}:
        return "sfx"
    if parts & {"music", "zene"}:
        return "music"
    return default_kind


def import_local_folder(
    *,
    db: Database,
    folder_path: Path | None = None,
    default_kind: str = "music",
) -> dict[str, Any]:
    """Scan a local folder recursively and import new audio tracks."""
    root = folder_path or IMPORT_DIR
    root.mkdir(parents=True, exist_ok=True)
    imported: list[dict[str, Any]] = []
    skipped = 0

    for item in sorted(root.rglob("*")):
        if not item.is_file() or item.suffix.lower() not in SUPPORTED_AUDIO_EXTS:
            continue
        file_hash = compute_sha256(item)
        if db.find_track_by_hash(file_hash):
            skipped += 1
            continue
        inferred_kind = _infer_kind_from_path(item.relative_to(root), default_kind)
        rel_tags = [p.lower() for p in item.relative_to(root).parts[:-1] if p.strip()]
        track = ingest_audio_file(
            db=db,
            source_path=item,
            original_filename=item.name,
            title=item.stem.replace("_", " ").replace("-", " ").strip(),
            kind=inferred_kind,
            tags=rel_tags,
            loopable=(inferred_kind == "ambience"),
            deduplicate=True,
        )
        imported.append(track)

    return {"folder": str(root), "imported_count": len(imported), "skipped_count": skipped, "tracks": imported}
