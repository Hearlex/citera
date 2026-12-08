"""FastAPI entry point for Citera (REST API, WebSocket hub, TLS, and SPA static serving)."""

from __future__ import annotations

import asyncio
import json
import mimetypes
import shutil
import tempfile
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from backend.analyzer import AnalysisQueue
from backend.auth import generate_qr_svg, normalize_session_code, verify_session_code
from backend.certs import ensure_self_signed_cert
from backend.config import IMPORT_DIR, LIBRARY_DIR, WEB_DIST_DIR, ServerConfig, detect_lan_ips, load_presets
from backend.db import Database
from backend.media import import_local_folder, ingest_audio_file
from backend.soundpacks import ensure_soundpacks_dir
from backend.ws import StateManager


class TrackUpdatePayload(BaseModel):
    title: str | None = None
    tags: list[str] | None = None
    loopable: bool | None = None
    kind: str | None = None
    artist: str | None = None


class TrackAnalysisUpdatePayload(BaseModel):
    sections: list[dict[str, Any]] | None = None
    bpm: float | None = None
    tags: list[str] | None = None
    snap_to_beats: bool = False
    stem_roles: dict[str, str] | None = None


class YouTubeAddPayload(BaseModel):
    url: str
    title: str = ""
    kind: str = "music"
    tags: list[str] = []
    loopable: bool = True


class EffectGroupCreatePayload(BaseModel):
    title: str
    category: str = "Combat"
    hotkey: str | None = None
    loopable: bool = False
    duck_enabled: bool = True
    favorite: bool = False
    variant_track_ids: list[str] = []


class EffectGroupUpdatePayload(BaseModel):
    title: str | None = None
    category: str | None = None
    hotkey: str | None = None
    clear_hotkey: bool = False
    loopable: bool | None = None
    duck_enabled: bool | None = None
    favorite: bool | None = None
    variant_track_ids: list[str] | None = None


class ScenePayload(BaseModel):
    name: str
    music: dict[str, Any] | None = None
    ambience: list[dict[str, Any]] = []
    loop_effects: list[dict[str, Any]] = []
    default_fade_ms: int = 4000


class PlaylistPayload(BaseModel):
    name: str = ""
    track_ids: list[str] | None = None


class FolderImportPayload(BaseModel):
    folder_path: str | None = None
    default_kind: str = "music"


class SessionCodeUpdatePayload(BaseModel):
    session_code: str


# Windows registries often map .mjs/.js to text/plain, which browsers refuse for module scripts
mimetypes.add_type("text/javascript", ".mjs")
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("audio/ogg", ".ogg")


