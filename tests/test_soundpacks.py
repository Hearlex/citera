"""Sound-pack folder import: layout decides the channel, citera.json adds metadata, numbered files become pad variants."""

from __future__ import annotations

import json
from pathlib import Path

from backend.db import Database
from backend.soundpacks import ensure_soundpacks_dir, import_soundpacks, variant_key
from tests.test_phase2 import _make_wav_bytes


def _wav(path: Path, freq: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_make_wav_bytes(freq, 0.2))


def test_variant_names() -> None:
    assert variant_key("footstep00") == "Footstep"
    assert variant_key("knifeSlice2") == "Knife Slice"
    assert variant_key("Sword_Swing_03") == "Sword Swing"
    assert variant_key("Door Creak (2)") == "Door Creak"
    assert variant_key("roar") == "Roar"


def test_import_soundpacks_with_metadata(tmp_path: Path) -> None:
    db = Database(db_path=tmp_path / "citera.db", library_dir=tmp_path / "library")
    root = tmp_path / "soundpacks"
    ensure_soundpacks_dir(root)
    assert (root / "README.md").exists() and (root / "effects").is_dir()

    # music with a pack-wide credit and a per-file title
    _wav(root / "music" / "MacLeod" / "Celtic_Impulse.wav", 330)
    _wav(root / "music" / "MacLeod" / "preview_clip.wav", 340)
    (root / "music" / "MacLeod" / "citera.json").write_text(
        json.dumps(
            {
                "tags": ["celtic"],
                "artist": "Kevin MacLeod",
                "credit": "Kevin MacLeod (incompetech.com), CC BY 4.0",
                "skip": ["preview_*"],
                "files": {"Celtic_Impulse.wav": {"title": "Celtic Impulse", "tags": ["battle"]}},
            }
        ),
        encoding="utf-8",
    )
    # ambience: loops by default
    _wav(root / "ambience" / "Tabletop Audio" / "Tavern_Night.wav", 220)
    # effects: numbered files -> one pad; settings from the pack and per pad
    for i, f in enumerate((400, 410, 420)):
        _wav(root / "effects" / "kenney_rpg" / f"footstep0{i}.wav", f)
    _wav(root / "effects" / "kenney_rpg" / "knifeSlice.wav", 500)
    _wav(root / "effects" / "kenney_rpg" / "knifeSlice2.wav", 510)
    (root / "effects" / "kenney_rpg" / "citera.json").write_text(
        json.dumps(
            {
                "category": "Combat",
                "credit": "Kenney (kenney.nl), CC0",
                "effects": {"Footstep": {"title": "Footsteps", "category": "Environment", "hotkey": "7", "duck": False}},
            }
        ),
        encoding="utf-8",
    )

    # a bundle dropped at the top level is not guessed as music
    _wav(root / "SomeBundle" / "whoosh.wav", 600)

    seen: list[str] = []
    res = import_soundpacks(db=db, root=root, on_track=lambda t: seen.append(t["kind"]))
    assert sorted(seen) == ["ambience", "music"] + ["sfx"] * 5  # every new track is reported as it lands
    assert len(res["errors"]) == 1 and res["errors"][0].startswith("SomeBundle: 1 file(s) skipped")
    assert res["imported_count"] == 7 and res["skipped_count"] == 0
    assert res["effect_groups_created"] == 2

    tracks = {t["title"]: t for t in db.list_tracks()}
    assert "Preview clip" not in tracks  # skipped by pattern
    song = tracks["Celtic Impulse"]
    assert song["kind"] == "music" and song["credit"].startswith("Kevin MacLeod")
    assert song["artist"] == "Kevin MacLeod" and tracks["Tavern Night"]["artist"] == ""
    assert {"celtic", "battle", "macleod"} <= set(song["tags"])
    amb = tracks["Tavern Night"]
    assert amb["kind"] == "ambience" and amb["loopable"] is True and "tabletop audio" in amb["tags"]

    groups = {g["title"]: g for g in db.list_effect_groups()}
    steps = groups["Footsteps"]
    assert steps["category"] == "Environment" and steps["hotkey"] == "7" and steps["duck_enabled"] is False
    assert len(steps["variant_track_ids"]) == 3
    knife = groups["Knife Slice"]
    assert knife["category"] == "Combat" and len(knife["variant_track_ids"]) == 2
    assert all(db.get_track(t)["kind"] == "sfx" for t in knife["variant_track_ids"])

    # running it again changes nothing; a new variant joins the existing pad
    _wav(root / "effects" / "kenney_rpg" / "footstep03.wav", 430)
    again = import_soundpacks(db=db, root=root)
    assert again["imported_count"] == 1 and again["skipped_count"] == 7
    assert again["effect_groups_created"] == 0 and again["effect_groups_updated"] == 1
    assert len(db.list_effect_groups()) == 2
    assert len({g["title"]: g for g in db.list_effect_groups()}["Footsteps"]["variant_track_ids"]) == 4


def test_broken_metadata_is_reported_not_fatal(tmp_path: Path) -> None:
    db = Database(db_path=tmp_path / "citera.db", library_dir=tmp_path / "library")
    root = tmp_path / "packs"
    _wav(root / "ambience" / "rain.wav", 200)
    (root / "ambience" / "citera.json").write_text("{ not json", encoding="utf-8")
    res = import_soundpacks(db=db, root=root)
    assert res["imported_count"] == 1 and len(res["errors"]) == 1
