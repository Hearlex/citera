"""Phase 5 – playlists: library CRUD, scenes with a playlist, auto-advance at the song's end."""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi.testclient import TestClient

from analysis.models import AnalysisResult, save_analysis_json
from backend import adaptive as adp
from backend import ws as ws_mod
from backend.config import ServerConfig
from backend.db import Database
from backend.main import create_app
from backend.ws import StateManager
from tests.test_phase2 import _make_wav_bytes
from tests.test_phase3 import _analysis

HEADERS = {"X-Citera-Code": "KOCSMA-42"}


def _seed(db: Database, tmp_path: Path, title: str, analysed: bool = True) -> str:
    tid = db.create_track(
        kind="music", title=title, original_filename=f"{title}.wav", original_path="", ogg_path="", duration_ms=48000
    )["id"]
    if analysed:
        seeded = AnalysisResult(status="ready", step="done", progress=100, duration_ms=48000, **{
            k: v for k, v in _analysis().items() if k != "status"
        })
        save_analysis_json(tmp_path / "library" / tid, seeded.to_dict())
        db.set_track_analysis_state(tid, status="ready", step="done", progress=100)
    return tid


def test_pass_end_follows_order_and_loop() -> None:
    ad = adp.build_adaptive(analysis=_analysis(), duration_ms=48000, start_ms=0)
    ad["rate"] = 1.0
    adp.restart_timeline(ad, 0)
    assert adp.pass_end_ms(ad, 10_000) == 48_000  # whole song once
    ad["rate"] = 2.0
    adp.rebase_continuous(ad, 10_000, now=10_000)
    assert adp.pass_end_ms(ad, 10_000) == 10_000 + 38_000 / 2
    ad["loop_section_id"] = "verse"
    assert adp.pass_end_ms(ad, 12_000) is None  # a looped section never ends


def test_playlist_crud_and_track_deletion(tmp_path: Path) -> None:
    db = Database(db_path=tmp_path / "citera.db", library_dir=tmp_path / "library")
    a, b = _seed(db, tmp_path, "A"), _seed(db, tmp_path, "B")
    pl = db.create_playlist(name="Kocsma este", track_ids=[a, b])
    assert db.get_playlist(pl["id"])["track_ids"] == [a, b]
    db.update_playlist(pl["id"], name="Kocsma éjjel", track_ids=[b, a])
    assert db.get_playlist(pl["id"])["name"] == "Kocsma éjjel"
    db.delete_track(a)
    assert db.get_playlist(pl["id"])["track_ids"] == [b]
    assert db.delete_playlist(pl["id"]) and db.list_playlists() == []


def test_playlist_api_and_scene_flow(tmp_path: Path) -> None:
    db = Database(db_path=tmp_path / "citera.db", library_dir=tmp_path / "library")
    cfg = ServerConfig(https_enabled=False, default_session_code="KOCSMA-42", enable_auto_analysis=False)
    app = create_app(db=db, config=cfg)
    with TestClient(app) as client:
        ids = []
        for i in range(2):
            up = client.post(
                "/api/library/upload",
                headers=HEADERS,
                files=[("files", (f"s{i}.wav", _make_wav_bytes(220.0 + i * 50, 2.0), "audio/wav"))],
                data={"kind": "music", "title": f"Dal {i}", "auto_analyze": "false"},
            )
            ids.append(up.json()["tracks"][0]["id"])
        created = client.post("/api/playlists", headers=HEADERS, json={"name": "Utazás", "track_ids": ids + ["bogus"]}).json()
        assert created["track_ids"] == ids  # unknown ids are dropped
        assert client.get("/api/library", headers=HEADERS).json()["playlists"][0]["id"] == created["id"]
        scene = client.post(
            "/api/scenes", headers=HEADERS, json={"name": "Úton", "music": {"playlist_id": created["id"], "volume": 0.7}}
        ).json()

        with client.websocket_connect("/ws?code=KOCSMA-42&role=controller") as sock:
            assert sock.receive_json()["type"] == "welcome"
            sock.receive_json()

            def send(payload: dict) -> dict:
                sock.send_json(payload)
                while True:
                    msg = sock.receive_json()
                    if msg.get("type") == "state":
                        return msg["state"]

            st = send({"type": "load_scene", "target": "next", "scene_id": scene["id"]})
            assert st["next_deck"]["playlist"]["track_ids"] == ids
            assert st["next_deck"]["music"]["track_id"] == ids[0] and st["next_deck"]["music"]["volume"] == 0.7
            st = send({"type": "transition_to_now"})
            assert st["now_deck"]["playlist"]["index"] == 0 and st["next_deck"]["playlist"] is None
            st = send({"type": "playlist_step", "delta": 1})
            assert st["now_deck"]["playlist"]["index"] == 1 and st["now_deck"]["music"]["track_id"] == ids[1]
            st = send({"type": "playlist_step", "delta": 1})  # wraps to the start
            assert st["now_deck"]["playlist"]["index"] == 0
            st = send({"type": "playlist_set_tracks", "track_ids": [ids[1], ids[0]]})
            assert st["now_deck"]["playlist"]["track_ids"] == [ids[1], ids[0]]
            assert st["now_deck"]["playlist"]["index"] == 1  # the playing song keeps playing
            st = send({"type": "load_track", "target": "now", "track_id": ids[1]})
            assert st["now_deck"]["playlist"] is None  # a single song replaces the list


