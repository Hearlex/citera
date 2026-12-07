"""Phase 4 – YouTube stream sources."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from backend.config import ServerConfig
from backend.db import Database
from backend.main import create_app
from backend.youtube import YouTubeError, parse_youtube_url

HEADERS = {"X-Citera-Code": "KOCSMA-42"}
VID = "dQw4w9WgXcQ"


@pytest.mark.parametrize(
    ("url", "start"),
    [
        (f"https://www.youtube.com/watch?v={VID}", 0),
        (f"https://www.youtube.com/watch?v={VID}&t=1m30s", 90),
        (f"youtu.be/{VID}?t=42", 42),
        (f"https://music.youtube.com/watch?v={VID}&list=RD", 0),
        (f"https://www.youtube.com/shorts/{VID}", 0),
        (f"https://www.youtube.com/embed/{VID}?start=15", 15),
        (VID, 0),
    ],
)
def test_parse_youtube_url(url: str, start: int) -> None:
    ref = parse_youtube_url(url)
    assert ref.video_id == VID and ref.start_sec == start


@pytest.mark.parametrize("url", ["", "https://vimeo.com/123", "https://www.youtube.com/playlist?list=PL123", "https://youtu.be/short"])
def test_parse_youtube_url_rejects(url: str) -> None:
    with pytest.raises(YouTubeError):
        parse_youtube_url(url)


def _app(tmp_path: Path):
    db = Database(db_path=tmp_path / "citera.db", library_dir=tmp_path / "library")
    cfg = ServerConfig(https_enabled=False, default_session_code="KOCSMA-42", enable_auto_analysis=False)
    return db, create_app(db=db, config=cfg)


def test_add_youtube_source_and_play_on_deck(tmp_path: Path) -> None:
    db, app = _app(tmp_path)
    meta = {"title": "Tavern Ambience 10h", "author": "Someone", "thumbnail_url": ""}
    with TestClient(app) as client, patch("backend.youtube.fetch_oembed", return_value=meta):
        res = client.post(
            "/api/library/youtube",
            headers=HEADERS,
            json={"url": f"https://youtu.be/{VID}?t=10", "kind": "ambience", "tags": ["kocsma"]},
        )
        assert res.status_code == 200, res.text
        track = res.json()["track"]
        assert track["source"] == "youtube" and track["youtube_id"] == VID and track["start_sec"] == 10
        assert track["title"] == "Tavern Ambience 10h"
        assert "youtube" in track["tags"] and "kocsma" in track["tags"]

        dup = client.post("/api/library/youtube", headers=HEADERS, json={"url": f"https://youtu.be/{VID}?t=10", "kind": "ambience"})
        assert dup.json()["duplicate"] is True

        # no AI analysis for stream sources
        res = client.post(f"/api/tracks/{track['id']}/analyze", headers=HEADERS)
        assert res.status_code == 400 and "YouTube" in res.json()["detail"]

        with client.websocket_connect("/ws?code=KOCSMA-42&role=controller") as ctrl, client.websocket_connect(
            "/ws?code=KOCSMA-42&role=speaker&name=TV"
        ) as spk:
            ctrl.send_json({"type": "load_track", "target": "now", "track_id": track["id"]})
            state = None
            while True:
                msg = ctrl.receive_json()
                if msg.get("type") == "state" and msg["state"]["now_deck"]["ambience"]:
                    state = msg["state"]
                    break
            amb = state["now_deck"]["ambience"][0]
            assert amb["source"] == "youtube" and amb["youtube_id"] == VID and amb["start_sec"] == 10
            assert "adaptive" not in amb

            # a speaker reports the duration it learned from the player
            spk.send_json({"type": "track_meta", "track_id": track["id"], "duration_ms": 36_000_000})
            while True:
                msg = ctrl.receive_json()
                if msg.get("type") == "state" and msg["state"]["now_deck"]["ambience"][0]["duration_ms"] == 36_000_000:
                    break
        assert db.get_track(track["id"])["duration_ms"] == 36_000_000


def test_youtube_music_keeps_timeline_across_scene_transition(tmp_path: Path) -> None:
    db, app = _app(tmp_path)
    with TestClient(app) as client, patch("backend.youtube.fetch_oembed", return_value={"title": "Theme"}):
        tid = client.post("/api/library/youtube", headers=HEADERS, json={"url": VID, "kind": "music"}).json()["track"]["id"]
        with client.websocket_connect("/ws?code=KOCSMA-42&role=controller") as ws:

            def until(pred):
                while True:
                    msg = ws.receive_json()
                    if msg.get("type") == "state" and pred(msg["state"]):
                        return msg["state"]

            ws.send_json({"type": "load_track", "target": "now", "track_id": tid})
            s1 = until(lambda s: s["now_deck"]["music"] is not None)
            ws.send_json({"type": "load_track", "target": "next", "track_id": tid, "volume": 0.4})
            until(lambda s: s["next_deck"]["music"] is not None)
            ws.send_json({"type": "transition_to_now", "mode": "fade", "fade_ms": 2000})
            s2 = until(lambda s: s["now_deck"]["music"] and s["now_deck"]["music"]["volume"] == 0.4)
            assert s2["now_deck"]["music"]["started_server_ms"] == s1["now_deck"]["music"]["started_server_ms"]


def test_add_youtube_rejections(tmp_path: Path) -> None:
    _, app = _app(tmp_path)
    with TestClient(app) as client:
        assert client.post("/api/library/youtube", headers=HEADERS, json={"url": "https://vimeo.com/1"}).status_code == 400
        assert client.post("/api/library/youtube", headers=HEADERS, json={"url": VID, "kind": "sfx"}).status_code == 400
        with patch("backend.youtube.fetch_oembed", side_effect=YouTubeError("A videó tulajdonosa nem engedi a beágyazást")):
            res = client.post("/api/library/youtube", headers=HEADERS, json={"url": VID})
            assert res.status_code == 400 and "beágyazást" in res.json()["detail"]
        # offline: still added, with a warning and a fallback title
        with patch("backend.youtube.fetch_oembed", side_effect=OSError("no network")):
            res = client.post("/api/library/youtube", headers=HEADERS, json={"url": VID})
            assert res.status_code == 200 and res.json()["warning"]
            assert res.json()["track"]["title"] == f"YouTube {VID}"
