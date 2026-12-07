"""SQLite persistence layer and library JSON contract synchronization."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from analysis.models import english_tags
from backend.config import DB_PATH, LIBRARY_DIR


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()



# effect categories saved by earlier (Hungarian) versions
LEGACY_CATEGORIES = {"Harc": "Combat", "Mágia": "Magic", "Környezet": "Environment", "Szörnyek": "Monsters", "Város": "Town"}

class Database:
    """Thread-safe SQLite store for Citera library, effect groups, scenes, and settings."""

    def __init__(self, db_path: Path = DB_PATH, library_dir: Path = LIBRARY_DIR) -> None:
        self.db_path = db_path
        self.library_dir = library_dir
        self._lock = threading.RLock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.library_dir.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS tracks (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    kind TEXT NOT NULL CHECK(kind IN ('music', 'ambience', 'sfx')),
                    original_filename TEXT NOT NULL DEFAULT '',
                    original_path TEXT NOT NULL DEFAULT '',
                    ogg_path TEXT NOT NULL DEFAULT '',
                    duration_ms INTEGER NOT NULL DEFAULT 0,
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    loopable INTEGER NOT NULL DEFAULT 0,
                    analysis_status TEXT NOT NULL DEFAULT 'none',
                    analysis_step TEXT NOT NULL DEFAULT '',
                    analysis_progress INTEGER NOT NULL DEFAULT 0,
                    analysis_error TEXT NOT NULL DEFAULT '',
                    source_hash TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS effect_groups (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'Combat',
                    hotkey TEXT,
                    loopable INTEGER NOT NULL DEFAULT 0,
                    duck_enabled INTEGER NOT NULL DEFAULT 1,
                    favorite INTEGER NOT NULL DEFAULT 0,
                    variant_track_ids_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS scenes (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    music_json TEXT,
                    ambience_json TEXT NOT NULL DEFAULT '[]',
                    loop_effects_json TEXT NOT NULL DEFAULT '[]',
                    default_fade_ms INTEGER NOT NULL DEFAULT 4000,
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS playlists (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    track_ids_json TEXT NOT NULL DEFAULT '[]',
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                """
            )
            existing_cols = {
                r["name"] for r in self._conn.execute("PRAGMA table_info(tracks)").fetchall()
            }
            for col_name, col_def in (
                ("analysis_step", "TEXT NOT NULL DEFAULT ''"),
                ("analysis_progress", "INTEGER NOT NULL DEFAULT 0"),
                ("analysis_error", "TEXT NOT NULL DEFAULT ''"),
                # Phase 4: stream sources (no local file, no analysis)
                ("source", "TEXT NOT NULL DEFAULT 'file'"),
                ("external_id", "TEXT NOT NULL DEFAULT ''"),
                ("start_sec", "INTEGER NOT NULL DEFAULT 0"),
                # author / licence line from a sound pack (CC BY needs it)
                ("credit", "TEXT NOT NULL DEFAULT ''"),
                ("artist", "TEXT NOT NULL DEFAULT ''"),
            ):
                if col_name not in existing_cols:
                    self._conn.execute(f"ALTER TABLE tracks ADD COLUMN {col_name} {col_def}")
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------

    def get_setting(self, key: str, default: str | None = None) -> str | None:
        with self._lock:
            row = self._conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
            self._conn.commit()

    def ensure_session_code(self, default_code: str) -> str:
        with self._lock:
            existing = self.get_setting("session_code")
            if existing:
                return existing
            self.set_setting("session_code", default_code)
            return default_code

    # ------------------------------------------------------------------
    # Library file-contract helpers (Phase 2 compatibility)
    # ------------------------------------------------------------------

    def sync_track_sidecars(self, track: dict[str, Any]) -> None:
        """Persist tags.json and analysis.json stub inside library/<id>/."""
        track_dir = self.library_dir / track["id"]
        track_dir.mkdir(parents=True, exist_ok=True)
        tags_file = track_dir / "tags.json"
        tags_file.write_text(
            json.dumps(
                {
                    "track_id": track["id"],
                    "title": track["title"],
                    "kind": track["kind"],
                    "tags": track["tags"],
                    "ai_tags": [],
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        analysis_file = track_dir / "analysis.json"
        if not analysis_file.exists():
            analysis_file.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "status": track["analysis_status"],
                        "duration_ms": track["duration_ms"],
                        "bpm": None,
                        "beats": [],
                        "downbeats": [],
                        "sections": [],
                        "stems": {},
                        "valence": None,
                        "arousal": None,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )

    # ------------------------------------------------------------------
    # Tracks
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_track(row: sqlite3.Row) -> dict[str, Any]:
        track_id = row["id"]
        ogg_rel = row["ogg_path"]
        keys = row.keys()
        return {
            "id": track_id,
            "title": row["title"],
            "kind": row["kind"],
            "original_filename": row["original_filename"],
            "original_path": row["original_path"],
            "ogg_path": ogg_rel,
            "audio_url": f"/library/{track_id}/{Path(ogg_rel).name}" if ogg_rel else "",
            "duration_ms": row["duration_ms"],
            "tags": english_tags(json.loads(row["tags_json"])),
            "loopable": bool(row["loopable"]),
            "analysis_status": row["analysis_status"],
            "analysis_step": row["analysis_step"] if "analysis_step" in keys else "",
            "analysis_progress": row["analysis_progress"] if "analysis_progress" in keys else 0,
            "analysis_error": row["analysis_error"] if "analysis_error" in keys else "",
            "source_hash": row["source_hash"],
            "credit": row["credit"] if "credit" in keys else "",
            "artist": row["artist"] if "artist" in keys else "",
            "created_at": row["created_at"],
            "source": row["source"] if "source" in keys else "file",
            "external_id": row["external_id"] if "external_id" in keys else "",
            "start_sec": row["start_sec"] if "start_sec" in keys else 0,
            **(
                {
                    "youtube_id": row["external_id"],
                    "thumbnail_url": f"https://i.ytimg.com/vi/{row['external_id']}/mqdefault.jpg",
                }
                if "source" in keys and row["source"] == "youtube"
                else {}
            ),
        }

    def set_track_analysis_state(
        self,
        track_id: str,
        *,
        status: str,
        step: str = "",
        progress: int = 0,
        error: str = "",
    ) -> dict[str, Any] | None:
        with self._lock:
            self._conn.execute(
                """
                UPDATE tracks
                SET analysis_status = ?, analysis_step = ?, analysis_progress = ?, analysis_error = ?
                WHERE id = ?
                """,
                (status, step, max(0, min(100, int(progress))), error, track_id),
            )
            self._conn.commit()
            return self.get_track(track_id)

    def get_track_analysis(self, track_id: str) -> dict[str, Any] | None:
        track = self.get_track(track_id)
        if not track:
            return None
        from analysis.models import load_analysis_json

        data = load_analysis_json(self.library_dir / track_id)
        data["status"] = track["analysis_status"]
        data["step"] = track["analysis_step"]
        data["progress"] = track["analysis_progress"]
        if track["analysis_error"]:
            data["error"] = track["analysis_error"]
        return data

    def save_track_analysis(self, track_id: str, data: dict[str, Any]) -> dict[str, Any] | None:
        track = self.get_track(track_id)
        if not track:
            return None
        from analysis.models import save_analysis_json

        save_analysis_json(self.library_dir / track_id, data)
        return data

    def list_tracks(self, kind: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if kind:
                rows = self._conn.execute(
                    "SELECT * FROM tracks WHERE kind = ? ORDER BY created_at DESC, title ASC",
                    (kind,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM tracks ORDER BY created_at DESC, title ASC"
                ).fetchall()
            return [self._row_to_track(r) for r in rows]

    def get_track(self, track_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
            return self._row_to_track(row) if row else None

    def set_track_duration(self, track_id: str, duration_ms: int) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE tracks SET duration_ms = ? WHERE id = ?",
                (max(0, int(duration_ms)), track_id),
            )
            self._conn.commit()

    def find_track_by_hash(self, source_hash: str) -> dict[str, Any] | None:
        if not source_hash:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM tracks WHERE source_hash = ? LIMIT 1",
                (source_hash,),
            ).fetchone()
            return self._row_to_track(row) if row else None

    def create_track(
        self,
        *,
        track_id: str | None = None,
        title: str,
        kind: str,
        original_filename: str,
        original_path: str,
        ogg_path: str,
        duration_ms: int,
        tags: list[str] | None = None,
        loopable: bool = False,
        source_hash: str = "",
        source: str = "file",
        external_id: str = "",
        start_sec: int = 0,
        credit: str = "",
        artist: str = "",
    ) -> dict[str, Any]:
        tid = track_id or uuid.uuid4().hex[:12]
        now = _utc_now()
        clean_tags = sorted({t.strip().lower() for t in (tags or []) if t.strip()})
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO tracks (
                    id, title, kind, original_filename, original_path,
                    ogg_path, duration_ms, tags_json, loopable, analysis_status,
                    source_hash, created_at, source, external_id, start_sec, credit, artist
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'none', ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tid,
                    title.strip() or "Untitled sound",
                    kind,
                    original_filename,
                    original_path,
                    ogg_path,
                    max(0, int(duration_ms)),
                    json.dumps(clean_tags, ensure_ascii=False),
                    1 if loopable else 0,
                    source_hash,
                    now,
                    source,
                    external_id,
                    max(0, int(start_sec)),
                    credit.strip(),
                    artist.strip(),
                ),
            )
            self._conn.commit()
            track = self.get_track(tid)
            assert track is not None
            self.sync_track_sidecars(track)
            return track

    def update_track(
        self,
        track_id: str,
        *,
        title: str | None = None,
        tags: list[str] | None = None,
        loopable: bool | None = None,
        kind: str | None = None,
        artist: str | None = None,
    ) -> dict[str, Any] | None:
        with self._lock:
            existing = self.get_track(track_id)
            if not existing:
                return None
            new_title = title.strip() if title is not None else existing["title"]
            new_tags = (
                sorted({t.strip().lower() for t in tags if t.strip()})
                if tags is not None
                else existing["tags"]
            )
            new_loop = existing["loopable"] if loopable is None else bool(loopable)
            new_kind = kind if kind in {"music", "ambience", "sfx"} else existing["kind"]
            new_artist = artist.strip() if artist is not None else existing.get("artist", "")

            self._conn.execute(
                """
                UPDATE tracks
                SET title = ?, tags_json = ?, loopable = ?, kind = ?, artist = ?
                WHERE id = ?
                """,
                (new_title, json.dumps(new_tags, ensure_ascii=False), 1 if new_loop else 0, new_kind, new_artist, track_id),
            )
            self._conn.commit()
            updated = self.get_track(track_id)
            if updated:
                self.sync_track_sidecars(updated)
            return updated

    def delete_track(self, track_id: str) -> bool:
        with self._lock:
            existing = self.get_track(track_id)
            if not existing:
                return False
            # Also remove from any effect groups' variant list
            for group in self.list_effect_groups():
                if track_id in group["variant_track_ids"]:
                    remaining = [v for v in group["variant_track_ids"] if v != track_id]
                    if remaining:
                        self.update_effect_group(group["id"], variant_track_ids=remaining)
                    else:
                        self.delete_effect_group(group["id"])

            # ... and from every playlist
            for pl in self.list_playlists():
                if track_id in pl["track_ids"]:
                    self.update_playlist(pl["id"], track_ids=[t for t in pl["track_ids"] if t != track_id])

            self._conn.execute("DELETE FROM tracks WHERE id = ?", (track_id,))
            self._conn.commit()
            return True

    # ------------------------------------------------------------------
    # Effect Groups
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_effect_group(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "title": row["title"],
            "category": LEGACY_CATEGORIES.get(row["category"], row["category"]),
            "hotkey": row["hotkey"],
            "loopable": bool(row["loopable"]),
            "duck_enabled": bool(row["duck_enabled"]),
            "favorite": bool(row["favorite"]),
            "variant_track_ids": json.loads(row["variant_track_ids_json"]),
            "created_at": row["created_at"],
        }

    def list_effect_groups(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM effect_groups ORDER BY created_at ASC, title ASC"
            ).fetchall()
            return [self._row_to_effect_group(r) for r in rows]

    def get_effect_group(self, group_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM effect_groups WHERE id = ?", (group_id,)).fetchone()
            return self._row_to_effect_group(row) if row else None

    def create_effect_group(
        self,
        *,
        group_id: str | None = None,
        title: str,
        category: str = "Combat",
        hotkey: str | None = None,
        loopable: bool = False,
        duck_enabled: bool = True,
        favorite: bool = False,
        variant_track_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        gid = group_id or uuid.uuid4().hex[:12]
        clean_hotkey = hotkey.strip() if hotkey and hotkey.strip() else None
        if clean_hotkey and len(clean_hotkey) == 1 and clean_hotkey in "0123456789":
            with self._lock:
                self._conn.execute(
                    "UPDATE effect_groups SET hotkey = NULL WHERE hotkey = ?",
                    (clean_hotkey,),
                )
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO effect_groups (
                    id, title, category, hotkey, loopable, duck_enabled,
                    favorite, variant_track_ids_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    gid,
                    title.strip() or "New effect",
                    category.strip() or "Combat",
                    clean_hotkey,
                    1 if loopable else 0,
                    1 if duck_enabled else 0,
                    1 if favorite else 0,
                    json.dumps(variant_track_ids or []),
                    _utc_now(),
                ),
            )
            self._conn.commit()
            group = self.get_effect_group(gid)
            assert group is not None
            return group

    def update_effect_group(
        self,
        group_id: str,
        *,
        title: str | None = None,
        category: str | None = None,
        hotkey: str | None = "__UNSET__",
        loopable: bool | None = None,
        duck_enabled: bool | None = None,
        favorite: bool | None = None,
        variant_track_ids: list[str] | None = None,
    ) -> dict[str, Any] | None:
        with self._lock:
            existing = self.get_effect_group(group_id)
            if not existing:
                return None
            new_hotkey = existing["hotkey"]
            if hotkey != "__UNSET__":
                new_hotkey = hotkey.strip() if hotkey and hotkey.strip() else None
                if new_hotkey:
                    self._conn.execute(
                        "UPDATE effect_groups SET hotkey = NULL WHERE hotkey = ? AND id != ?",
                        (new_hotkey, group_id),
                    )
            self._conn.execute(
                """
                UPDATE effect_groups
                SET title = ?, category = ?, hotkey = ?, loopable = ?,
                    duck_enabled = ?, favorite = ?, variant_track_ids_json = ?
                WHERE id = ?
                """,
                (
                    title.strip() if title is not None else existing["title"],
                    category.strip() if category is not None else existing["category"],
                    new_hotkey,
                    1 if (existing["loopable"] if loopable is None else loopable) else 0,
                    1 if (existing["duck_enabled"] if duck_enabled is None else duck_enabled) else 0,
                    1 if (existing["favorite"] if favorite is None else favorite) else 0,
                    json.dumps(variant_track_ids if variant_track_ids is not None else existing["variant_track_ids"]),
                    group_id,
                ),
            )
            self._conn.commit()
            return self.get_effect_group(group_id)

    def delete_effect_group(self, group_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM effect_groups WHERE id = ?", (group_id,))
            self._conn.commit()
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Scenes
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_scene(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "name": row["name"],
            "music": json.loads(row["music_json"]) if row["music_json"] else None,
            "ambience": json.loads(row["ambience_json"]),
            "loop_effects": json.loads(row["loop_effects_json"]),
            "default_fade_ms": row["default_fade_ms"],
            "sort_order": row["sort_order"],
            "created_at": row["created_at"],
        }

    def list_scenes(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM scenes ORDER BY sort_order ASC, created_at ASC"
            ).fetchall()
            return [self._row_to_scene(r) for r in rows]

    def get_scene(self, scene_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM scenes WHERE id = ?", (scene_id,)).fetchone()
            return self._row_to_scene(row) if row else None

    def create_scene(
        self,
        *,
        scene_id: str | None = None,
        name: str,
        music: dict[str, Any] | None = None,
        ambience: list[dict[str, Any]] | None = None,
        loop_effects: list[dict[str, Any]] | None = None,
        default_fade_ms: int = 4000,
    ) -> dict[str, Any]:
        sid = scene_id or uuid.uuid4().hex[:12]
        with self._lock:
            max_order = self._conn.execute("SELECT COALESCE(MAX(sort_order), -1) FROM scenes").fetchone()[0]
            self._conn.execute(
                """
                INSERT INTO scenes (
                    id, name, music_json, ambience_json, loop_effects_json,
                    default_fade_ms, sort_order, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sid,
                    name.strip() or "New scene",
                    json.dumps(music, ensure_ascii=False) if music else None,
                    json.dumps(ambience or [], ensure_ascii=False),
                    json.dumps(loop_effects or [], ensure_ascii=False),
                    max(0, int(default_fade_ms)),
                    int(max_order) + 1,
                    _utc_now(),
                ),
            )
            self._conn.commit()
            scene = self.get_scene(sid)
            assert scene is not None
            return scene

    def update_scene(
        self,
        scene_id: str,
        *,
        name: str | None = None,
        music: dict[str, Any] | None | str = "__UNSET__",
        ambience: list[dict[str, Any]] | None = None,
        loop_effects: list[dict[str, Any]] | None = None,
        default_fade_ms: int | None = None,
    ) -> dict[str, Any] | None:
        with self._lock:
            existing = self.get_scene(scene_id)
            if not existing:
                return None
            new_music = existing["music"] if music == "__UNSET__" else music
            self._conn.execute(
                """
                UPDATE scenes
                SET name = ?, music_json = ?, ambience_json = ?, loop_effects_json = ?, default_fade_ms = ?
                WHERE id = ?
                """,
                (
                    name.strip() if name is not None else existing["name"],
                    json.dumps(new_music, ensure_ascii=False) if new_music else None,
                    json.dumps(ambience if ambience is not None else existing["ambience"], ensure_ascii=False),
                    json.dumps(loop_effects if loop_effects is not None else existing["loop_effects"], ensure_ascii=False),
                    max(0, int(default_fade_ms)) if default_fade_ms is not None else existing["default_fade_ms"],
                    scene_id,
                ),
            )
            self._conn.commit()
            return self.get_scene(scene_id)

    def delete_scene(self, scene_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM scenes WHERE id = ?", (scene_id,))
            self._conn.commit()
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Playlists: named, ordered lists of music tracks
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_playlist(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "name": row["name"],
            "track_ids": json.loads(row["track_ids_json"] or "[]"),
            "sort_order": row["sort_order"],
            "created_at": row["created_at"],
        }

    def list_playlists(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM playlists ORDER BY sort_order, created_at").fetchall()
        return [self._row_to_playlist(r) for r in rows]

    def get_playlist(self, playlist_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM playlists WHERE id = ?", (playlist_id,)).fetchone()
        return self._row_to_playlist(row) if row else None

    def create_playlist(self, *, name: str, track_ids: list[str] | None = None) -> dict[str, Any]:
        pid = uuid.uuid4().hex[:12]
        with self._lock:
            max_order = self._conn.execute("SELECT COALESCE(MAX(sort_order), -1) FROM playlists").fetchone()[0]
            self._conn.execute(
                "INSERT INTO playlists (id, name, track_ids_json, sort_order, created_at) VALUES (?, ?, ?, ?, ?)",
                (pid, name.strip() or "New playlist", json.dumps(list(track_ids or [])), int(max_order) + 1, _utc_now()),
            )
            self._conn.commit()
        return self.get_playlist(pid)  # type: ignore[return-value]

    def update_playlist(
        self, playlist_id: str, *, name: str | None = None, track_ids: list[str] | None = None
    ) -> dict[str, Any] | None:
        with self._lock:
            existing = self.get_playlist(playlist_id)
            if not existing:
                return None
            self._conn.execute(
                "UPDATE playlists SET name = ?, track_ids_json = ? WHERE id = ?",
                (
                    (name.strip() or existing["name"]) if name is not None else existing["name"],
                    json.dumps(list(track_ids)) if track_ids is not None else json.dumps(existing["track_ids"]),
                    playlist_id,
                ),
            )
            self._conn.commit()
        return self.get_playlist(playlist_id)

    def delete_playlist(self, playlist_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM playlists WHERE id = ?", (playlist_id,))
            self._conn.commit()
            return cur.rowcount > 0
