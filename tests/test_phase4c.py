"""Phase 4c – Alapállás is the original song; Szín limits; distinct place palettes."""

from __future__ import annotations

import itertools
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from backend import adaptive as adp
from tests.test_phase3 import BASE, _analysis
from tests.test_phase4b import _tonal_ad


def test_every_song_starts_in_alapallas() -> None:
    analysis = _analysis()
    analysis["valence"], analysis["arousal"] = 0.05, 0.95  # strongly coloured song: still starts neutral
    ad = adp.build_adaptive(analysis=analysis, duration_ms=48000, start_ms=0)
    assert ad["mood"] == adp.DEFAULT_MOOD == {"energy": 1.0, "space": 0.0, "color": 0.5, "focus": 0.5}


def test_three_point_ranges() -> None:
    assert adp.lerp([4.0, 0.0, -2.0], 0.0) == 4.0
    assert adp.lerp([4.0, 0.0, -2.0], 0.5) == 0.0
    assert adp.lerp([4.0, 0.0, -2.0], 1.0) == -2.0
    assert adp.lerp([4.0, 0.0, -2.0], 0.25) == pytest.approx(2.0)
    assert adp.lerp([1.0, 3.0], 0.5) == 2.0


def test_color_limits_are_20_and_80() -> None:
    ad = _tonal_ad()
    plain = ["intro", "verse", "chorus", "outro"]
    for c, expected in ((0.25, plain), (0.75, plain), (0.15, ["verse", "outro"]), (0.85, ["intro", "chorus"])):
        ad["mood"]["color"] = c
        assert adp.effective_order(ad) == expected, c


def test_places_are_nine_clearly_different_sounds() -> None:
    places = adp.DEFAULT_PLACES
    assert len(places) == 9 and len({p["id"] for p in places}) == 9
    keys = ("energy", "space", "color", "focus")
    for a, b in itertools.combinations(places, 2):
        dist = sum(abs(a[k] - b[k]) for k in keys)
        assert dist >= 0.5, (a["name"], b["name"], dist)
    presets = json.loads((BASE / "presets.json").read_text(encoding="utf-8"))
    assert presets["places"] == places


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_alapallas_mix_is_the_untouched_original(tmp_path: Path) -> None:
    esbuild = BASE / "web" / "node_modules" / ".bin" / ("esbuild.cmd" if shutil.os.name == "nt" else "esbuild")
    if not esbuild.exists():
        pytest.skip("esbuild not available")
    bundle = tmp_path / "mv.mjs"
    subprocess.run(
        [str(esbuild), str(BASE / "web" / "src" / "audio" / "MusicVoice.ts"), "--bundle", "--format=esm", "--external:./stretch", f"--outfile={bundle}"],
        check=True,
        capture_output=True,
    )
    (tmp_path / "stretch").write_text("exports.createStretchNode = function () { return null; };\n", encoding="utf-8")
    feats = {"pad": [0.2, 0.3, 400.0], "violin": [0.2, 7.0, 3500.0], "flute": [0.2, 2.0, 1500.0], "drums": [0.3, 8.0, 5000.0]}
    roles = {"pad": "harmony", "violin": "texture", "flute": "melody", "drums": "rhythm", "bass": "low"}
    runner = tmp_path / "run.mjs"
    runner.write_text(
        "import { activityScores, computeMix, DEFAULT_MOOD } from './mv.mjs';\n"
        f"const roles = {json.dumps(roles)};\n"
        f"const act = activityScores({json.dumps(feats)}, roles);\n"
        "console.log(JSON.stringify({mood: DEFAULT_MOOD, mix: computeMix(DEFAULT_MOOD, roles, 'flute', {}, undefined, act)}));\n",
        encoding="utf-8",
    )
    out = json.loads(subprocess.run(["node", str(runner)], check=True, capture_output=True, text=True).stdout)
    assert out["mood"] == {"energy": 1, "space": 0, "color": 0.5, "focus": 0.5}
    mix = out["mix"]
    assert all(g == pytest.approx(1.0) for g in mix["stemGains"].values()), mix["stemGains"]
    assert mix["compressorRatio"] == pytest.approx(1.0)
    assert mix["reverbWet"] == pytest.approx(0.0)
    assert mix["stereoWidth"] == pytest.approx(1.0)
    assert mix["lowshelfDb"] == pytest.approx(0.0) and mix["highshelfDb"] == pytest.approx(0.0)
    assert mix["speechCutDb"] == pytest.approx(0.0)
    assert mix["lowpassHz"] >= 19999


def test_mask_split_adds_up_exactly_and_keeps_stereo() -> None:
    import numpy as np

    from analysis.sam_split import mask_split

    sr = 8000
    t = np.arange(sr * 3) / sr
    low = np.sin(2 * np.pi * 220 * t).astype(np.float32)
    high = 0.5 * np.sin(2 * np.pi * 1760 * t).astype(np.float32)
    other = np.stack([low + high, 0.5 * low + high], axis=1)  # stereo, different balance per side
    parts = mask_split(other, {"strings": low, "other": high}, n_fft=1024, hop=256)
    assert set(parts) == {"strings", "other"}
    assert parts["strings"].shape == other.shape
    assert np.allclose(parts["strings"] + parts["other"], other, atol=1e-5)
    inner = slice(sr // 2, -sr // 2)
    # the 220 Hz guide takes the low tone, with each side's own level
    assert np.corrcoef(parts["strings"][inner, 0], low[inner])[0, 1] > 0.99
    assert np.std(parts["strings"][inner, 1]) == pytest.approx(0.5 * np.std(parts["strings"][inner, 0]), rel=0.05)


def test_sam_mode_off_keeps_other_whole(monkeypatch) -> None:
    from analysis import sam_split

    monkeypatch.setattr(sam_split, "sam_mode", lambda: "off")
    analysis = {"stems": {"other": "/x/other.ogg"}, "stem_energies": {"other": 0.6}}
    out = sam_split.apply_sam_to_analysis(analysis, track_dir=Path("."), track_id="t", tags=[])
    assert out["sam_status"] == "off" and out["stems"] == {"other": "/x/other.ogg"}
