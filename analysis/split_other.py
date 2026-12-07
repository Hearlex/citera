"""Model-free refinement of the catch-all 'other' stem.

Non-traditional music (ambient, folk, world, synth, soundtrack) often ends up
almost entirely in the 'other' stem, which leaves the mood sliders little to
work with.  This module splits it – without any AI model – into:

* ``other_perc`` – percussive / transient part (plucks, hits, rattles)
* ``other_low``  – sustained low part (drones, low pads)       < ~250 Hz
* ``other_mid``  – sustained mid part (chords, melody body)     250 Hz – 3.5 kHz
* ``other_high`` – sustained high part (shimmer, air, bells)    > ~3.5 kHz

Harmonic/percussive separation uses soft masks that sum to one and the band
masks are complementary, so the parts add back up to the original stem.
"""

from __future__ import annotations

import logging
import math
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

logger = logging.getLogger(__name__)

N_FFT = 2048
HOP = 512
LOW_HZ = 250.0
HIGH_HZ = 3500.0
CROSSOVER_OCTAVES = 0.5  # width of the smooth band transitions
MIN_PART_SHARE = 0.04  # parts quieter than this (relative to 'other') get merged

PART_LABELS = {
    "other_perc": "Other · percussion",
    "other_low": "Other · low",
    "other_mid": "Other · mid",
    "other_high": "Other · high",
}


def _band_masks(freqs: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Complementary low/mid/high masks with smooth (log-frequency) crossovers."""
    logf = np.log2(np.maximum(freqs, 1.0))

    def smooth_step(edge_hz: float) -> np.ndarray:
        x = (logf - math.log2(edge_hz)) / CROSSOVER_OCTAVES
        return 0.5 * (1.0 + np.tanh(x * 2.5))  # 0 below the edge, 1 above

    above_low = smooth_step(LOW_HZ)
    above_high = smooth_step(HIGH_HZ)
    low = 1.0 - above_low
    high = above_high
    mid = 1.0 - low - high
    mid = np.clip(mid, 0.0, 1.0)
    total = low + mid + high
    return low / total, mid / total, high / total


def _rms(x: np.ndarray) -> float:
    return float(math.sqrt(float(np.mean(np.square(x))))) if x.size else 0.0


def split_other_audio(audio: np.ndarray, sr: int) -> dict[str, np.ndarray]:
    """Split a (samples, channels) array into the 4 parts. Pure function (tested)."""
    import librosa

    if audio.ndim == 1:
        audio = audio[:, None]
    n = audio.shape[0]
    freqs = librosa.fft_frequencies(sr=sr, n_fft=N_FFT)
    m_low, m_mid, m_high = (m[:, None] for m in _band_masks(freqs))
    parts = {k: np.zeros_like(audio, dtype=np.float32) for k in PART_LABELS}
    for ch in range(audio.shape[1]):
        spec = librosa.stft(audio[:, ch].astype(np.float32), n_fft=N_FFT, hop_length=HOP)
        harm, perc = librosa.decompose.hpss(spec, margin=1.0)
        outputs = {
            "other_perc": perc,
            "other_low": harm * m_low,
            "other_mid": harm * m_mid,
            "other_high": harm * m_high,
        }
        for name, s in outputs.items():
            parts[name][:, ch] = librosa.istft(s, hop_length=HOP, n_fft=N_FFT, length=n)
    return parts


def merge_small_parts(parts: dict[str, np.ndarray], base_rms: float) -> dict[str, np.ndarray]:
    """Fold parts below MIN_PART_SHARE into the loudest part so no near-silent stems remain."""
    shares = {k: _rms(v) / (base_rms or 1.0) for k, v in parts.items()}
    loudest = max(shares, key=lambda k: shares[k])
    kept = {k: v for k, v in parts.items() if shares[k] >= MIN_PART_SHARE or k == loudest}
    for k, v in parts.items():
        if k not in kept:
            kept[loudest] = kept[loudest] + v
    return kept


def split_other_stem(*, track_dir: Path, track_id: str) -> tuple[dict[str, str], dict[str, float]]:
    """Split ``stems/other.ogg`` into parts. Returns (stem urls, share of the 'other' energy)."""
    from backend.media import transcode_to_ogg

    stems_dir = track_dir / "stems"
    src = stems_dir / "other.ogg"
    audio, sr = sf.read(str(src), dtype="float32", always_2d=True)
    base_rms = _rms(audio)
    parts = merge_small_parts(split_other_audio(audio, sr), base_rms)
    if len(parts) < 2:
        return {}, {}

    urls: dict[str, str] = {}
    shares: dict[str, float] = {}
    tmp_dir = stems_dir / "_split_tmp"
    tmp_dir.mkdir(exist_ok=True)
    try:
        for name, data in parts.items():
            wav = tmp_dir / f"{name}.wav"
            sf.write(str(wav), data, sr)
            transcode_to_ogg(wav, stems_dir / f"{name}.ogg")
            urls[name] = f"/library/{track_id}/stems/{name}.ogg"
            shares[name] = _rms(data) / (base_rms or 1.0)
    finally:
        for f in tmp_dir.glob("*.wav"):
            f.unlink(missing_ok=True)
        try:
            tmp_dir.rmdir()
        except OSError:
            pass
    return urls, shares


def apply_split_to_analysis(
    analysis: dict[str, Any],
    *,
    track_dir: Path,
    track_id: str,
    min_share: float = 0.15,
    force: bool = False,
) -> dict[str, Any]:
    """Replace a dominant 'other' stem by its parts (mutates and returns the analysis)."""
    stems = dict(analysis.get("stems") or {})
    energies = dict(analysis.get("stem_energies") or {})
    if "other" not in stems or not (track_dir / "stems" / "other.ogg").exists():
        analysis["split_status"] = "skipped"
        return analysis
    if not force and float(energies.get("other", 0.0)) < min_share:
        analysis["split_status"] = "skipped"
        return analysis
    try:
        urls, shares = split_other_stem(track_dir=track_dir, track_id=track_id)
    except Exception as exc:  # pragma: no cover - defensive, keeps the 6-stem result
        logger.exception("Splitting 'other' failed: %s", exc)
        analysis["split_status"] = "error"
        return analysis
    if not urls:
        analysis["split_status"] = "no_gain"
        return analysis
    other_total = float(energies.pop("other", 0.0))
    stems.pop("other", None)
    stems.update(urls)
    for name, share in shares.items():
        energies[name] = round(share * other_total, 4)
    analysis["stems"] = stems
    analysis["stem_energies"] = energies
    analysis["split_status"] = "done"
    # roles must be re-suggested for the new stems (manual ones for other stems are kept)
    from analysis.roles import suggest_roles

    roles = dict(analysis.get("stem_roles") or {})
    roles.pop("other", None)
    analysis["stem_roles"] = suggest_roles(stems, energies, existing=roles)
    return analysis
