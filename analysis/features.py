"""Per-second musical features that the live mix uses.

* ``stem_activity`` – for every stem: loudness, note density (onsets / second) and
  brightness (spectral centroid) in fixed windows.  The Energia fader uses it to drop
  the busiest, brightest stems first and keep the calm ones.
* ``chroma`` – 12 pitch-class energies per window of the harmonic stems.  Per section
  this tells whether the harmony leans minor (dark) or major (bright) for the Szín fader.

Both are stored as time series (not per section) so the section editor can move
section boundaries freely: ``backend.adaptive`` aggregates them per section.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

HOP_SEC = 1.0
SR = 22050
# stems that carry rhythm only: no harmony information
NON_HARMONIC = ("drums", "other_perc")


def _load_mono(path: Path, sr: int = SR) -> np.ndarray | None:
    try:
        import librosa

        y, _ = librosa.load(str(path), sr=sr, mono=True)
        return y.astype(np.float32)
    except Exception as exc:  # pragma: no cover - depends on file / codec
        logger.warning("feature load failed for %s: %s", path, exc)
        return None


def stem_activity_series(y: np.ndarray, sr: int = SR, hop_sec: float = HOP_SEC) -> dict[str, list[float]]:
    """Loudness, onsets per second and spectral centroid (Hz) per window. Pure (tested)."""
    import librosa

    hop = 512
    n_win = max(1, int(np.ceil(len(y) / (sr * hop_sec))))
    rms = librosa.feature.rms(y=y, hop_length=hop)[0]
    centroid = librosa.feature.spectral_centroid(y=y, sr=sr, hop_length=hop)[0]
    onset_env = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop)
    # absolute threshold: a steady note must not count as onsets (the default normalisation would)
    onsets = librosa.onset.onset_detect(
        onset_envelope=onset_env, sr=sr, hop_length=hop, units="time", normalize=False, delta=1.0
    )
    frame_t = librosa.frames_to_time(np.arange(len(rms)), sr=sr, hop_length=hop)

    out_rms: list[float] = []
    out_on: list[float] = []
    out_cen: list[float] = []
    peak = float(np.max(rms)) if rms.size else 0.0
    gate = peak * 0.05
    for w in range(n_win):
        t0, t1 = w * hop_sec, (w + 1) * hop_sec
        sel = (frame_t >= t0) & (frame_t < t1)
        r = rms[sel]
        level = float(np.sqrt(np.mean(np.square(r)))) if r.size else 0.0
        out_rms.append(round(level, 5))
        out_on.append(round(float(np.count_nonzero((onsets >= t0) & (onsets < t1))) / hop_sec, 3))
        # centroid weighted by loudness, ignoring near-silent frames
        c = centroid[sel]
        wts = r * (r > gate)
        out_cen.append(round(float(np.sum(c * wts) / np.sum(wts)), 1) if r.size and np.sum(wts) > 0 else 0.0)
    return {"rms": out_rms, "onsets": out_on, "centroid": out_cen}


def chroma_series(y: np.ndarray, sr: int = SR, hop_sec: float = HOP_SEC) -> list[list[float]]:
    """12 pitch-class energies per window (C, C#, ... B), each window summing to 1 (or 0 if silent)."""
    import librosa

    hop = 512
    chroma = librosa.feature.chroma_cqt(y=y, sr=sr, hop_length=hop)
    frame_t = librosa.frames_to_time(np.arange(chroma.shape[1]), sr=sr, hop_length=hop)
    rms = librosa.feature.rms(y=y, hop_length=hop)[0][: chroma.shape[1]]
    n_win = max(1, int(np.ceil(len(y) / (sr * hop_sec))))
    out: list[list[float]] = []
    for w in range(n_win):
        sel = (frame_t >= w * hop_sec) & (frame_t < (w + 1) * hop_sec)
        if not np.any(sel):
            out.append([0.0] * 12)
            continue
        v = (chroma[:, sel] * rms[sel]).sum(axis=1)
        total = float(v.sum())
        out.append([round(float(x / total), 4) for x in v] if total > 1e-9 else [0.0] * 12)
    return out


def analyze_features(track_dir: Path, stems: dict[str, str]) -> dict[str, Any]:
    """Compute ``stem_activity`` for every stem file and ``chroma`` of the harmonic stems."""
    stems_dir = track_dir / "stems"
    activity: dict[str, Any] = {}
    harmonic_sum: np.ndarray | None = None
    for name in stems:
        path = stems_dir / f"{name}.ogg"
        if not path.exists():
            continue
        y = _load_mono(path)
        if y is None or not y.size:
            continue
        activity[name] = {"hop": HOP_SEC, **stem_activity_series(y)}
        if name not in NON_HARMONIC:
            if harmonic_sum is None:
                harmonic_sum = y.copy()
            else:
                n = min(len(harmonic_sum), len(y))
                harmonic_sum = harmonic_sum[:n] + y[:n]
    chroma: dict[str, Any] = {}
    if harmonic_sum is not None and harmonic_sum.size:
        chroma = {"hop": HOP_SEC, "frames": chroma_series(harmonic_sum)}
    return {"stem_activity": activity, "chroma": chroma}
