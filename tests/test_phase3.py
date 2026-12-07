"""Phase 3 – adaptive music: timeline determinism, jumps on bar lines, endings, WS commands."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from analysis.models import AnalysisResult, save_analysis_json
from analysis.sam_split import apply_sam_to_analysis, should_run_sam
from backend import adaptive as adp
from backend.config import ServerConfig
from backend.db import Database
from backend.main import create_app
from tests.test_phase2 import _make_wav_bytes

BASE = Path(__file__).resolve().parent.parent

SECTIONS = [
    {"id": "intro", "label": "Intro", "start": 0.0, "end": 8.0, "loopable": False},
    {"id": "verse", "label": "Verse", "start": 8.0, "end": 24.0, "loopable": True},
    {"id": "chorus", "label": "Refrén", "start": 24.0, "end": 40.0, "loopable": True},
    {"id": "outro", "label": "Outro", "start": 40.0, "end": 48.0, "loopable": False},
]
BPM = 120.0  # bar = 2 s
DOWNBEATS = [float(x) for x in range(0, 48, 2)]


def _analysis() -> dict:
    return {
        "status": "ready",
        "bpm": BPM,
        "downbeats": DOWNBEATS,
        "sections": SECTIONS,
        "stems": {"drums": "/d.ogg", "bass": "/b.ogg", "vocals": "/v.ogg", "other": "/o.ogg"},
        "stem_energies": {"drums": 0.3, "bass": 0.2, "vocals": 0.3, "other": 0.2},
        "valence": 0.5,
        "arousal": 0.5,
    }


def _ad(start_ms: int = 0) -> dict:
    return adp.build_adaptive(analysis=_analysis(), duration_ms=48000, start_ms=start_ms)


def test_build_and_locate_linear_and_wrap() -> None:
    ad = _ad()
    ad["rate"] = 1.0
    ad["epochs"][0]["rate"] = 1.0
    assert ad["enabled"] and ad["order"] == ["intro", "verse", "chorus", "outro"]
    assert ad["selected_section_id"] == "chorus"
    assert ad["lead_stem"] == "vocals"
    loc = adp.locate(ad, 30_000)
    assert loc["section_id"] == "chorus" and abs(loc["pos"] - 30.0) < 1e-6
    # wraps back to the intro after the outro
    loc = adp.locate(ad, 50_000)
    assert loc["section_id"] == "intro" and abs(loc["pos"] - 2.0) < 1e-6


def test_custom_order_loops_only_chosen_sections() -> None:
    ad = _ad()
    ad["rate"] = 1.0
    ad["order"] = ["verse", "chorus"]
    adp.restart_timeline(ad, 0)
    # verse (16 s) + chorus (16 s) = 32 s cycle
    assert adp.locate(ad, 33_000)["section_id"] == "verse"
    assert adp.locate(ad, 20_000)["section_id"] == "chorus"


def test_section_loop_repeats_until_switched_off() -> None:
    ad = _ad()
    ad["rate"] = 1.0
    adp.restart_timeline(ad, 0)
    verse = next(s for s in ad["sections"] if s["id"] == "verse")
    length_ms = (verse["end"] - verse["start"]) * 1000
    ad["loop_section_id"] = "verse"
    adp.rebase_continuous(ad, 1_000, now=900)
    assert ad["epochs"][-1]["loop"] == "verse"
    t_in_verse = verse["start"] * 1000 + 500
    # many verse-lengths later we are still inside the verse
    for k in range(1, 4):
        assert adp.locate(ad, t_in_verse + k * length_ms)["section_id"] == "verse"
    # switched off: the past keeps its loop, the future continues the normal order
    off_at = t_in_verse + 3 * length_ms
    ad["loop_section_id"] = None
    adp.rebase_continuous(ad, off_at, now=off_at - 100)
    assert ad["epochs"][-2]["loop"] == "verse" and ad["epochs"][-1]["loop"] is None
    assert adp.locate(ad, off_at + length_ms)["section_id"] != "verse"


def test_jump_lands_on_next_downbeat_and_history_is_preserved() -> None:
    ad = _ad()
    ad["rate"] = 1.0
    adp.restart_timeline(ad, 0)
    before = adp.locate(ad, 9_500)
    at = adp.jump_to_section(ad, "chorus", now=9_000, lead_ms=140)
    # next downbeat after 9.14 s is 10 s
    assert at == 10_000
    assert adp.locate(ad, 9_500) == before  # the past is not rewritten
    after = adp.locate(ad, 10_500)
    assert after["section_id"] == "chorus" and abs(after["pos"] - 24.5) < 1e-6


def test_tempo_rebase_is_continuous() -> None:
    ad = _ad()
    ad["rate"] = 1.0
    adp.restart_timeline(ad, 0)
    pos_before = adp.locate(ad, 5_140)["pos"]
    ad["rate"] = 1.05
    adp.rebase_continuous(ad, 5_140, now=5_000)
    assert abs(adp.locate(ad, 5_140)["pos"] - pos_before) < 1e-6
    assert abs(adp.locate(ad, 6_140)["pos"] - (pos_before + 1.05)) < 1e-6


def test_musical_and_abrupt_endings() -> None:
    ad = _ad()
    ad["rate"] = 1.0
    adp.restart_timeline(ad, 0)
    end = adp.plan_musical_ending(ad, now=12_300, lead_ms=140)
    assert end["at_ms"] == 14_000  # next bar line
    assert end["stop_at_ms"] == 14_000 + 8_000  # whole outro
    assert adp.locate(ad, end["at_ms"] + 1)["section_id"] == "outro"
    assert adp.locate(ad, end["stop_at_ms"] + 10)["ended"]

    ad2 = _ad()
    ad2["rate"] = 1.0
    adp.restart_timeline(ad2, 0)
    end2 = adp.plan_abrupt_ending(ad2, now=3_000, lead_ms=140)
    assert end2["at_ms"] == 4_000
    assert end2["stop_at_ms"] - end2["at_ms"] == 4_000  # last 2 bars


def test_mood_to_rate_mapping() -> None:
    # tempo is the manual slider only; energy can push it only if the mapping says so
    assert adp.compute_rate({"energy": 0}, 1.0) == 1.0
    assert adp.compute_rate({"energy": 1}, 1.0) == 1.0
    assert adp.compute_rate({"energy": 0.5}, 1.2) == 1.2
    assert adp.compute_rate({"energy": 1}, 1.0, {"energy": {"tempo_factor": [1.0, 1.05]}}) == 1.05


def test_mood_normalization_converts_old_sliders() -> None:
    new = adp.normalize_mood({"intensity": 1.0, "size": 1.0, "tension": 0.0, "emotion": 0.0})
    assert set(new) == {"energy", "space", "color", "focus"}
    assert new["energy"] == 0.7
    assert adp.normalize_mood({"energy": 2, "space": -1}) == {"energy": 1.0, "space": 0.0, "color": 0.5, "focus": 0.5}


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_typescript_sequencer_matches_python(tmp_path: Path) -> None:
    ad = _ad()
    ad["rate"] = 1.0
    adp.restart_timeline(ad, 0)
    ad["order"] = ["chorus", "verse"]
    adp.rebase_continuous(ad, 5_000, now=4_900)
    ad["rate"] = 0.95
    adp.rebase_continuous(ad, 13_000, now=12_900)
    ad["loop_section_id"] = "chorus"  # right-click loop: chorus repeats until switched off
    adp.rebase_continuous(ad, 16_000, now=15_900)
    adp.jump_to_section(ad, "outro", now=60_000, lead_ms=140)
    times = list(range(0, 120_000, 777))
    expected = [adp.locate(ad, t) for t in times]

    esbuild = BASE / "web" / "node_modules" / ".bin" / ("esbuild.cmd" if shutil.os.name == "nt" else "esbuild")
    if not esbuild.exists():
        pytest.skip("esbuild not available")
    bundle = tmp_path / "seq.mjs"
    subprocess.run(
        [str(esbuild), str(BASE / "web" / "src" / "audio" / "sequencer.ts"), "--bundle", "--format=esm", f"--outfile={bundle}"],
        check=True,
        capture_output=True,
    )
    runner = tmp_path / "run.mjs"
    runner.write_text(
        "import { locate } from './seq.mjs';\n"
        f"const ad = {json.dumps(ad)};\n"
        f"const times = {json.dumps(times)};\n"
        "console.log(JSON.stringify(times.map((t) => locate(ad, t))));\n",
        encoding="utf-8",
    )
    out = subprocess.run(["node", str(runner)], check=True, capture_output=True, text=True).stdout
    got = json.loads(out)
    for exp, res in zip(expected, got):
        assert res["sectionId"] == exp["section_id"]
        assert abs(res["pos"] - exp["pos"]) < 1e-6
        assert res["ended"] == exp["ended"]


def test_ws_adaptive_commands(tmp_path: Path) -> None:
    db = Database(db_path=tmp_path / "citera.db", library_dir=tmp_path / "library")
    cfg = ServerConfig(https_enabled=False, default_session_code="KOCSMA-42", enable_auto_analysis=False)
    app = create_app(db=db, config=cfg)
    with TestClient(app) as client:
        headers = {"X-Citera-Code": "KOCSMA-42"}
        up = client.post(
            "/api/library/upload",
            headers=headers,
            files=[("files", ("song.wav", _make_wav_bytes(220.0, 2.0), "audio/wav"))],
            data={"kind": "music", "title": "Adaptív dal", "auto_analyze": "false"},
        )
        tid = up.json()["tracks"][0]["id"]
        seeded = AnalysisResult(status="ready", step="done", progress=100, duration_ms=48000, **{
            k: v for k, v in _analysis().items() if k != "status"
        })
        save_analysis_json(tmp_path / "library" / tid, seeded.to_dict())
        db.set_track_analysis_state(tid, status="ready", step="done", progress=100)

        with client.websocket_connect("/ws?code=KOCSMA-42&role=controller") as ws:
            assert ws.receive_json()["type"] == "welcome"
            assert ws.receive_json()["type"] == "state"  # broadcast after registration

            def send_and_state(payload: dict) -> dict:
                ws.send_json(payload)
                while True:
                    msg = ws.receive_json()
                    if msg.get("type") == "state":
                        return msg["state"]

            state = send_and_state({"type": "load_track", "target": "now", "track_id": tid})
            ad = state["now_deck"]["music"]["adaptive"]
            assert ad["enabled"] and len(ad["epochs"]) == 1

            state = send_and_state({"type": "adaptive_mood", "target": "now", "energy": 1.0, "color": 0.2, "tempo": 1.1})
            ad = state["now_deck"]["music"]["adaptive"]
            assert ad["rate"] == 1.1 and len(ad["epochs"]) == 2
            assert ad["mood"]["energy"] == 1.0 and ad["mood"]["color"] == 0.2

            state = send_and_state({"type": "adaptive_order", "target": "now", "order": ["chorus", "bogus", "verse"]})
            assert state["now_deck"]["music"]["adaptive"]["order"] == ["chorus", "verse"]

            state = send_and_state({"type": "adaptive_stem", "target": "now", "stem": "drums", "muted": True})
            assert state["now_deck"]["music"]["adaptive"]["stem_mutes"]["drums"] is True

            state = send_and_state({"type": "adaptive_loop", "target": "now", "section_id": "chorus"})
            ad = state["now_deck"]["music"]["adaptive"]
            assert ad["loop_section_id"] == "chorus" and ad["epochs"][-1]["loop"] == "chorus"
            state = send_and_state({"type": "adaptive_loop", "target": "now", "section_id": None})
            assert state["now_deck"]["music"]["adaptive"]["loop_section_id"] is None

            state = send_and_state({"type": "adaptive_select", "target": "now", "section_id": "verse"})
            state = send_and_state({"type": "adaptive_jump"})
            ad = state["now_deck"]["music"]["adaptive"]
            assert ad["last_jump"]["section_id"] == "verse"
            assert ad["epochs"][-1]["section_id"] == "verse"

            state = send_and_state({"type": "end_music", "mode": "outro"})
            ad = state["now_deck"]["music"]["adaptive"]
            assert ad["end"]["mode"] == "outro"
            assert ad["epochs"][-1]["final"] is True
            # timeline frozen after an ending was scheduled
            ws.send_json({"type": "adaptive_mood", "target": "now", "tempo": 1.0})
            state = send_and_state({"type": "update_ducking", "music_enabled": True})
            assert state["now_deck"]["music"]["adaptive"]["rate"] == 1.1


def test_sam_is_mandatory_for_an_audible_other_stem(tmp_path: Path, monkeypatch) -> None:
    import analysis.sam_split as sam

    assert should_run_sam({"other": 0.5}, [])
    # practically silent 'other': nothing to separate, no model needed
    quiet = {"stems": {"other": "/x.ogg"}, "stem_energies": {"other": 0.01}}
    assert apply_sam_to_analysis(quiet, track_dir=tmp_path, track_id="t", tags=[])["sam_status"] == "skipped"

    def unavailable(**_kw):
        raise sam.SamUnavailable("nincs hozzáférés")

    monkeypatch.setattr(sam, "run_sam_split", unavailable)
    loud = {"stems": {"other": "/x.ogg"}, "stem_energies": {"other": 0.6}}
    with pytest.raises(sam.SamUnavailable):
        apply_sam_to_analysis(loud, track_dir=tmp_path, track_id="t", tags=[])


def test_split_other_reconstructs_and_separates() -> None:
    import numpy as np

    from analysis.split_other import _rms, split_other_audio

    sr = 22050
    t = np.arange(sr * 3) / sr
    drone = 0.3 * np.sin(2 * np.pi * 80 * t)  # sustained low
    pad = 0.2 * np.sin(2 * np.pi * 660 * t)  # sustained mid
    clicks = np.zeros_like(t)
    clicks[:: sr // 4] = 0.9  # transients
    audio = np.stack([drone + pad + clicks] * 2, axis=1).astype(np.float32)
    parts = split_other_audio(audio, sr)
    assert set(parts) == {"other_perc", "other_low", "other_mid", "other_high"}
    rec = sum(parts.values())
    assert _rms(rec - audio) / _rms(audio) < 1e-4  # parts add back up to the original
    low = _rms(parts["other_low"])
    mid = _rms(parts["other_mid"])
    assert low > _rms(parts["other_high"]) and mid > _rms(parts["other_high"])
    assert _rms(parts["other_perc"]) > 0.01


def test_role_suggestions_for_unusual_instrumentation() -> None:
    from analysis.roles import lead_from_roles, suggest_roles

    stems = {k: "" for k in ("drums", "bass", "vocals", "piano", "other_perc", "other_low", "other_mid", "other_high")}
    energies = {"drums": 0.3, "bass": 0.01, "vocals": 0.03, "piano": 0.13, "other_perc": 0.1, "other_low": 0.25, "other_mid": 0.35, "other_high": 0.03}
    roles = suggest_roles(stems, energies)
    assert roles["vocals"] == "texture"  # quiet vocals are not the lead
    assert roles["other_mid"] == "melody"  # loudest tonal part carries the tune
    assert roles["other_perc"] == "rhythm" and roles["other_low"] == "low" and roles["other_high"] == "texture"
    assert lead_from_roles(roles, energies) == "other_mid"
    roles2 = suggest_roles(stems, energies, existing={"piano": "melody", "drums": "texture"})
    assert roles2["piano"] == "melody" and roles2["drums"] == "texture"
    assert roles2["other_mid"] == "harmony"


def test_role_patch_updates_live_deck(tmp_path: Path) -> None:
    db = Database(db_path=tmp_path / "citera.db", library_dir=tmp_path / "library")
    cfg = ServerConfig(https_enabled=False, default_session_code="KOCSMA-42", enable_auto_analysis=False)
    app = create_app(db=db, config=cfg)
    with TestClient(app) as client:
        headers = {"X-Citera-Code": "KOCSMA-42"}
        up = client.post(
            "/api/library/upload",
            headers=headers,
            files=[("files", ("song.wav", _make_wav_bytes(220.0, 2.0), "audio/wav"))],
            data={"kind": "music", "title": "Szerepek", "auto_analyze": "false"},
        )
        tid = up.json()["tracks"][0]["id"]
        seeded = AnalysisResult(status="ready", step="done", progress=100, duration_ms=48000, **{
            k: v for k, v in _analysis().items() if k != "status"
        })
        save_analysis_json(tmp_path / "library" / tid, seeded.to_dict())
        db.set_track_analysis_state(tid, status="ready", step="done", progress=100)

        got = client.get(f"/api/tracks/{tid}/analysis", headers=headers).json()
        assert got["stem_roles"]["drums"] == "rhythm"

        with client.websocket_connect("/ws?code=KOCSMA-42&role=controller") as ws:
            ws.receive_json()
            ws.receive_json()
            ws.send_json({"type": "load_track", "target": "now", "track_id": tid})
            while ws.receive_json().get("type") != "state":
                pass
            res = client.patch(
                f"/api/tracks/{tid}/analysis",
                headers=headers,
                json={"stem_roles": {"drums": "texture", "other": "melody", "nope": "melody", "bass": "bogus"}},
            )
            assert res.status_code == 200
            assert res.json()["stem_roles"]["drums"] == "texture"
            assert "nope" not in res.json()["stem_roles"]
            while True:
                msg = ws.receive_json()
                if msg.get("type") == "state" and msg["state"]["now_deck"]["music"]["adaptive"]["stem_roles"].get("drums") == "texture":
                    break
