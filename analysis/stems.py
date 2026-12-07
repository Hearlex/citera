"""6-stem source separation using BS-RoFormer-SW (audio-separator) on CUDA."""

from __future__ import annotations

import logging
import math
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
import torch

from backend.config import BASE_DIR
from backend.media import transcode_to_ogg

logger = logging.getLogger(__name__)

MODELS_DIR = BASE_DIR / "models" / "audio-separator"

STEM_KEY_MAP = {
    "vocals": "vocals",
    "vocal": "vocals",
    "drums": "drums",
    "drum": "drums",
    "bass": "bass",
    "guitar": "guitar",
    "piano": "piano",
    "keys": "piano",
    "other": "other",
    "instrumental": "other",
}


def _canonical_stem_name(filename: str) -> str:
    lower = filename.lower()
    for token, canonical in STEM_KEY_MAP.items():
        if f"({token})" in lower or f"_{token}." in lower or f"-{token}." in lower or lower.startswith(token):
            return canonical
    return "other"


def _compute_rms(wav_path: Path) -> float:
    try:
        data, _ = sf.read(str(wav_path), dtype="float32", always_2d=False)
        if data.size == 0:
            return 0.0
        return float(math.sqrt(float(np.mean(np.square(data)))))
    except Exception:
        return 0.0


def _make_other_exact(input_wav: Path, stem_jobs: list[tuple[str, Path, Path]]) -> None:
    other = next((src for key, src, _ in stem_jobs if key == "other"), None)
    if other is None:
        return
    mix, sr = sf.read(str(input_wav), dtype="float32", always_2d=True)
    rest = np.zeros_like(mix)
    for key, src, _ in stem_jobs:
        if key == "other":
            continue
        y, ysr = sf.read(str(src), dtype="float32", always_2d=True)
        if ysr != sr or y.shape[1] != mix.shape[1]:
            return  # unexpected format: keep the model's own 'other'
        n = min(len(y), len(rest))
        rest[:n] += y[:n]
    sf.write(str(other), mix - rest, sr)


def separate_stems(
    audio_path: Path,
    track_dir: Path,
    track_id: str,
    model_filename: str = "BS-Roformer-SW.ckpt",
) -> tuple[dict[str, str], dict[str, float]]:
    """Separate audio into 6 stems (vocals, drums, bass, guitar, piano, other) as OGG files."""
    from audio_separator.separator import Separator

    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    stems_dir = track_dir / "stems"
    stems_dir.mkdir(parents=True, exist_ok=True)

    stems_urls: dict[str, str] = {}
    raw_rms: dict[str, float] = {}

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_out = Path(tmpdir)
        # Ensure WAV input so audio-separator never chokes on opus/ogg containers
        input_wav = tmp_out / "input.wav"
        data, sr = sf.read(str(audio_path), dtype="float32", always_2d=True) if audio_path.suffix.lower() == ".wav" else (None, None)
        if data is not None and sr is not None:
            sf.write(str(input_wav), data, sr)
        else:
            import subprocess

            subprocess.run(
                ["ffmpeg", "-y", "-i", str(audio_path), "-ar", "44100", "-ac", "2", str(input_wav)],
                capture_output=True,
                check=True,
                timeout=120,
            )

        separator = Separator(
            output_dir=str(tmp_out),
            output_format="WAV",
            model_file_dir=str(MODELS_DIR),
            log_level=logging.WARNING,
            use_autocast=torch.cuda.is_available(),
        )
        separator.load_model(model_filename=model_filename)
        output_files = separator.separate(str(input_wav))

        stem_jobs: list[tuple[str, Path, Path]] = []
        for out_file in output_files:
            out_path = Path(out_file)
            if not out_path.is_absolute():
                out_path = tmp_out / out_path
            if not out_path.exists():
                continue
            stem_key = _canonical_stem_name(out_path.name)
            rms = _compute_rms(out_path)
            raw_rms[stem_key] = max(raw_rms.get(stem_key, 0.0), rms)
            target_ogg = stems_dir / f"{stem_key}.ogg"
            stem_jobs.append((stem_key, out_path, target_ogg))
            stems_urls[stem_key] = f"/library/{track_id}/stems/{stem_key}.ogg"

        from analysis.sam_split import sam_mode

        if sam_mode() in ("mask", "off"):
            # exact remainder: 'other' = the original minus every other stem, so all stems add up to the song
            _make_other_exact(input_wav, stem_jobs)

        with ThreadPoolExecutor(max_workers=min(6, max(1, len(stem_jobs)))) as pool:
            list(pool.map(lambda job: transcode_to_ogg(job[1], job[2]), stem_jobs))

        del separator
        if torch.cuda.is_available():
            torch.cuda.empty_cache()

    total_rms = sum(raw_rms.values()) or 1.0
    stem_energies = {k: round(v / total_rms, 4) for k, v in raw_rms.items()}
    return stems_urls, stem_energies
