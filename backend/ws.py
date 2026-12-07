"""Real-time WebSocket state synchronization and clock-sync hub."""

from __future__ import annotations

import asyncio
import logging
import copy
import random
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from fastapi import WebSocket

from backend import adaptive as adp
from backend.config import load_presets
from backend.db import Database


def now_ms() -> int:
    return int(time.time() * 1000)


@dataclass
class ClientConn:
    client_id: str
    role: str  # "controller" | "speaker"
    ws: WebSocket
    speaker_info: dict[str, Any] | None = None


class StateManager:
    """Authoritative server state and WebSocket broadcaster."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self.presets = load_presets()
        self.clients: dict[str, ClientConn] = {}
        self._lock = asyncio.Lock()
        self._cleanup_tasks: dict[str, asyncio.Task[Any]] = {}
        self._last_variant_by_group: dict[str, int] = {}
        self.state_version = 1

        self.now_deck: dict[str, Any] = {
            "scene_id": None,
            "scene_name": "",
            "music": None,
            "playlist": None,
            "ambience": [],
            "loop_effects": [],
            "transition_fade_ms": self.presets["fade"]["default_transition_ms"],
            "transition_mode": "fade",
            "transition_at_ms": 0,
        }
        self.next_deck: dict[str, Any] = {
            "scene_id": None,
            "scene_name": "",
            "music": None,
            "playlist": None,
            "ambience": [],
            "loop_effects": [],
            "transition_fade_ms": self.presets["fade"]["default_transition_ms"],
        }
        self.active_sfx: list[dict[str, Any]] = []
        self.ducking: dict[str, Any] = {
            "music_enabled": True,
            "ambience_enabled": True,
            "sfx_auto_duck": True,
            "narration_active": False,
        }

    def _schedule_lead_ms(self) -> int:
        return int(self.presets.get("sync", {}).get("schedule_lead_ms", 140))

    def _build_speaker_list(self) -> list[dict[str, Any]]:
        speakers = []
        for conn in self.clients.values():
            if conn.role == "speaker" and conn.speaker_info:
                speakers.append(dict(conn.speaker_info))
        return speakers

    def _controllers_count(self) -> int:
        return sum(1 for c in self.clients.values() if c.role == "controller")

    def snapshot(self) -> dict[str, Any]:
        return {
            "state_version": self.state_version,
            "server_time_ms": now_ms(),
            "session_code": self.db.get_setting("session_code", "KOCSMA-42"),
            "now_deck": copy.deepcopy(self.now_deck),
            "next_deck": copy.deepcopy(self.next_deck),
            "active_sfx": copy.deepcopy(self.active_sfx),
            "ducking": dict(self.ducking),
            "speakers": self._build_speaker_list(),
            "controllers_count": self._controllers_count(),
            "presets": self.presets,
        }

    async def broadcast_state(self) -> None:
        self.state_version += 1
        payload = {"type": "state", "state": self.snapshot()}
        await self._broadcast_json(payload)

    async def broadcast_event(self, event_type: str, extra: dict[str, Any] | None = None) -> None:
        payload: dict[str, Any] = {"type": event_type}
        if extra:
            payload.update(extra)
        await self._broadcast_json(payload)

    async def _broadcast_json(self, payload: dict[str, Any]) -> None:
        dead: list[str] = []
        for cid, conn in list(self.clients.items()):
            try:
                await conn.ws.send_json(payload)
            except Exception:
                dead.append(cid)
        for cid in dead:
            self.clients.pop(cid, None)

    async def register(self, ws: WebSocket, role: str, name: str = "") -> ClientConn:
        client_id = uuid.uuid4().hex[:10]
        speaker_info = None
        if role == "speaker":
            speaker_info = {
                "client_id": client_id,
                "name": name.strip() or f"Speaker #{len(self._build_speaker_list()) + 1}",
                "volume": 0.85,
                "muted": False,
                "latency_ms": 0,
                "show_now_playing": True,
                "output_label": "Default output",
                "clock_offset_ms": 0,
                "rtt_ms": 0,
                "audio_ready": False,
            }
        conn = ClientConn(client_id=client_id, role=role, ws=ws, speaker_info=speaker_info)
        async with self._lock:
            self.clients[client_id] = conn
            await ws.send_json({"type": "welcome", "client_id": client_id, "state": self.snapshot()})
        await self.broadcast_state()
        return conn

    async def unregister(self, client_id: str) -> None:
        async with self._lock:
            removed = self.clients.pop(client_id, None)
        if removed:
            await self.broadcast_state()

    def _resolve_track_item(self, track_id: str, volume: float = 0.8, fade_ms: int = 2000) -> dict[str, Any] | None:
        track = self.db.get_track(track_id)
        if not track:
            return None
        item: dict[str, Any] = {
            "track_id": track["id"],
            "title": track["title"],
            "audio_url": track["audio_url"],
            "duration_ms": track["duration_ms"],
            "volume": max(0.0, min(1.0, float(volume))),
            "muted": False,
            "fade_ms": max(0, int(fade_ms)),
            "fading_out": False,
            "started_server_ms": now_ms() + self._schedule_lead_ms(),
            "organic_seed": random.randint(1, 100000),
            "analysis_status": track.get("analysis_status", "none"),
            "source": track.get("source", "file"),
        }
        if track.get("source") == "youtube":
            item["youtube_id"] = track.get("external_id", "")
            item["start_sec"] = int(track.get("start_sec") or 0)
            item["loopable"] = bool(track.get("loopable", True))
            return item
        if track["kind"] == "music":
            analysis = self.db.get_track_analysis(track_id) if track.get("analysis_status") == "ready" else None
            if analysis:
                item["bpm"] = analysis.get("bpm")
                item["sections"] = analysis.get("sections", [])
                item["stems"] = analysis.get("stems", {})
                item["valence"] = analysis.get("valence")
                item["arousal"] = analysis.get("arousal")
            item["adaptive"] = adp.build_adaptive(
                analysis=analysis,
                duration_ms=max(int(track["duration_ms"] or 0), int((analysis or {}).get("duration_ms") or 0)),
                start_ms=item["started_server_ms"],
                mapping=self.presets.get("mood_mapping"),
            )
        return item

    def _resolve_loop_effect_item(self, group_id: str, volume: float = 0.6, fade_ms: int = 1500) -> dict[str, Any] | None:
        grp = self.db.get_effect_group(group_id)
        if not grp or not grp["variant_track_ids"]:
            return None
        variant_idx = 0
        track = self.db.get_track(grp["variant_track_ids"][variant_idx])
        if not track:
            return None
        return {
            "group_id": grp["id"],
            "track_id": track["id"],
            "title": grp["title"],
            "audio_url": track["audio_url"],
            "duration_ms": track["duration_ms"],
            "variant_index": variant_idx,
            "volume": max(0.0, min(1.0, float(volume))),
            "muted": False,
            "fade_ms": max(0, int(fade_ms)),
            "fading_out": False,
            "started_server_ms": now_ms() + self._schedule_lead_ms(),
        }

    def _populate_deck_from_scene(self, deck: dict[str, Any], scene_id: str) -> bool:
        scene = self.db.get_scene(scene_id)
        if not scene:
            return False
        deck["scene_id"] = scene["id"]
        deck["scene_name"] = scene["name"]
        deck["transition_fade_ms"] = scene.get("default_fade_ms", 4000)

        music_cfg = scene.get("music")
        mood_source = self._mood_source(deck)
        deck["playlist"] = None
        playlist = self.db.get_playlist(music_cfg["playlist_id"]) if music_cfg and music_cfg.get("playlist_id") else None
        if playlist:
            self._load_playlist(deck, playlist, 0, volume=music_cfg.get("volume", 0.8), fade_ms=scene.get("default_fade_ms", 4000))
        elif music_cfg and music_cfg.get("track_id"):
            deck["music"] = self._resolve_track_item(
                music_cfg["track_id"],
                volume=music_cfg.get("volume", 0.8),
                fade_ms=scene.get("default_fade_ms", 4000),
            )
            self._carry_mood(deck["music"], mood_source)
        else:
            deck["music"] = None

        ambience_list: list[dict[str, Any]] = []
        for amb_cfg in scene.get("ambience", []):
            item = self._resolve_track_item(
                amb_cfg["track_id"],
                volume=amb_cfg.get("volume", 0.6),
                fade_ms=scene.get("default_fade_ms", 4000),
            )
            if item:
                ambience_list.append(item)
        deck["ambience"] = ambience_list

        fx_list: list[dict[str, Any]] = []
        for fx_cfg in scene.get("loop_effects", []):
            item = self._resolve_loop_effect_item(
                fx_cfg["group_id"],
                volume=fx_cfg.get("volume", 0.5),
                fade_ms=scene.get("default_fade_ms", 4000),
            )
            if item:
                fx_list.append(item)
        deck["loop_effects"] = fx_list
        return True

    # ------------------------------------------------------------------
    # Playlists on a deck: deck["playlist"] = {id, name, track_ids, index}; deck["music"] is the current song
    # ------------------------------------------------------------------

    def _carry_mood(self, item: dict[str, Any] | None, source: dict[str, Any] | None) -> None:
        """A new song starts where the GM's faders are now (mood and tempo), not at Alapállás."""
        old_ad = (source or {}).get("adaptive") or {}
        new_ad = (item or {}).get("adaptive")
        if not (new_ad and new_ad.get("enabled") and old_ad.get("enabled")):
            return
        new_ad["mood"] = adp.normalize_mood(old_ad.get("mood"))
        new_ad["tempo"] = old_ad.get("tempo", 1.0)
        new_ad["rate"] = adp.compute_rate(new_ad["mood"], new_ad["tempo"], self.presets.get("mood_mapping"))
        adp.restart_timeline(new_ad, item["started_server_ms"])

    def _mood_source(self, deck: dict[str, Any]) -> dict[str, Any] | None:
        """The song whose fader state a newly loaded song inherits: the one it replaces, else the live one."""
        return deck.get("music") or self.now_deck.get("music")

    def _playlist_crossfade_ms(self) -> int:
        return int(self.presets.get("playlist", {}).get("crossfade_ms", 3000))

    def _load_playlist(self, deck: dict[str, Any], playlist: dict[str, Any], index: int, *, volume: float, fade_ms: int) -> bool:
        ids = [t for t in playlist.get("track_ids", []) if self.db.get_track(t)]
        if not ids:
            return False
        deck["playlist"] = {"id": playlist.get("id"), "name": playlist.get("name", ""), "track_ids": ids, "index": 0}
        own = deck.get("music")
        src = self._mood_source(deck)  # the replaced song, else the live one: its faders carry over
        old = dict(src, volume=volume, muted=bool(own and own.get("muted"))) if src else None
        deck["music"] = None
        return self._playlist_switch(deck, index, fade_ms=fade_ms, previous=old, volume=volume)

    def _playlist_switch(
        self,
        deck: dict[str, Any],
        index: int,
        *,
        fade_ms: int,
        previous: dict[str, Any] | None = None,
        volume: float | None = None,
    ) -> bool:
        """Put song ``index`` of the deck's playlist on the deck (wraps around); the mood carries over."""
        pl = deck.get("playlist")
        if not pl or not pl["track_ids"]:
            return False
        old = previous if previous is not None else deck.get("music")
        n = len(pl["track_ids"])
        for step in range(n):
            idx = (index + step) % n
            item = self._resolve_track_item(
                pl["track_ids"][idx],
                volume=volume if volume is not None else (old or {}).get("volume", 0.8),
                fade_ms=fade_ms,
            )
            if item:
                break
        else:
            return False
        if old and old.get("muted"):
            item["muted"] = True
        self._carry_mood(item, old)
        pl["index"] = idx
        deck["music"] = item
        return True

    def _song_end_ms(self, music: dict[str, Any], now: float) -> float | None:
        ad = music.get("adaptive") or {}
        if ad.get("enabled"):
            if ad.get("end"):
                return None  # the GM is ending the music: no next song
            return adp.pass_end_ms(ad, now)
        dur = float(music.get("duration_ms") or 0)
        return float(music["started_server_ms"]) + dur if dur > 0 else None

    def _playlist_due(self, now: float) -> bool:
        """True when the playing song of a multi-song playlist is about to end."""
        pl = self.now_deck.get("playlist")
        music = self.now_deck.get("music")
        if not pl or len(pl.get("track_ids", [])) < 2 or not music or music.get("fading_out"):
            return False
        if now < float(music.get("started_server_ms", 0)) + 1000:
            return False
        end = self._song_end_ms(music, now)
        return end is not None and now >= end - self._playlist_crossfade_ms()

    async def playlist_tick(self) -> None:
        async with self._lock:
            if not self._playlist_due(now_ms()):
                return
            pl = self.now_deck["playlist"]
            self._playlist_switch(self.now_deck, int(pl.get("index", 0)) + 1, fade_ms=self._playlist_crossfade_ms())
        await self.broadcast_state()

    def start_background(self) -> None:
        if getattr(self, "_watch_task", None) and not self._watch_task.done():
            return

        async def _watch() -> None:
            while True:
                try:
                    await self.playlist_tick()
                except asyncio.CancelledError:
                    raise
                except Exception:  # pragma: no cover - keep the watcher alive
                    logging.getLogger(__name__).exception("playlist watcher")
                await asyncio.sleep(0.25)

        self._watch_task = asyncio.create_task(_watch())

    def _cancel_task(self, key: str) -> None:
        task = self._cleanup_tasks.pop(key, None)
        if task and not task.done():
            task.cancel()

    def _schedule_delayed(self, key: str, delay_ms: int, coro_fn: Any) -> None:
        self._cancel_task(key)

        async def _runner() -> None:
            try:
                await asyncio.sleep(max(0.05, delay_ms / 1000.0))
                await coro_fn()
            except asyncio.CancelledError:
                pass

        self._cleanup_tasks[key] = asyncio.create_task(_runner())

    async def handle_message(self, conn: ClientConn, msg: dict[str, Any]) -> None:
        msg_type = msg.get("type")

        if msg_type == "clock_ping":
            await conn.ws.send_json(
                {
                    "type": "clock_pong",
                    "seq": msg.get("seq", 0),
                    "client_send_ms": msg.get("client_send_ms", 0),
                    "server_ms": now_ms(),
                }
            )
            return

        if msg_type == "speaker_update" and conn.role == "speaker" and conn.speaker_info is not None:
            async with self._lock:
                for key in ("name", "volume", "muted", "latency_ms", "show_now_playing", "output_label", "clock_offset_ms", "rtt_ms", "audio_ready", "youtube_issue"):
                    if key in msg:
                        conn.speaker_info[key] = msg[key]
            await self.broadcast_state()
            return

        if msg_type == "track_meta" and conn.role == "speaker":
            # Phase 4: speakers report stream durations (YouTube) the server cannot know itself
            track_id = str(msg.get("track_id", ""))
            duration_ms = int(msg.get("duration_ms") or 0)
            track = self.db.get_track(track_id)
            if track and track.get("source") == "youtube" and duration_ms > 0 and abs(track["duration_ms"] - duration_ms) > 1500:
                self.db.set_track_duration(track_id, duration_ms)
                async with self._lock:
                    for deck in (self.now_deck, self.next_deck):
                        items = ([deck["music"]] if deck.get("music") else []) + list(deck.get("ambience", []))
                        for it in items:
                            if it["track_id"] == track_id:
                                it["duration_ms"] = duration_ms
                await self.broadcast_event("library_updated")
                await self.broadcast_state()
            return

        if conn.role != "controller":
            return

        changed = False
        async with self._lock:
            if msg_type == "load_scene":
                target = msg.get("target", "next")
                scene_id = msg.get("scene_id", "")
                deck = self.now_deck if target == "now" else self.next_deck
                if self._populate_deck_from_scene(deck, scene_id):
                    if target == "now":
                        deck["transition_at_ms"] = now_ms() + self._schedule_lead_ms()
                        deck["transition_mode"] = "fade"
                    changed = True

            elif msg_type == "load_track":
                target = msg.get("target", "next")
                track_id = msg.get("track_id", "")
                volume = float(msg.get("volume", 0.8))
                fade_ms = int(msg.get("fade_ms", self.presets["fade"]["default_element_fade_ms"]))
                track = self.db.get_track(track_id)
                if track:
                    deck = self.now_deck if target == "now" else self.next_deck
                    item = self._resolve_track_item(track_id, volume=volume, fade_ms=fade_ms)
                    if item:
                        if track["kind"] == "music":
                            current = deck["music"]
                            if (
                                target == "now"
                                and current
                                and current["track_id"] == track_id
                                and not current.get("fading_out")
                            ):
                                current["volume"] = item["volume"]
                                current["muted"] = False
                            else:
                                self._carry_mood(item, self._mood_source(deck))
                                deck["music"] = item
                            deck["playlist"] = None
                        elif track["kind"] == "ambience":
                            # Replace if same track already present, else append
                            existing = [a for a in deck["ambience"] if a["track_id"] != track_id]
                            existing.append(item)
                            deck["ambience"] = existing
                        changed = True

            elif msg_type == "load_loop_effect":
                target = msg.get("target", "next")
                group_id = msg.get("group_id", "")
                volume = float(msg.get("volume", 0.55))
                fade_ms = int(msg.get("fade_ms", 1500))
                deck = self.now_deck if target == "now" else self.next_deck
                item = self._resolve_loop_effect_item(group_id, volume=volume, fade_ms=fade_ms)
                if item:
                    existing = [e for e in deck["loop_effects"] if e["group_id"] != group_id]
                    existing.append(item)
                    deck["loop_effects"] = existing
                    changed = True

            elif msg_type == "set_next_transition":
                if "fade_ms" in msg:
                    self.next_deck["transition_fade_ms"] = max(0, int(msg["fade_ms"]))
                    changed = True
                if "scene_name" in msg:
                    self.next_deck["scene_name"] = str(msg["scene_name"]).strip()
                    changed = True

            elif msg_type == "clear_next":
                self.next_deck = {
                    "scene_id": None,
                    "scene_name": "",
                    "music": None,
                    "playlist": None,
                    "ambience": [],
                    "loop_effects": [],
                    "transition_fade_ms": self.presets["fade"]["default_transition_ms"],
                }
                changed = True

            elif msg_type == "transition_to_now":
                has_anything = bool(
                    self.next_deck["music"] or self.next_deck["ambience"] or self.next_deck["loop_effects"]
                )
                if has_anything:
                    self._cancel_task("fade_out_now")
                    mode = msg.get("mode", "fade")
                    fade_ms = 0 if mode == "cut" else int(msg.get("fade_ms", self.next_deck.get("transition_fade_ms", 4000)))
                    start_at = now_ms() + self._schedule_lead_ms()

                    new_now = copy.deepcopy(self.next_deck)
                    new_now["transition_fade_ms"] = fade_ms
                    new_now["transition_mode"] = mode
                    new_now["transition_at_ms"] = start_at
                    old_music = self.now_deck.get("music")
                    if (
                        new_now["music"]
                        and old_music
                        and old_music["track_id"] == new_now["music"]["track_id"]
                        and not old_music.get("fading_out")
                        and not (old_music.get("adaptive") or {}).get("end")
                    ):
                        # Same song continues: keep its musical timeline, only adopt the new mix
                        kept = copy.deepcopy(old_music)
                        kept["volume"] = new_now["music"]["volume"]
                        kept["muted"] = new_now["music"]["muted"]
                        kept["fade_ms"] = fade_ms
                        new_now["music"] = kept
                    elif new_now["music"]:
                        new_now["music"]["started_server_ms"] = start_at
                        new_now["music"]["fade_ms"] = fade_ms
                        if new_now["music"].get("adaptive"):
                            adp.restart_timeline(new_now["music"]["adaptive"], start_at)
                    for amb in new_now["ambience"]:
                        amb["started_server_ms"] = start_at
                        amb["fade_ms"] = fade_ms
                    for fx in new_now["loop_effects"]:
                        fx["started_server_ms"] = start_at
                        fx["fade_ms"] = fade_ms

                    self.now_deck = new_now
                    self.next_deck = {
                        "scene_id": None,
                        "scene_name": "",
                        "music": None,
                        "playlist": None,
                        "ambience": [],
                        "loop_effects": [],
                        "transition_fade_ms": self.presets["fade"]["default_transition_ms"],
                    }
                    changed = True

            elif msg_type == "load_playlist":
                deck = self.now_deck if msg.get("target") == "now" else self.next_deck
                playlist = self.db.get_playlist(str(msg.get("playlist_id", "")))
                if playlist:
                    old = deck.get("music")
                    fade_ms = int(msg.get("fade_ms", self.presets["fade"]["default_element_fade_ms"]))
                    volume = float(msg.get("volume", old["volume"] if old else 0.8))
                    changed = self._load_playlist(deck, playlist, int(msg.get("start_index", 0)), volume=volume, fade_ms=fade_ms)

            elif msg_type in ("playlist_goto", "playlist_step"):
                deck = self.now_deck if msg.get("target", "now") == "now" else self.next_deck
                pl = deck.get("playlist")
                if pl and pl["track_ids"]:
                    idx = int(msg.get("index", 0)) if msg_type == "playlist_goto" else int(pl.get("index", 0)) + int(msg.get("delta", 1))
                    changed = self._playlist_switch(deck, idx, fade_ms=int(msg.get("fade_ms", self._playlist_crossfade_ms())))

            elif msg_type == "playlist_set_tracks":
                # live edit of the deck's own copy (the saved playlist is edited in the library)
                deck = self.now_deck if msg.get("target", "now") == "now" else self.next_deck
                pl = deck.get("playlist")
                if pl:
                    music_ids = {t["id"] for t in self.db.list_tracks(kind="music")}
                    ids = [str(t) for t in (msg.get("track_ids") or []) if str(t) in music_ids]
                    if ids:
                        current = (deck.get("music") or {}).get("track_id")
                        pl["track_ids"] = ids
                        if deck is self.next_deck:
                            # a prepared list starts from its position (normally the top): the song follows the order
                            pl["index"] = min(int(pl.get("index", 0)), len(ids) - 1)
                            if current != ids[pl["index"]] or not deck.get("music"):
                                self._playlist_switch(deck, pl["index"], fade_ms=self._playlist_crossfade_ms())
                        elif current in ids:
                            pl["index"] = ids.index(current)
                        else:
                            pl["index"] = min(int(pl.get("index", 0)), len(ids) - 1)
                            if deck is self.next_deck or not deck.get("music"):
                                self._playlist_switch(deck, pl["index"], fade_ms=self._playlist_crossfade_ms())
                        changed = True

            elif msg_type == "update_channel":
                target = msg.get("target", "now")
                deck = self.now_deck if target == "now" else self.next_deck
                channel = msg.get("channel")
                item_id = msg.get("item_id")
                fade_ms = int(msg.get("fade_ms", 250))

                if channel == "music" and deck["music"]:
                    if msg.get("remove"):
                        deck["playlist"] = None  # removing the music ends its playlist too
                        if target == "now" and fade_ms > 0:
                            deck["music"]["fading_out"] = True
                            deck["music"]["fade_ms"] = fade_ms
                            removed_id = deck["music"]["track_id"]

                            async def _clear_music() -> None:
                                async with self._lock:
                                    if self.now_deck["music"] and self.now_deck["music"]["track_id"] == removed_id and self.now_deck["music"].get("fading_out"):
                                        self.now_deck["music"] = None
                                await self.broadcast_state()

                            self._schedule_delayed("rm_music", fade_ms + 200, _clear_music)
                        else:
                            deck["music"] = None
                    else:
                        if "volume" in msg:
                            deck["music"]["volume"] = max(0.0, min(1.0, float(msg["volume"])))
                        if "muted" in msg:
                            deck["music"]["muted"] = bool(msg["muted"])
                        if "fade_ms" in msg:
                            deck["music"]["fade_ms"] = max(0, fade_ms)
                    changed = True

                elif channel == "ambience":
                    for amb in list(deck["ambience"]):
                        if amb["track_id"] == item_id:
                            if msg.get("remove"):
                                if target == "now" and fade_ms > 0:
                                    amb["fading_out"] = True
                                    amb["fade_ms"] = fade_ms

                                    async def _clear_amb(tid: str = item_id) -> None:
                                        async with self._lock:
                                            self.now_deck["ambience"] = [
                                                a for a in self.now_deck["ambience"]
                                                if not (a["track_id"] == tid and a.get("fading_out"))
                                            ]
                                        await self.broadcast_state()

                                    self._schedule_delayed(f"rm_amb_{item_id}", fade_ms + 200, _clear_amb)
                                else:
                                    deck["ambience"] = [a for a in deck["ambience"] if a["track_id"] != item_id]
                            else:
                                if "volume" in msg:
                                    amb["volume"] = max(0.0, min(1.0, float(msg["volume"])))
                                if "muted" in msg:
                                    amb["muted"] = bool(msg["muted"])
                                if "fade_ms" in msg:
                                    amb["fade_ms"] = max(0, fade_ms)
                            changed = True
                            break

                elif channel == "loop_effect":
                    for fx in list(deck["loop_effects"]):
                        if fx["group_id"] == item_id:
                            if msg.get("remove"):
                                if target == "now" and fade_ms > 0:
                                    fx["fading_out"] = True
                                    fx["fade_ms"] = fade_ms

                                    async def _clear_fx(gid: str = item_id) -> None:
                                        async with self._lock:
                                            self.now_deck["loop_effects"] = [
                                                e for e in self.now_deck["loop_effects"]
                                                if not (e["group_id"] == gid and e.get("fading_out"))
                                            ]
                                        await self.broadcast_state()

                                    self._schedule_delayed(f"rm_fx_{item_id}", fade_ms + 200, _clear_fx)
                                else:
                                    deck["loop_effects"] = [e for e in deck["loop_effects"] if e["group_id"] != item_id]
                            else:
                                if "volume" in msg:
                                    fx["volume"] = max(0.0, min(1.0, float(msg["volume"])))
                                if "muted" in msg:
                                    fx["muted"] = bool(msg["muted"])
                                if "fade_ms" in msg:
                                    fx["fade_ms"] = max(0, fade_ms)
                            changed = True
                            break

            elif msg_type == "fade_out_now":
                fade_ms = max(0, int(msg.get("fade_ms", self.presets["fade"]["quick_fade_out_ms"])))
                if self.now_deck["music"]:
                    self.now_deck["music"]["fading_out"] = True
                    self.now_deck["music"]["fade_ms"] = fade_ms
                for amb in self.now_deck["ambience"]:
                    amb["fading_out"] = True
                    amb["fade_ms"] = fade_ms
                for fx in self.now_deck["loop_effects"]:
                    fx["fading_out"] = True
                    fx["fade_ms"] = fade_ms
                changed = True

                async def _finish_fade_out() -> None:
                    async with self._lock:
                        self.now_deck = {
                            "scene_id": None,
                            "scene_name": "",
                            "music": None,
                            "playlist": None,
                            "ambience": [],
                            "loop_effects": [],
                            "transition_fade_ms": self.presets["fade"]["default_transition_ms"],
                            "transition_mode": "fade",
                            "transition_at_ms": 0,
                        }
                    await self.broadcast_state()

                self._schedule_delayed("fade_out_now", fade_ms + 220, _finish_fade_out)

            elif msg_type in ("adaptive_mood", "adaptive_order", "adaptive_select", "adaptive_jump", "adaptive_stem", "adaptive_loop"):
                changed = self._handle_adaptive(msg_type, msg)

            elif msg_type == "end_music":
                changed = self._handle_end(str(msg.get("mode", "fade")))

            elif msg_type == "trigger_sfx":
                group_id = msg.get("group_id", "")
                grp = self.db.get_effect_group(group_id)
                if grp and grp["variant_track_ids"]:
                    want_loop = bool(msg.get("loop", False))
                    if want_loop:
                        existing_loop = [s for s in self.active_sfx if s["group_id"] == group_id and s["loop"]]
                        if existing_loop:
                            self.active_sfx = [s for s in self.active_sfx if not (s["group_id"] == group_id and s["loop"])]
                            changed = True
                        else:
                            changed = self._spawn_sfx(grp, loop=True, volume=float(msg.get("volume", 0.85)))
                    else:
                        changed = self._spawn_sfx(grp, loop=False, volume=float(msg.get("volume", 0.85)))

            elif msg_type == "stop_sfx":
                target_id = msg.get("instance_id")
                group_id = msg.get("group_id")
                if msg.get("all"):
                    for sfx in self.active_sfx:
                        self._cancel_task(f"sfx_{sfx['instance_id']}")
                    self.active_sfx = []
                    changed = True
                elif target_id:
                    self._cancel_task(f"sfx_{target_id}")
                    before = len(self.active_sfx)
                    self.active_sfx = [s for s in self.active_sfx if s["instance_id"] != target_id]
                    changed = len(self.active_sfx) != before
                elif group_id:
                    for sfx in self.active_sfx:
                        if sfx["group_id"] == group_id:
                            self._cancel_task(f"sfx_{sfx['instance_id']}")
                    before = len(self.active_sfx)
                    self.active_sfx = [s for s in self.active_sfx if s["group_id"] != group_id]
                    changed = len(self.active_sfx) != before

            elif msg_type == "update_ducking":
                for key in ("music_enabled", "ambience_enabled", "sfx_auto_duck", "narration_active"):
                    if key in msg:
                        self.ducking[key] = bool(msg[key])
                changed = True

        if changed:
            await self.broadcast_state()

    # ------------------------------------------------------------------
    # Phase 3 – adaptive music
    # ------------------------------------------------------------------

    def _adaptive_of(self, target: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        deck = self.now_deck if target == "now" else self.next_deck
        music = deck.get("music")
        if not music or music.get("fading_out"):
            return None, None
        return music, music.get("adaptive")

    def _handle_adaptive(self, msg_type: str, msg: dict[str, Any]) -> bool:
        target = msg.get("target", "now")
        music, ad = self._adaptive_of(target)
        if not music or not ad:
            return False
        is_live = target == "now"
        now = now_ms()
        lead = self._schedule_lead_ms()
        if is_live and ad.get("end"):
            return False  # ending already scheduled – timeline is frozen

        if msg_type == "adaptive_stem":
            stem = str(msg.get("stem", ""))
            if stem not in ad["stems"]:
                return False
            ad["stem_mutes"][stem] = bool(msg.get("muted", False))
            return True

        if msg_type == "adaptive_loop":
            # right-click / ⟲: repeat one section until switched off (null = off)
            sid = msg.get("section_id")
            sid = str(sid) if sid else None
            if sid is not None and sid not in {s["id"] for s in ad["sections"]}:
                return False
            if ad.get("loop_section_id") == sid:
                return False
            ad["loop_section_id"] = sid
            if is_live:
                adp.rebase_continuous(ad, now + lead, now)
            else:
                adp.restart_timeline(ad, music["started_server_ms"])
            return True

        if msg_type == "adaptive_select":
            sid = str(msg.get("section_id", ""))
            if sid not in {s["id"] for s in ad["sections"]}:
                return False
            ad["selected_section_id"] = sid
            return True

        if msg_type == "adaptive_mood":
            ad["mood"] = adp.normalize_mood(ad.get("mood"))
            order_before = adp.effective_order(ad)
            for key in adp.MOOD_KEYS:
                if key in msg:
                    ad["mood"][key] = round(adp.clamp01(msg[key]), 3)
            if "tempo" in msg:
                lo, hi = self.presets.get("adaptive", {}).get("manual_tempo_range", [0.8, 1.2])
                try:
                    ad["tempo"] = round(max(float(lo), min(float(hi), float(msg["tempo"]))), 3)
                except (TypeError, ValueError):
                    pass
            new_rate = adp.compute_rate(ad["mood"], ad["tempo"], self.presets.get("mood_mapping"))
            rate_changed = abs(new_rate - ad["rate"]) > 0.0005
            # Szín crossing into dark / bright changes which sections come next (minor vs major)
            order_changed = adp.effective_order(ad) != order_before
            if rate_changed or order_changed:
                ad["rate"] = new_rate
                if is_live:
                    adp.rebase_continuous(ad, now + lead, now)
                else:
                    adp.restart_timeline(ad, music["started_server_ms"])
            return True

        if msg_type == "adaptive_order":
            valid = {s["id"] for s in ad["sections"]}
            order = [str(x) for x in (msg.get("order") or []) if str(x) in valid]
            if not order:
                order = [s["id"] for s in ad["sections"]]
            ad["order"] = order
            if is_live:
                adp.rebase_continuous(ad, now + lead, now)
            else:
                adp.restart_timeline(ad, music["started_server_ms"])
            return True

        if msg_type == "adaptive_jump" and is_live:
            sid = str(msg.get("section_id") or ad.get("selected_section_id") or "")
            try:
                adp.jump_to_section(ad, sid, now, lead)
            except KeyError:
                return False
            ad["last_jump"] = {"section_id": sid, "at_ms": ad["epochs"][-1]["from_ms"]}
            return True
        return False

    async def apply_stem_roles(self, track_id: str, roles: dict[str, str]) -> None:
        """Role edits from the analysis editor take effect live on both decks."""
        from analysis.roles import lead_from_roles

        changed = False
        async with self._lock:
            for deck in (self.now_deck, self.next_deck):
                music = deck.get("music")
                ad = (music or {}).get("adaptive")
                if music and ad and music["track_id"] == track_id:
                    ad["stem_roles"] = {k: v for k, v in roles.items() if k in ad["stems"]}
                    ad["lead_stem"] = lead_from_roles(ad["stem_roles"], ad.get("stem_energies"))
                    changed = True
        if changed:
            await self.broadcast_state()

    def _handle_end(self, mode: str) -> bool:
        music = self.now_deck.get("music")
        ad = (music or {}).get("adaptive")
        now = now_ms()
        lead = self._schedule_lead_ms()
        if mode in ("outro", "abrupt") and music and ad and ad.get("enabled") and not music.get("fading_out") and not ad.get("end"):
            if mode == "outro":
                end = adp.plan_musical_ending(ad, now, lead)
                others_fade = max(1500, end["stop_at_ms"] - now)
            else:
                end = adp.plan_abrupt_ending(ad, now, lead, self.presets.get("adaptive"))
                others_fade = 1500
            for amb in self.now_deck["ambience"]:
                amb["fading_out"] = True
                amb["fade_ms"] = others_fade
            for fx in self.now_deck["loop_effects"]:
                fx["fading_out"] = True
                fx["fade_ms"] = others_fade
            clear_after = max(end["stop_at_ms"] + end["fade_ms"], now + others_fade) - now + 250
            self._schedule_delayed("fade_out_now", clear_after, self._finish_fade_out)
            return True

        # Plain fade (also the fallback when the music is not analysed)
        fade_ms = max(0, int(self.presets["fade"]["quick_fade_out_ms"]))
        if music:
            music["fading_out"] = True
            music["fade_ms"] = fade_ms
        for amb in self.now_deck["ambience"]:
            amb["fading_out"] = True
            amb["fade_ms"] = fade_ms
        for fx in self.now_deck["loop_effects"]:
            fx["fading_out"] = True
            fx["fade_ms"] = fade_ms
        self._schedule_delayed("fade_out_now", fade_ms + 220, self._finish_fade_out)
        return True

    async def _finish_fade_out(self) -> None:
        async with self._lock:
            self.now_deck = self._empty_now_deck()
        await self.broadcast_state()

    def _empty_now_deck(self) -> dict[str, Any]:
        return {
            "scene_id": None,
            "scene_name": "",
            "music": None,
            "playlist": None,
            "ambience": [],
            "loop_effects": [],
            "transition_fade_ms": self.presets["fade"]["default_transition_ms"],
            "transition_mode": "fade",
            "transition_at_ms": 0,
        }

    def _spawn_sfx(self, grp: dict[str, Any], *, loop: bool, volume: float) -> bool:
        variants = grp["variant_track_ids"]
        if not variants:
            return False
        if len(variants) == 1:
            idx = 0
        else:
            last_idx = self._last_variant_by_group.get(grp["id"])
            candidates = [i for i in range(len(variants)) if i != last_idx]
            idx = random.choice(candidates)
        self._last_variant_by_group[grp["id"]] = idx

        track = self.db.get_track(variants[idx])
        if not track:
            return False

        start_at = now_ms() + self._schedule_lead_ms()
        instance_id = uuid.uuid4().hex[:10]
        duration_ms = max(300, int(track["duration_ms"] or 1500))
        entry = {
            "instance_id": instance_id,
            "group_id": grp["id"],
            "title": grp["title"],
            "track_id": track["id"],
            "audio_url": track["audio_url"],
            "variant_index": idx,
            "variant_count": len(variants),
            "loop": loop,
            "duck_enabled": bool(grp["duck_enabled"]),
            "volume": max(0.0, min(1.0, volume)),
            "started_server_ms": start_at,
            "duration_ms": duration_ms,
            "ends_server_ms": None if loop else start_at + duration_ms,
        }
        self.active_sfx.append(entry)

        if not loop:
            async def _auto_prune(iid: str = instance_id) -> None:
                async with self._lock:
                    before = len(self.active_sfx)
                    self.active_sfx = [s for s in self.active_sfx if s["instance_id"] != iid]
                    should_broadcast = len(self.active_sfx) != before
                if should_broadcast:
                    await self.broadcast_state()

            self._schedule_delayed(f"sfx_{instance_id}", self._schedule_lead_ms() + duration_ms + 200, _auto_prune)

        return True
