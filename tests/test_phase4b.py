"""Phase 4b – per-section features: busyness gate for Energia, minor/major preference for Szín."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from analysis.features import chroma_series, stem_activity_series
from backend import adaptive as adp
from tests.test_phase3 import BASE, SECTIONS, _analysis

SR = 22050

# C major triad vs A minor triad (pitch classes C=0 … B=11)
C_MAJOR = [1.0 if i in (0, 4, 7) else 0.05 for i in range(12)]
A_MINOR = [1.0 if i in (9, 0, 4) else 0.05 for i in range(12)]
D_MINOR = [1.0 if i in (2, 5, 9) else 0.05 for i in range(12)]


def _chroma_for_sections(per_section: dict[str, list[float]]) -> dict:
    frames: list[list[float]] = []
    for s in SECTIONS:
        vec = per_section[s["id"]]
        total = sum(vec)
        frames += [[v / total for v in vec]] * int(s["end"] - s["start"])
    return {"hop": 1.0, "frames": frames}


def test_activity_series_separates_busy_from_calm() -> None:
    t = np.arange(SR * 4) / SR
    pad = 0.3 * np.sin(2 * np.pi * 220 * t)  # one long note
    clicks = np.zeros_like(t)
    for k in range(0, len(t), SR // 8):  # 8 notes per second, bright
        clicks[k : k + 400] = 0.6 * np.sin(2 * np.pi * 3000 * t[: min(400, len(t) - k)])
    calm = stem_activity_series(pad.astype(np.float32))
    busy = stem_activity_series(clicks.astype(np.float32))
    assert len(calm["rms"]) == 4
    assert np.mean(busy["onsets"]) > np.mean(calm["onsets"]) + 3
    assert np.mean(busy["centroid"]) > np.mean(calm["centroid"])


def test_chroma_series_finds_the_notes() -> None:
    t = np.arange(SR * 2) / SR
    chord = sum(np.sin(2 * np.pi * f * t) for f in (261.63, 329.63, 392.0))  # C E G
    frames = chroma_series((0.2 * chord).astype(np.float32))
    mean = np.mean(np.array(frames), axis=0)
    top = set(np.argsort(mean)[-3:])
    assert top == {0, 4, 7}


def test_section_mode_detection() -> None:
    assert adp.chroma_tone(C_MAJOR)[1] == "major"
    assert adp.chroma_tone(A_MINOR)[1] in ("minor", None)  # relative minor shares C major's notes
    assert adp.chroma_tone(D_MINOR)[1] == "minor"
    assert adp.chroma_tone([0.0] * 12) == (0.0, None)


def _tonal_ad() -> dict:
    analysis = _analysis()
    analysis["chroma"] = _chroma_for_sections({"intro": C_MAJOR, "verse": D_MINOR, "chorus": C_MAJOR, "outro": D_MINOR})
    return adp.build_adaptive(analysis=analysis, duration_ms=48000, start_ms=0)


def test_color_prefers_minor_or_major_sections() -> None:
    ad = _tonal_ad()
    modes = {s["id"]: s["mode"] for s in ad["sections"]}
    assert modes["verse"] == "minor" and modes["chorus"] == "major"
    ad["mood"]["color"] = 0.5
    assert adp.effective_order(ad) == ["intro", "verse", "chorus", "outro"]
    ad["mood"]["color"] = 0.1  # dark: major sections are left out
    assert adp.effective_order(ad) == ["verse", "outro"]
    ad["mood"]["color"] = 0.9  # bright: minor sections are left out
    assert adp.effective_order(ad) == ["intro", "chorus"]
    # nothing matches -> plain order
    ad["sections"] = [dict(s, mode=None) for s in ad["sections"]]
    ad["mood"]["color"] = 0.1
    assert adp.effective_order(ad) == ad["order"]


def test_color_change_reroutes_future_without_touching_present() -> None:
    ad = _tonal_ad()
    ad["rate"] = 1.0
    ad["mood"]["color"] = 0.5
    adp.restart_timeline(ad, 0)
    assert adp.locate(ad, 30_000)["section_id"] == "chorus"
    ad["mood"]["color"] = 0.1
    adp.rebase_continuous(ad, 9_000, now=8_900)  # inside the verse
    assert adp.locate(ad, 12_000)["section_id"] == "verse"  # current section keeps playing
    assert adp.locate(ad, 30_000)["section_id"] == "outro"  # chorus (major) skipped


def test_section_features_aggregate_series() -> None:
    analysis = _analysis()
    n = 48
    analysis["stem_activity"] = {
        "vocals": {"hop": 1.0, "rms": [0.2] * n, "onsets": [1.0] * n, "centroid": [800.0] * n},
        "other": {"hop": 1.0, "rms": [0.1] * n, "onsets": [6.0] * 24 + [0.5] * 24, "centroid": [3000.0] * n},
    }
    ad = adp.build_adaptive(analysis=analysis, duration_ms=48000, start_ms=0)
    feats = ad["section_features"]
    assert feats["verse"]["other"][1] == pytest.approx(6.0)
    assert feats["outro"]["other"][1] == pytest.approx(0.5)
    assert feats["verse"]["vocals"][2] == pytest.approx(800.0)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_energy_gate_drops_busiest_stem_first(tmp_path: Path) -> None:
    esbuild = BASE / "web" / "node_modules" / ".bin" / ("esbuild.cmd" if shutil.os.name == "nt" else "esbuild")
    if not esbuild.exists():
        pytest.skip("esbuild not available")
    bundle = tmp_path / "mv.mjs"
    subprocess.run(
        [
            str(esbuild),
            str(BASE / "web" / "src" / "audio" / "MusicVoice.ts"),
            "--bundle",
            "--format=esm",
            "--external:./stretch",
            f"--outfile={bundle}",
        ],
        check=True,
        capture_output=True,
    )
    feats = {"pad": [0.2, 0.3, 400.0], "violin": [0.2, 7.0, 3500.0], "flute": [0.2, 2.0, 1500.0], "drums": [0.3, 8.0, 5000.0]}
    roles = {"pad": "harmony", "violin": "harmony", "flute": "melody", "drums": "rhythm"}
    # the Signalsmith worklet is browser-only: a tiny CommonJS stub stands in for './stretch'
    (tmp_path / "stretch").write_text("exports.createStretchNode = function () { return null; };\n", encoding="utf-8")
    runner = tmp_path / "run.mjs"
    runner.write_text(
        "import { activityScores, computeMix } from './mv.mjs';\n"
        f"const feats = {json.dumps(feats)}; const roles = {json.dumps(roles)};\n"
        "const act = activityScores(feats, roles);\n"
        "const mix = (e) => computeMix({energy: e, space: 0.3, color: 0.5, focus: 0.7}, roles, 'flute', {}, undefined, act).stemGains;\n"
        "console.log(JSON.stringify({act, low: mix(0.05), mid: mix(0.5), high: mix(1)}));\n",
        encoding="utf-8",
    )
    out = json.loads(subprocess.run(["node", str(runner)], check=True, capture_output=True, text=True).stdout)
    act = out["act"]
    assert "drums" not in act  # rhythm keeps its own curve
    assert act["pad"] == 0 and act["violin"] == 1 and 0 < act["flute"] < 1
    assert out["low"]["violin"] < 0.01  # busiest stem silent at low energy
    assert out["low"]["pad"] > 0.2  # calmest stem stays
    assert out["high"]["violin"] > 0.2  # everything plays at full energy
    assert out["mid"]["violin"] < out["high"]["violin"]


def test_sam_chunking_reassembles_seamlessly() -> None:
    from analysis.sam_split import separate_chunked

    sr = 1000
    t = np.arange(sr * 95) / sr  # 95 s: four overlapping chunks
    audio = (np.sin(2 * np.pi * 3 * t) + 0.5 * np.sin(2 * np.pi * 50 * t)).astype(np.float32)
    calls: list[int] = []

    def fake(seg: np.ndarray):
        calls.append(len(seg))
        # "separate" a fixed 40 % share; output one sample short, like a codec frame mismatch
        return 0.4 * seg[:-1], 0.6 * seg[:-1]

    target, residual = separate_chunked(fake, audio, sr, chunk_sec=30, overlap_sec=2)
    assert len(calls) == 4 and max(calls) == 30 * sr
    assert target.shape == audio.shape
    inner = slice(0, len(audio) - 1)  # the very last sample is padding
    assert np.allclose(target[inner] + residual[inner], audio[inner], atol=1e-4)
    assert np.allclose(target[inner], 0.4 * audio[inner], atol=1e-4)
