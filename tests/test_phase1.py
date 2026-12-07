"""Comprehensive end-to-end tests for Citera Phase 1."""

from __future__ import annotations

import json
import math
import struct
import wave
from pathlib import Path

from fastapi.testclient import TestClient

from backend.certs import ensure_self_signed_cert
from backend.config import ServerConfig
from backend.db import Database
from backend.main import create_app
from tests.demo_pack import generate_demo_pack


def _make_wav_bytes(freq: float = 440.0, duration_s: float = 0.4) -> bytes:
    sr = 44100
    n = int(sr * duration_s)
    buf = bytearray()
    for i in range(n):
        val = int(0.4 * 32767 * math.sin(2 * math.pi * freq * (i / sr)))
        buf.extend(struct.pack("<hh", val, val))
    import io

    out = io.BytesIO()
    with wave.open(out, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(bytes(buf))
    return out.getvalue()


def test_self_signed_cert_generation(tmp_path: Path) -> None:
    cert_file, key_file = ensure_self_signed_cert(
        tmp_path / "cert.pem",
        tmp_path / "key.pem",
        extra_hosts=["citera.duckdns.org", "203.0.113.10"],
    )
    assert cert_file.exists() and cert_file.stat().st_size > 200
    assert key_file.exists() and key_file.stat().st_size > 200


def test_auth_library_upload_and_demo_pack(tmp_path: Path) -> None:
    db = Database(db_path=tmp_path / "citera.db", library_dir=tmp_path / "library")
    cfg = ServerConfig(https_enabled=False, default_session_code="KOCSMA-42")
    app = create_app(db=db, config=cfg)

    with TestClient(app) as client:
        # Unauthorized check
        r = client.get("/api/library")
        assert r.status_code == 401

        r_bad = client.get("/api/auth/verify?code=ROSSZ")
        assert r_bad.status_code == 401

        # Case-insensitive session code check
        r_ok = client.get("/api/auth/verify?code=kocsma-42")
        assert r_ok.status_code == 200
        assert r_ok.json()["session_code"] == "KOCSMA-42"

        headers = {"X-Citera-Code": "KOCSMA-42"}

        # Multi-file SFX upload (2 variants -> 1 effect group)
        wav1 = _make_wav_bytes(440.0, 0.35)
        wav2 = _make_wav_bytes(550.0, 0.35)
        up_res = client.post(
            "/api/library/upload",
            headers=headers,
            files=[
                ("files", ("hit1.wav", wav1, "audio/wav")),
                ("files", ("hit2.wav", wav2, "audio/wav")),
            ],
            data={
                "kind": "sfx",
                "title": "Ütés",
                "tags": "harc, teszt",
                "category": "Harc",
                "hotkey": "9",
                "duck_enabled": "true",
            },
        )
        assert up_res.status_code == 200
        up_body = up_res.json()
        assert len(up_body["tracks"]) == 2
        assert up_body["effect_group"]["title"] == "Ütés"
        assert len(up_body["effect_group"]["variant_track_ids"]) == 2

        # Verify OGG + sidecars on disk
        tid = up_body["tracks"][0]["id"]
        track_dir = tmp_path / "library" / tid
        assert (track_dir / "audio.ogg").exists()
        assert (track_dir / "tags.json").exists()
        assert (track_dir / "analysis.json").exists()
        analysis_data = json.loads((track_dir / "analysis.json").read_text(encoding="utf-8"))
        assert analysis_data["status"] == "none"

        # Audio file is downloadable
        audio_res = client.get(up_body["tracks"][0]["audio_url"])
        assert audio_res.status_code == 200
        assert len(audio_res.content) > 100

        # Sample library (test fixture)
        demo_body = generate_demo_pack(db)
        assert demo_body["created_tracks"] >= 10
        assert demo_body["created_effects"] >= 8
        assert demo_body["created_scenes"] == 5

        lib_res = client.get("/api/library", headers=headers)
        assert lib_res.status_code == 200
        lib = lib_res.json()
        assert any(s["name"] == "Kocsma éjjel" for s in lib["scenes"])
        sword_group = next(g for g in lib["effect_groups"] if g["title"] == "Kardcsapás")
        assert len(sword_group["variant_track_ids"]) == 3

        # QR SVG endpoint
        qr_res = client.get("/api/qr?url=https://example.com:8443/speaker?code=KOCSMA-42", headers=headers)
        assert qr_res.status_code == 200
        assert "<svg" in qr_res.text

        # Folder import with deduplication
        imp_dir = tmp_path / "import_src" / "ambience"
        imp_dir.mkdir(parents=True)
        (imp_dir / "szel_teszt.wav").write_bytes(_make_wav_bytes(220.0, 0.3))
        imp1 = client.post(
            "/api/library/import",
            headers=headers,
            json={"folder_path": str(tmp_path / "import_src"), "default_kind": "music"},
        )
        assert imp1.status_code == 200
        assert imp1.json()["imported_count"] == 1
        assert imp1.json()["tracks"][0]["kind"] == "ambience"

        imp2 = client.post(
            "/api/library/import",
            headers=headers,
            json={"folder_path": str(tmp_path / "import_src"), "default_kind": "music"},
        )
        assert imp2.json()["imported_count"] == 0
        assert imp2.json()["skipped_count"] == 1

    db.close()


def test_websocket_multi_controller_and_speaker_sync(tmp_path: Path) -> None:
    db = Database(db_path=tmp_path / "citera.db", library_dir=tmp_path / "library")
    cfg = ServerConfig(https_enabled=False, default_session_code="KOCSMA-42")
    app = create_app(db=db, config=cfg)

    with TestClient(app) as client:
        headers = {"X-Citera-Code": "KOCSMA-42"}
        generate_demo_pack(db)
        lib = client.get("/api/library", headers=headers).json()
        tavern_scene = next(s for s in lib["scenes"] if s["name"] == "Kocsma éjjel")
        sword_group = next(g for g in lib["effect_groups"] if g["title"] == "Kardcsapás")
        drums_group = next(g for g in lib["effect_groups"] if g["title"] == "Harci dobok")

        # Invalid WS code rejected
        try:
            with client.websocket_connect("/ws?role=speaker&code=BAD") as bad_ws:
                bad_ws.receive_json()
                assert False, "Expected rejection for invalid code"
        except Exception:
            pass

        with (
            client.websocket_connect("/ws?role=controller&code=KOCSMA-42") as ctrl1,
            client.websocket_connect("/ws?role=controller&code=KOCSMA-42") as ctrl2,
            client.websocket_connect("/ws?role=speaker&code=KOCSMA-42&name=Nappali") as spk1,
            client.websocket_connect("/ws?role=speaker&code=KOCSMA-42&name=TV") as spk2,
        ):
            w1 = ctrl1.receive_json()
            assert w1["type"] == "welcome"
            assert ctrl2.receive_json()["type"] == "welcome"
            assert spk1.receive_json()["type"] == "welcome"
            assert spk2.receive_json()["type"] == "welcome"

            # Clock ping/pong on speaker 1
            spk1.send_json({"type": "clock_ping", "seq": 1, "client_send_ms": 123456})
            pong = None
            for _ in range(10):
                msg = spk1.receive_json()
                if msg["type"] == "clock_pong":
                    pong = msg
                    break
            assert pong is not None
            assert pong["seq"] == 1
            assert pong["server_ms"] > 0

            # Controller 1 loads scene to Next deck
            ctrl1.send_json({"type": "load_scene", "target": "next", "scene_id": tavern_scene["id"]})

            def wait_for_state(ws_conn, predicate):
                for _ in range(15):
                    m = ws_conn.receive_json()
                    if m.get("type") == "state" and predicate(m["state"]):
                        return m["state"]
                raise AssertionError("Expected state predicate was not satisfied")

            st_c2 = wait_for_state(ctrl2, lambda s: s["next_deck"]["scene_name"] == "Kocsma éjjel")
            assert st_c2["controllers_count"] == 2
            assert len(st_c2["speakers"]) == 2
            assert len(st_c2["next_deck"]["ambience"]) == 3

            # Transition Next -> Now ("Élesbe")
            ctrl1.send_json({"type": "transition_to_now", "mode": "fade", "fade_ms": 4000})
            st_now = wait_for_state(
                ctrl2,
                lambda s: s["now_deck"]["scene_name"] == "Kocsma éjjel" and s["next_deck"]["scene_name"] == "",
            )
            assert st_now["now_deck"]["music"]["title"] == "Kocsmazene"
            assert len(st_now["now_deck"]["ambience"]) == 3
            assert len(st_now["now_deck"]["loop_effects"]) == 1

            # Trigger multi-variant SFX twice -> no immediate repeat
            ctrl1.send_json({"type": "trigger_sfx", "group_id": sword_group["id"], "loop": False})
            st_sfx1 = wait_for_state(ctrl2, lambda s: len(s["active_sfx"]) >= 1)
            v1 = st_sfx1["active_sfx"][-1]["variant_index"]

            ctrl1.send_json({"type": "trigger_sfx", "group_id": sword_group["id"], "loop": False})
            st_sfx2 = wait_for_state(ctrl2, lambda s: len(s["active_sfx"]) >= 2)
            v2 = st_sfx2["active_sfx"][-1]["variant_index"]
            assert v1 != v2

            # Toggle loop effect on/off
            ctrl1.send_json({"type": "trigger_sfx", "group_id": drums_group["id"], "loop": True})
            st_loop_on = wait_for_state(
                ctrl2,
                lambda s: any(x["group_id"] == drums_group["id"] and x["loop"] for x in s["active_sfx"]),
            )
            assert st_loop_on is not None

            ctrl1.send_json({"type": "trigger_sfx", "group_id": drums_group["id"], "loop": True})
            wait_for_state(
                ctrl2,
                lambda s: not any(x["group_id"] == drums_group["id"] and x["loop"] for x in s["active_sfx"]),
            )

            # Narration ducking toggle
            ctrl1.send_json({"type": "update_ducking", "narration_active": True})
            wait_for_state(ctrl2, lambda s: s["ducking"]["narration_active"] is True)

            # Stop all SFX
            ctrl1.send_json({"type": "stop_sfx", "all": True})
            wait_for_state(ctrl2, lambda s: len(s["active_sfx"]) == 0)

    db.close()