def test_song_end_moves_to_next_song_with_mood(tmp_path: Path, monkeypatch) -> None:
    db = Database(db_path=tmp_path / "citera.db", library_dir=tmp_path / "library")
    a, b = _seed(db, tmp_path, "A"), _seed(db, tmp_path, "B")
    sm = StateManager(db)
    clock = {"t": 1_000_000}
    monkeypatch.setattr(ws_mod, "now_ms", lambda: clock["t"])
    pl = db.create_playlist(name="Kör", track_ids=[a, b])
    assert sm._load_playlist(sm.now_deck, pl, 0, volume=0.8, fade_ms=0)
    music = sm.now_deck["music"]
    music["adaptive"]["mood"]["color"] = 0.3
    start = music["started_server_ms"]
    xfade = sm._playlist_crossfade_ms()

    async def no_broadcast() -> None:
        return None

    monkeypatch.setattr(sm, "broadcast_state", no_broadcast)
    clock["t"] = start + 48_000 - xfade - 500
    asyncio.run(sm.playlist_tick())
    assert sm.now_deck["music"]["track_id"] == a  # not yet
    clock["t"] = start + 48_000 - xfade + 10
    asyncio.run(sm.playlist_tick())
    now_music = sm.now_deck["music"]
    assert now_music["track_id"] == b and sm.now_deck["playlist"]["index"] == 1
    assert now_music["adaptive"]["mood"]["color"] == 0.3  # the GM's mood carried over
    assert now_music["fade_ms"] == xfade

    # a looped section holds the song: no advance
    now_music["adaptive"]["loop_section_id"] = "verse"
    clock["t"] = now_music["started_server_ms"] + 60_000
    asyncio.run(sm.playlist_tick())
    assert sm.now_deck["music"]["track_id"] == b

    # end of the list: back to the first song
    now_music["adaptive"]["loop_section_id"] = None
    clock["t"] = now_music["started_server_ms"] + 48_000 - xfade + 10
    asyncio.run(sm.playlist_tick())
    assert sm.now_deck["music"]["track_id"] == a and sm.now_deck["playlist"]["index"] == 0


def test_single_song_playlist_just_repeats(tmp_path: Path, monkeypatch) -> None:
    db = Database(db_path=tmp_path / "citera.db", library_dir=tmp_path / "library")
    a = _seed(db, tmp_path, "A")
    sm = StateManager(db)
    sm._load_playlist(sm.now_deck, db.create_playlist(name="Egy", track_ids=[a]), 0, volume=0.8, fade_ms=0)
    assert not sm._playlist_due(sm.now_deck["music"]["started_server_ms"] + 47_999)


def _controller(sm: StateManager):
    class Conn:
        role = "controller"
        client_id = "c1"

        async def send_json(self, _msg: dict) -> None:
            return None

    async def no_broadcast() -> None:
        return None

    sm.broadcast_state = no_broadcast  # type: ignore[method-assign]
    return Conn()


def test_reordering_a_prepared_list_starts_from_the_new_top(tmp_path: Path) -> None:
    db = Database(db_path=tmp_path / "citera.db", library_dir=tmp_path / "library")
    a, b, c = (_seed(db, tmp_path, t) for t in "ABC")
    sm = StateManager(db)
    conn = _controller(sm)
    pl = db.create_playlist(name="Lista", track_ids=[a, b, c])
    assert sm._load_playlist(sm.next_deck, pl, 0, volume=0.8, fade_ms=0)
    assert sm.next_deck["music"]["track_id"] == a
    # the GM moves the first song to the end on the Next deck: the list must start with the new first song
    asyncio.run(sm.handle_message(conn, {"type": "playlist_set_tracks", "target": "next", "track_ids": [b, c, a]}))
    assert sm.next_deck["playlist"]["index"] == 0
    assert sm.next_deck["music"]["track_id"] == b


def test_a_new_song_keeps_the_faders_where_they_are(tmp_path: Path) -> None:
    db = Database(db_path=tmp_path / "citera.db", library_dir=tmp_path / "library")
    a, b = _seed(db, tmp_path, "A"), _seed(db, tmp_path, "B")
    sm = StateManager(db)
    conn = _controller(sm)
    asyncio.run(sm.handle_message(conn, {"type": "load_track", "target": "now", "track_id": a}))
    sm.now_deck["music"]["adaptive"]["mood"] = {"energy": 0.2, "space": 0.4, "color": 0.3, "focus": 0.6}
    # straight onto Most, and prepared on Következő: both start from the live fader state
    asyncio.run(sm.handle_message(conn, {"type": "load_track", "target": "next", "track_id": b}))
    assert sm.next_deck["music"]["adaptive"]["mood"]["energy"] == 0.2
    asyncio.run(sm.handle_message(conn, {"type": "load_track", "target": "now", "track_id": b}))
    assert sm.now_deck["music"]["adaptive"]["mood"] == {"energy": 0.2, "space": 0.4, "color": 0.3, "focus": 0.6}