def create_app(db: Database | None = None, config: ServerConfig | None = None) -> FastAPI:
    cfg = config or ServerConfig()
    database = db or Database()
    database.ensure_session_code(cfg.default_session_code)
    state_mgr = StateManager(database)
    analysis_queue = AnalysisQueue(database, state_mgr)

    app = FastAPI(title="Citera RPG Soundscape", version="0.1.0")
    app.state.db = database
    app.state.state_mgr = state_mgr
    app.state.analysis_queue = analysis_queue
    app.state.config = cfg

    async def _queue_unanalyzed() -> int:
        """Queue every music file that was never analysed (older imports, restart mid-queue)."""
        count = 0
        for tr in database.list_tracks(kind="music"):
            if tr.get("source", "file") != "file":
                continue
            if tr.get("analysis_status") in ("none", "pending", "analyzing"):
                if await analysis_queue.enqueue(tr["id"]):
                    count += 1
            elif tr.get("analysis_status") == "ready":
                analysis = database.get_track_analysis(tr["id"]) or {}
                if analysis.get("sam_status") == "pending":  # phase 2 (SAM) was not reached yet
                    await analysis_queue.enqueue_sam(tr["id"])
        return count

    @app.on_event("startup")
    async def _start_playlist_watch() -> None:
        state_mgr.start_background()

    @app.on_event("startup")
    async def _auto_analyze_backlog() -> None:
        if cfg.enable_auto_analysis:
            await _queue_unanalyzed()

    @app.on_event("shutdown")
    async def _shutdown_analysis_queue() -> None:
        await analysis_queue.stop()

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def require_session(
        x_citera_code: str | None = Header(default=None),
        code: str | None = Query(default=None),
    ) -> str:
        provided = x_citera_code or code
        if not verify_session_code(provided, database):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid session code")
        return normalize_session_code(provided)

    # ------------------------------------------------------------------
    # Public health & session verification
    # ------------------------------------------------------------------

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "https": cfg.https_enabled,
            "lan_ips": detect_lan_ips(),
            "public_host": cfg.public_host,
        }

    @app.get("/api/auth/verify")
    def auth_verify(code: str | None = Query(default=None), x_citera_code: str | None = Header(default=None)) -> dict[str, Any]:
        provided = x_citera_code or code
        ok = verify_session_code(provided, database)
        if not ok:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid session code")
        return {"ok": True, "session_code": database.get_setting("session_code")}

    @app.get("/api/session/info")
    def session_info(request: Request, _: str = Depends(require_session)) -> dict[str, Any]:
        code = database.get_setting("session_code", cfg.default_session_code)
        scheme = "https" if cfg.https_enabled else "http"
        host_header = request.headers.get("host", f"localhost:{cfg.port}")
        lan_ips = detect_lan_ips()
        urls = [f"{scheme}://{host_header}/?code={code}"]
        if cfg.public_host:
            pub = cfg.public_host if ":" in cfg.public_host else f"{cfg.public_host}:{cfg.port}"
            urls.insert(0, f"{scheme}://{pub}/?code={code}")
        for ip in lan_ips:
            lan_url = f"{scheme}://{ip}:{cfg.port}/?code={code}"
            if lan_url not in urls:
                urls.append(lan_url)
        return {
            "session_code": code,
            "speaker_join_urls": [u.replace("/?", "/speaker?") for u in urls],
            "join_urls": urls,
            "presets": load_presets(),
        }

    @app.put("/api/session/code")
    async def update_session_code(payload: SessionCodeUpdatePayload, _: str = Depends(require_session)) -> dict[str, Any]:
        new_code = normalize_session_code(payload.session_code)
        if len(new_code) < 3:
            raise HTTPException(status_code=400, detail="The session code must be at least 3 characters")
        database.set_setting("session_code", new_code)
        await state_mgr.broadcast_state()
        return {"session_code": new_code}

    @app.get("/api/qr")
    def qr_svg(url: str = Query(...), _: str = Depends(require_session)) -> Response:
        svg = generate_qr_svg(url)
        return Response(content=svg, media_type="image/svg+xml")

    # ------------------------------------------------------------------
    # Library & Media
    # ------------------------------------------------------------------

    sam_status_cache: dict[str, tuple[float, str]] = {}

    def _sam_status(track_id: str) -> str:
        """Phase-2 (SAM instruments) status of an analysed song, cached by analysis.json mtime."""
        path = database.library_dir / track_id / "analysis.json"
        try:
            mtime = path.stat().st_mtime
        except OSError:
            return ""
        cached = sam_status_cache.get(track_id)
        if cached and cached[0] == mtime:
            return cached[1]
        try:
            status = str((database.get_track_analysis(track_id) or {}).get("sam_status") or "")
        except Exception:
            status = ""
        sam_status_cache[track_id] = (mtime, status)
        return status

    def _with_sam_status(tracks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        active = analysis_queue.queue_snapshot()["active_track_id"]
        for tr in tracks:
            if tr.get("kind") == "music" and tr.get("analysis_status") == "ready":
                status = _sam_status(tr["id"])
                tr["sam_status"] = "running" if status == "pending" and tr["id"] == active else status
        return tracks

    @app.get("/api/library")
    def get_library(_: str = Depends(require_session)) -> dict[str, Any]:
        return {
            "tracks": _with_sam_status(database.list_tracks()),
            "effect_groups": database.list_effect_groups(),
            "scenes": database.list_scenes(),
            "playlists": database.list_playlists(),
        }

    @app.post("/api/library/upload")
    async def upload_audio(
        files: list[UploadFile] = File(...),
        kind: str = Form("music"),
        title: str = Form(""),
        tags: str = Form(""),
        artist: str = Form(""),
        loopable: str = Form("auto"),
        category: str = Form("Combat"),
        hotkey: str = Form(""),
        duck_enabled: str = Form("true"),
        create_effect_group: str = Form("true"),
        auto_analyze: str = Form("true"),
        _: str = Depends(require_session),
    ) -> dict[str, Any]:
        if kind not in {"music", "ambience", "sfx"}:
            raise HTTPException(status_code=400, detail="Invalid channel type")
        if not files:
            raise HTTPException(status_code=400, detail="No file uploaded")

        tag_list = [t.strip() for t in tags.split(",") if t.strip()]
        loop_flag: bool | None = None if loopable == "auto" else loopable.lower() in {"1", "true", "yes"}
        created_tracks: list[dict[str, Any]] = []

        with tempfile.TemporaryDirectory() as tmpdir:
            for idx, upload in enumerate(files):
                filename = upload.filename or f"audio_{idx}.bin"
                tmp_path = Path(tmpdir) / f"{idx}_{Path(filename).name}"
                with tmp_path.open("wb") as out_fh:
                    shutil.copyfileobj(upload.file, out_fh)

                item_title = (
                    f"{title.strip()} #{idx + 1}"
                    if title.strip() and len(files) > 1
                    else (title.strip() or Path(filename).stem.replace("_", " "))
                )
                track = ingest_audio_file(
                    db=database,
                    source_path=tmp_path,
                    original_filename=filename,
                    title=item_title,
                    kind=kind,
                    tags=tag_list,
                    loopable=loop_flag,
                    artist=artist,
                )
                created_tracks.append(track)

        created_group = None
        if kind == "sfx" and create_effect_group.lower() in {"1", "true", "yes"}:
            group_title = title.strip() or (
                Path(files[0].filename or "New effect").stem.replace("_", " ")
            )
            created_group = database.create_effect_group(
                title=group_title,
                category=category or "Combat",
                hotkey=hotkey.strip() or None,
                loopable=bool(loop_flag),
                duck_enabled=duck_enabled.lower() in {"1", "true", "yes"},
                variant_track_ids=[t["id"] for t in created_tracks],
            )

        await state_mgr.broadcast_event("library_updated")
        if cfg.enable_auto_analysis and kind == "music" and auto_analyze.lower() in {"1", "true", "yes"}:
            for tr in created_tracks:
                await analysis_queue.enqueue(tr["id"])
        return {"tracks": created_tracks, "effect_group": created_group}

    @app.post("/api/library/import")
    async def import_folder(payload: FolderImportPayload, _: str = Depends(require_session)) -> dict[str, Any]:
        target = Path(payload.folder_path) if payload.folder_path else IMPORT_DIR
        loop = asyncio.get_running_loop()

        def progress(done: int, total: int) -> None:
            # new cards appear in the library while a large pack is still being converted
            if done % 10 == 0 or done == total:
                asyncio.run_coroutine_threadsafe(
                    state_mgr.broadcast_event("library_updated", {"import_done": done, "import_total": total}), loop
                )

        def on_track(track: dict[str, Any]) -> None:
            # each song is queued for analysis as soon as it is in: the GPU works while the rest converts
            if cfg.enable_auto_analysis and track.get("kind") == "music":
                asyncio.run_coroutine_threadsafe(analysis_queue.enqueue(track["id"]), loop)

        # converting a big pack takes minutes: off the event loop, so playback keeps running
        result = await asyncio.to_thread(
            import_local_folder,
            db=database,
            folder_path=target,
            default_kind=payload.default_kind,
            progress=progress,
            on_track=on_track,
        )
        await state_mgr.broadcast_event("library_updated")
        return result

    @app.post("/api/library/youtube")
    async def add_youtube(payload: YouTubeAddPayload, _: str = Depends(require_session)) -> dict[str, Any]:
        """Phase 4: add a YouTube video as a stream source (played by each speaker's own embedded player)."""
        from backend.youtube import YouTubeError, fetch_oembed, parse_youtube_url

        if payload.kind not in ("music", "ambience"):
            raise HTTPException(status_code=400, detail="A YouTube source can only be music or ambience")
        try:
            ref = parse_youtube_url(payload.url)
        except YouTubeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        meta: dict[str, str] = {}
        warning = ""
        try:
            meta = await asyncio.to_thread(fetch_oembed, ref)
        except YouTubeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception:
            warning = "YouTube could not be reached to check the video; its details will update later."

        source_hash = f"youtube:{ref.video_id}:{ref.start_sec}:{payload.kind}"
        existing = database.find_track_by_hash(source_hash)
        if existing:
            return {"track": existing, "duplicate": True, "warning": warning}

        tags = list(payload.tags)
        if "youtube" not in [t.lower() for t in tags]:
            tags.append("youtube")
        track = database.create_track(
            title=payload.title.strip() or meta.get("title") or f"YouTube {ref.video_id}",
            kind=payload.kind,
            original_filename=ref.watch_url,
            original_path="",
            ogg_path="",
            duration_ms=0,
            tags=tags,
            loopable=payload.loopable,
            source_hash=source_hash,
            source="youtube",
            external_id=ref.video_id,
            start_sec=ref.start_sec,
        )
        await state_mgr.broadcast_event("library_updated")
        return {"track": track, "duplicate": False, "warning": warning, "author": meta.get("author", "")}

    @app.patch("/api/tracks/{track_id}")
    async def patch_track(track_id: str, payload: TrackUpdatePayload, _: str = Depends(require_session)) -> dict[str, Any]:
        updated = database.update_track(
            track_id,
            title=payload.title,
            tags=payload.tags,
            loopable=payload.loopable,
            kind=payload.kind,
            artist=payload.artist,
        )
        if not updated:
            raise HTTPException(status_code=404, detail="Audio not found")
        await state_mgr.broadcast_event("library_updated")
        return updated

    @app.delete("/api/tracks/{track_id}")
    async def remove_track(track_id: str, _: str = Depends(require_session)) -> dict[str, Any]:
        deleted = database.delete_track(track_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Audio not found")
        track_dir = database.library_dir / track_id
        if track_dir.exists():
            shutil.rmtree(track_dir, ignore_errors=True)
        await state_mgr.broadcast_event("library_updated")
        return {"ok": True}

    @app.get("/api/tracks/{track_id}/analysis")
    def get_track_analysis(track_id: str, _: str = Depends(require_session)) -> dict[str, Any]:
        analysis = database.get_track_analysis(track_id)
        if analysis is None:
            raise HTTPException(status_code=404, detail="Audio not found")
        if analysis.get("stems"):
            from analysis.roles import suggest_roles

            analysis["stem_roles"] = suggest_roles(
                analysis["stems"], analysis.get("stem_energies"), existing=analysis.get("stem_roles")
            )
        return analysis

    @app.patch("/api/tracks/{track_id}/analysis")
    async def patch_track_analysis(
        track_id: str,
        payload: TrackAnalysisUpdatePayload,
        _: str = Depends(require_session),
    ) -> dict[str, Any]:
        track = database.get_track(track_id)
        analysis = database.get_track_analysis(track_id)
        if not track or analysis is None:
            raise HTTPException(status_code=404, detail="Audio not found")

        if payload.bpm is not None:
            analysis["bpm"] = round(float(payload.bpm), 1)

        if payload.sections is not None:
            duration_sec = (track["duration_ms"] / 1000.0) if track["duration_ms"] > 0 else 0.0
            beats = analysis.get("beats", [])
            downbeats = analysis.get("downbeats", [])
            cleaned: list[dict[str, Any]] = []
            if payload.snap_to_beats and (beats or downbeats):
                from analysis.sections import snap_time_to_grid
            else:
                snap_time_to_grid = None

            for idx, sec in enumerate(payload.sections):
                start = max(0.0, float(sec.get("start", 0.0)))
                end = float(sec.get("end", duration_sec or start + 1.0))
                if snap_time_to_grid and duration_sec > 0:
                    start = 0.0 if idx == 0 else snap_time_to_grid(start, downbeats, beats, duration_sec)
                    end = duration_sec if idx == len(payload.sections) - 1 else snap_time_to_grid(end, downbeats, beats, duration_sec)
                if cleaned:
                    start = max(start, cleaned[-1]["end"])
                if end <= start:
                    end = start + 0.5
                cleaned.append(
                    {
                        "id": str(sec.get("id") or f"sec_{idx}"),
                        "label": str(sec.get("label") or "Szakasz").strip(),
                        "raw_label": str(sec.get("raw_label") or sec.get("label") or "custom").strip().lower(),
                        "start": round(start, 3),
                        "end": round(end, 3),
                        "loopable": bool(sec.get("loopable", True)),
                    }
                )
            analysis["sections"] = cleaned

        if payload.stem_roles is not None:
            from analysis.roles import ROLES

            stems = analysis.get("stems") or {}
            current = dict(analysis.get("stem_roles") or {})
            for stem, role in payload.stem_roles.items():
                if stem in stems and role in ROLES:
                    current[stem] = role
            analysis["stem_roles"] = current
            await state_mgr.apply_stem_roles(track_id, current)

        database.save_track_analysis(track_id, analysis)

        if payload.tags is not None:
            database.update_track(track_id, tags=payload.tags)

        await state_mgr.broadcast_event("library_updated")
        return analysis

    @app.post("/api/tracks/{track_id}/analyze")
    async def trigger_track_analysis(track_id: str, _: str = Depends(require_session)) -> dict[str, Any]:
        track = database.get_track(track_id)
        if not track:
            raise HTTPException(status_code=404, detail="Audio not found")
        if track.get("source", "file") != "file":
            raise HTTPException(status_code=400, detail="A stream source (YouTube) cannot be analysed")
        if track["kind"] != "music":
            raise HTTPException(status_code=400, detail="Only music can be analysed")
        enqueued = await analysis_queue.enqueue(track_id)
        return {"enqueued": enqueued, "queue": analysis_queue.queue_snapshot()}

    @app.post("/api/library/reanalyze-all")
    async def reanalyze_all(_: str = Depends(require_session)) -> dict[str, Any]:
        """Queue every music file again (e.g. after the analysis pipeline improved)."""
        count = 0
        for tr in database.list_tracks():
            if tr.get("source", "file") == "file" and tr["kind"] == "music":
                if await analysis_queue.enqueue(tr["id"]):
                    count += 1
        return {"enqueued": count, "queue": analysis_queue.queue_snapshot()}

    @app.post("/api/tracks/{track_id}/split-other")
    async def trigger_split_other(track_id: str, _: str = Depends(require_session)) -> dict[str, Any]:
        """Phase 3: model-free split of the 'other' stem on an already analysed track."""
        track = database.get_track(track_id)
        analysis = database.get_track_analysis(track_id)
        if not track or analysis is None:
            raise HTTPException(status_code=404, detail="Audio not found")
        if track["analysis_status"] != "ready":
            raise HTTPException(status_code=400, detail="Run the analysis first")
        from analysis.split_other import apply_split_to_analysis

        refined = await asyncio.to_thread(
            apply_split_to_analysis,
            analysis,
            track_dir=database.library_dir / track_id,
            track_id=track_id,
            force=True,
        )
        database.save_track_analysis(track_id, refined)
        await state_mgr.broadcast_event("library_updated")
        return {
            "split_status": refined.get("split_status"),
            "stems": refined.get("stems", {}),
            "stem_energies": refined.get("stem_energies", {}),
            "stem_roles": refined.get("stem_roles", {}),
        }

    @app.post("/api/tracks/{track_id}/sam")
    async def trigger_sam_refine(track_id: str, _: str = Depends(require_session)) -> dict[str, Any]:
        """Phase 3: (re)run only the SAM Audio refinement on an already analysed track."""
        track = database.get_track(track_id)
        analysis = database.get_track_analysis(track_id)
        if not track or analysis is None:
            raise HTTPException(status_code=404, detail="Audio not found")
        if track["analysis_status"] != "ready":
            raise HTTPException(status_code=400, detail="Run the analysis first")
        from analysis.sam_split import SamUnavailable, apply_sam_to_analysis

        try:
            refined = await asyncio.to_thread(
                apply_sam_to_analysis,
                analysis,
                track_dir=database.library_dir / track_id,
                track_id=track_id,
                tags=list(track["tags"]),
                force=True,
            )
        except SamUnavailable as exc:
            return {"sam_status": "unavailable", "sam_error": str(exc)[:400], "stems": analysis.get("stems", {})}
        finally:
            if analysis_queue.is_idle():
                await analysis_queue.release_gpu()
        database.save_track_analysis(track_id, refined)
        await state_mgr.broadcast_event("library_updated")
        return {
            "sam_status": refined.get("sam_status"),
            "sam_error": refined.get("sam_error"),
            "stems": refined.get("stems", {}),
        }

    @app.get("/api/analysis/queue")
    def get_analysis_queue(_: str = Depends(require_session)) -> dict[str, Any]:
        return analysis_queue.queue_snapshot()

    # ------------------------------------------------------------------
    # Effect Groups
    # ------------------------------------------------------------------

    @app.post("/api/effects")
    async def create_effect(payload: EffectGroupCreatePayload, _: str = Depends(require_session)) -> dict[str, Any]:
        grp = database.create_effect_group(
            title=payload.title,
            category=payload.category,
            hotkey=payload.hotkey,
            loopable=payload.loopable,
            duck_enabled=payload.duck_enabled,
            favorite=payload.favorite,
            variant_track_ids=payload.variant_track_ids,
        )
        await state_mgr.broadcast_event("library_updated")
        return grp

    @app.patch("/api/effects/{group_id}")
    async def patch_effect(group_id: str, payload: EffectGroupUpdatePayload, _: str = Depends(require_session)) -> dict[str, Any]:
        hotkey_arg: str | None = "__UNSET__"
        if payload.clear_hotkey:
            hotkey_arg = None
        elif payload.hotkey is not None:
            hotkey_arg = payload.hotkey

        updated = database.update_effect_group(
            group_id,
            title=payload.title,
            category=payload.category,
            hotkey=hotkey_arg,
            loopable=payload.loopable,
            duck_enabled=payload.duck_enabled,
            favorite=payload.favorite,
            variant_track_ids=payload.variant_track_ids,
        )
        if not updated:
            raise HTTPException(status_code=404, detail="Effect group not found")
        await state_mgr.broadcast_event("library_updated")
        return updated

    @app.delete("/api/effects/{group_id}")
    async def remove_effect(group_id: str, _: str = Depends(require_session)) -> dict[str, Any]:
        if not database.delete_effect_group(group_id):
            raise HTTPException(status_code=404, detail="Effect group not found")
        await state_mgr.broadcast_event("library_updated")
        return {"ok": True}

    # ------------------------------------------------------------------
    # Scenes
    # ------------------------------------------------------------------

    @app.post("/api/scenes")
    async def create_scene(payload: ScenePayload, _: str = Depends(require_session)) -> dict[str, Any]:
        scene = database.create_scene(
            name=payload.name,
            music=payload.music,
            ambience=payload.ambience,
            loop_effects=payload.loop_effects,
            default_fade_ms=payload.default_fade_ms,
        )
        await state_mgr.broadcast_event("library_updated")
        return scene

    @app.patch("/api/scenes/{scene_id}")
    async def patch_scene(scene_id: str, payload: ScenePayload, _: str = Depends(require_session)) -> dict[str, Any]:
        updated = database.update_scene(
            scene_id,
            name=payload.name,
            music=payload.music,
            ambience=payload.ambience,
            loop_effects=payload.loop_effects,
            default_fade_ms=payload.default_fade_ms,
        )
        if not updated:
            raise HTTPException(status_code=404, detail="Scene not found")
        await state_mgr.broadcast_event("library_updated")
        return updated

    @app.delete("/api/scenes/{scene_id}")
    async def remove_scene(scene_id: str, _: str = Depends(require_session)) -> dict[str, Any]:
        if not database.delete_scene(scene_id):
            raise HTTPException(status_code=404, detail="Scene not found")
        await state_mgr.broadcast_event("library_updated")
        return {"ok": True}

    # ------------------------------------------------------------------
    # Playlists
    # ------------------------------------------------------------------

    def _music_ids(ids: list[str] | None) -> list[str] | None:
        if ids is None:
            return None
        music = {t["id"] for t in database.list_tracks(kind="music")}
        return [str(t) for t in ids if str(t) in music]

    @app.get("/api/playlists")
    def get_playlists(_: str = Depends(require_session)) -> list[dict[str, Any]]:
        return database.list_playlists()

    @app.post("/api/playlists")
    async def post_playlist(payload: PlaylistPayload, _: str = Depends(require_session)) -> dict[str, Any]:
        created = database.create_playlist(name=payload.name, track_ids=_music_ids(payload.track_ids) or [])
        await state_mgr.broadcast_event("library_updated")
        return created

    @app.patch("/api/playlists/{playlist_id}")
    async def patch_playlist(playlist_id: str, payload: PlaylistPayload, _: str = Depends(require_session)) -> dict[str, Any]:
        updated = database.update_playlist(
            playlist_id, name=payload.name if payload.name else None, track_ids=_music_ids(payload.track_ids)
        )
        if not updated:
            raise HTTPException(status_code=404, detail="Playlist not found")
        await state_mgr.broadcast_event("library_updated")
        return updated

    @app.delete("/api/playlists/{playlist_id}")
    async def remove_playlist(playlist_id: str, _: str = Depends(require_session)) -> dict[str, Any]:
        if not database.delete_playlist(playlist_id):
            raise HTTPException(status_code=404, detail="Playlist not found")
        await state_mgr.broadcast_event("library_updated")
        return {"ok": True}

    # ------------------------------------------------------------------
    # WebSocket Endpoint
    # ------------------------------------------------------------------

    @app.websocket("/ws")
    async def websocket_endpoint(
        ws: WebSocket,
        role: str = Query("speaker"),
        code: str = Query(""),
        name: str = Query(""),
    ) -> None:
        if not verify_session_code(code, database):
            await ws.close(code=4401, reason="Invalid session code")
            return
        clean_role = "controller" if role == "controller" else "speaker"
        await ws.accept()
        conn = await state_mgr.register(ws, clean_role, name=name)
        try:
            while True:
                raw = await ws.receive_text()
                msg = json.loads(raw)
                await state_mgr.handle_message(conn, msg)
        except WebSocketDisconnect:
            pass
        except Exception:
            pass
        finally:
            await state_mgr.unregister(conn.client_id)

    # ------------------------------------------------------------------
    # Static Audio & Frontend SPA
    # ------------------------------------------------------------------

    database.library_dir.mkdir(parents=True, exist_ok=True)
    app.mount("/library", StaticFiles(directory=str(database.library_dir)), name="library")

    if WEB_DIST_DIR.exists():
        assets_dir = WEB_DIST_DIR / "assets"
        if assets_dir.exists():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/{full_path:path}")
        def serve_spa(full_path: str) -> Response:
            if full_path.startswith(("api/", "library/", "ws")):
                raise HTTPException(status_code=404)
            candidate = WEB_DIST_DIR / full_path
            if full_path and candidate.is_file():
                return FileResponse(candidate)
            index_file = WEB_DIST_DIR / "index.html"
            if index_file.exists():
                # always revalidate, so open speakers pick up a new build on reload
                return FileResponse(index_file, headers={"Cache-Control": "no-cache"})
            return HTMLResponse("<h1>Citera frontend nincs buildelve</h1>", status_code=200)
    else:
        @app.get("/")
        def root_placeholder() -> JSONResponse:
            return JSONResponse({"message": "Citera API is running. Build the web/ frontend (`npm run build`)."})

    return app


app = create_app()


def _enable_crash_log() -> None:
    """A native crash (in torch/CUDA) kills the process without a Python traceback: dump every
    thread's stack to logs/crash.log so the cause can be found afterwards."""
    import faulthandler
    from datetime import datetime

    log_dir = Path(__file__).resolve().parent.parent / "logs"
    log_dir.mkdir(exist_ok=True)
    fh = open(log_dir / "crash.log", "a", encoding="utf-8")  # kept open for the process lifetime
    fh.write(f"\n=== Citera started {datetime.now():%Y-%m-%d %H:%M:%S} ===\n")
    fh.flush()
    faulthandler.enable(file=fh, all_threads=True)


def run() -> None:
    _enable_crash_log()
    cfg = ServerConfig()
    ssl_kwargs: dict[str, Any] = {}
    scheme = "http"

    if cfg.https_enabled:
        extra = [cfg.public_host] if cfg.public_host else []
        cert_file, key_file = ensure_self_signed_cert(cfg.cert_path, cfg.key_path, extra_hosts=extra)
        ssl_kwargs = {"ssl_certfile": str(cert_file), "ssl_keyfile": str(key_file)}
        scheme = "https"

    ensure_soundpacks_dir(IMPORT_DIR)
    db = app.state.db
    code = db.get_setting("session_code", cfg.default_session_code)
    print(f"\n  Citera server starting ({scheme.upper()}):")
    print(f"  - Local:    {scheme}://localhost:{cfg.port}/?code={code}")
    for ip in detect_lan_ips():
        print(f"  - Network:  {scheme}://{ip}:{cfg.port}/?code={code}")
    if cfg.public_host:
        print(f"  - Public:   {scheme}://{cfg.public_host}:{cfg.port}/?code={code}")
    print(f"  - Session:  {code}\n")

    uvicorn.run(
        "backend.main:app",
        host=cfg.host,
        port=cfg.port,
        reload=False,
        **ssl_kwargs,
    )


if __name__ == "__main__":
    run()
