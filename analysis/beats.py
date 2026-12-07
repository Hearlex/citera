"""Beat, downbeat, and BPM estimation using Beat This! on CUDA."""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

import numpy as np
import soundfile as sf
import torch


def analyze_beats(audio_path: Path) -> tuple[float | None, list[float], list[float]]:
    """Extract BPM, beat timestamps, and downbeat timestamps (in seconds)."""
    from beat_this.inference import Audio2Beats

    device = "cuda" if torch.cuda.is_available() else "cpu"

    with tempfile.TemporaryDirectory() as tmpdir:
        wav_path = Path(tmpdir) / "beat_input.wav"
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(audio_path), "-ac", "1", "-ar", "22050", str(wav_path)],
            capture_output=True,
            check=True,
            timeout=90,
        )
        waveform, sr = sf.read(str(wav_path), dtype="float32")

    predictor = Audio2Beats(checkpoint_path="final0", device=device, dbn=False)
    beats_arr, downbeats_arr = predictor(waveform, sr)

    beats = [round(float(t), 4) for t in np.asarray(beats_arr).tolist()]
    downbeats = [round(float(t), 4) for t in np.asarray(downbeats_arr).tolist()]

    bpm: float | None = None
    if len(beats) >= 2:
        diffs = np.diff(np.asarray(beats, dtype=np.float64))
        valid = diffs[(diffs > 0.2) & (diffs < 2.0)]
        if valid.size > 0:
            bpm = round(float(60.0 / np.median(valid)), 1)

    del predictor
    if torch.cuda.is_available():
        torch.cuda.empty_cache()

    return bpm, beats, downbeats
