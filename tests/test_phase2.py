"""Tests for Citera Phase 2 analysis API, manual editing, and queue integration."""

from __future__ import annotations

import json
import math
import struct
import wave
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from analysis.models import AnalysisResult, save_analysis_json
from backend.config import ServerConfig
from backend.db import Database
from backend.main import create_app


def _make_wav_bytes(freq: float = 220.0, duration_s: float = 0.5) -> bytes:
    import io

    sr = 44100
    n = int(sr * duration_s)
    buf = bytearray()
    for i in range(n):
        val = int(0.4 * 32767 * math.sin(2 * math.pi * freq * (i / sr)))
        buf.extend(struct.pack("<hh", val, val))
    out = io.BytesIO()
    with wave.open(out, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(bytes(buf))
    return out.getvalue()


def test_analysis_api_manual_editing_and_snap(tmp_path: Path) -> None:
    db = Database(db_path=tmp_path / "citera.db", library_dir=tmp_path / "library")
    cfg = ServerConfig(https_enabled=False, default_session_code="KOCSMA-42", enable_auto_analysis=False)
    app = create_app(db=db, config=cfg)

    with TestClient(app) as client:
        headers = {"X-Citera-Code": "KOCSMA-42"}
        up = client.post(
            "/api/library/upload",
            headers=headers,
            files=[("files", ("tavern.wav", _make_wav_bytes(330.0, 4.0), "audio/wav"))],
            data={"kind": "music", "title": "Teszt dal", "tags": "kelta", "auto_analyze": "false"},
        )
        assert up.status_code == 200
        track = up.json()["tracks"][0]
        tid = track["id"]

        # Seed mock analysis result as if GPU pipeline ran
        track_dir = tmp_path / "library" / tid
        seeded = AnalysisResult(
            status="ready",
            step="done",
            progress=100,
            duration_ms=4000,
            analysis_time_sec=12.4,
            bpm=120.0,
            beats=[0.0, 0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5],
            downbeats=[0.0, 2.0],
            sections=[
                {"id": "sec_0", "label": "Intro", "raw_label": "intro", "start": 0.0, "end": 2.0, "loopable": False},
                {"id": "sec_1", "label": "Refrén", "raw_label": "chorus", "start": 2.0, "end": 4.0, "loopable": True},
            ],
            stems={"drums": f"/library/{tid}/stems/drums.ogg"},
            style_tags=["celtic"],
            mood_tags=["epic"],
            valence=0.65,
            arousal=0.72,
        )
        save_analysis_json(track_dir, seeded.to_dict())
        db.set_track_analysis_state(tid, status="ready", step="done", progress=100)

        get_res = client.get(f"/api/tracks/{tid}/analysis", headers=headers)
        assert get_res.status_code == 200
        assert get_res.json()["bpm"] == 120.0

        # Edit sections with snap_to_beats=True and update tags
        patch_res = client.patch(
            f"/api/tracks/{tid}/analysis",
            headers=headers,
            json={
                "bpm": 122.0,
                "tags": ["kelta", "Vahan"],
                "snap_to_beats": True,
                "sections": [
                    {"id": "sec_0", "label": "Bevezető", "raw_label": "intro", "start": 0.0, "end": 1.88, "loopable": True},
                    {"id": "sec_1", "label": "Fő rész", "raw_label": "chorus", "start": 1.88, "end": 4.0, "loopable": True},
                ],
            },
        )
        assert patch_res.status_code == 200
        edited = patch_res.json()
        assert edited["bpm"] == 122.0
        # 1.88 should snap to downbeat 2.0!
        assert edited["sections"][0]["end"] == 2.0
        assert edited["sections"][1]["start"] == 2.0
        assert edited["sections"][0]["label"] == "Bevezető"
        assert edited["sections"][0]["loopable"] is True

        lib = client.get("/api/library", headers=headers).json()
        updated_track = next(t for t in lib["tracks"] if t["id"] == tid)
        assert "vahan" in updated_track["tags"]

    db.close()


def test_background_analysis_queue_with_mock_pipeline(tmp_path: Path) -> None:
    db = Database(db_path=tmp_path / "citera.db", library_dir=tmp_path / "library")
    cfg = ServerConfig(https_enabled=False, default_session_code="KOCSMA-42", enable_auto_analysis=True)
    app = create_app(db=db, config=cfg)

    refined: list[str] = []

    def fake_run_track_analysis(
        *, track_id, track_dir, audio_path, duration_ms, existing_tags=None, on_progress=None, defer_sam=False
    ):
        assert defer_sam  # the queue runs SAM as a separate second phase
        if on_progress:
            on_progress("stems", 25)
            on_progress("done", 100)
        res = AnalysisResult(
            status="ready",
            step="done",
            progress=100,
            duration_ms=duration_ms,
            bpm=112.0,
            sections=[{"id": "sec_0", "label": "Verse", "raw_label": "verse", "start": 0.0, "end": 1.0, "loopable": True}],
            sam_status="pending",
        ).to_dict()
        save_analysis_json(track_dir, res)
        return {"analysis": res, "ai_tags": ["folk", "warm"], "merged_tags": list(existing_tags or []) + ["folk", "warm"]}

    def fake_refine(*, track_id, track_dir, tags, on_progress=None):
        refined.append(track_id)
        res = AnalysisResult(status="ready", step="done", progress=100, sam_status="done").to_dict()
        save_analysis_json(track_dir, res)
        return res

    with patch("backend.analyzer.run_track_analysis", side_effect=fake_run_track_analysis), patch(
        "backend.analyzer.refine_track_analysis", side_effect=fake_refine
    ), patch("analysis.sam_split.release_sam"):
        with TestClient(app) as client:
            headers = {"X-Citera-Code": "KOCSMA-42"}
            up = client.post(
                "/api/library/upload",
                headers=headers,
                files=[("files", ("song.wav", _make_wav_bytes(220.0, 0.4), "audio/wav"))],
                data={"kind": "music", "title": "Háttér teszt"},
            )
            assert up.status_code == 200
            tid = up.json()["tracks"][0]["id"]

            # Wait briefly for background worker
            import time

            for _ in range(40):
                t = db.get_track(tid)
                if t and t["analysis_status"] == "ready":
                    break
                time.sleep(0.05)

            final_track = db.get_track(tid)
            assert final_track is not None
            assert final_track["analysis_status"] == "ready"
            assert "folk" in final_track["tags"]
            for _ in range(40):  # phase 2 (SAM) follows once phase 1 is empty
                if refined:
                    break
                time.sleep(0.05)
            assert refined == [tid]
            assert db.get_track_analysis(tid)["sam_status"] == "done"

    db.close()
