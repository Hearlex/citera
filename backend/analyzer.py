"""Asynchronous sequential GPU background analysis queue."""

from __future__ import annotations

import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from analysis.pipeline import run_track_analysis
from backend.db import Database
from backend.ws import StateManager

logger = logging.getLogger(__name__)


class AnalysisQueue:
    """Runs Phase 2 GPU analysis jobs one at a time in the background."""

    def __init__(self, db: Database, state_mgr: StateManager) -> None:
        self.db = db
        self.state_mgr = state_mgr
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._pending_ids: set[str] = set()
        self._active_id: str | None = None
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="citera-gpu")
        self._worker_task: asyncio.Task[Any] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    def start(self) -> None:
        if self._worker_task is None or self._worker_task.done():
            self._loop = asyncio.get_running_loop()
            self._worker_task = asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        if self._worker_task and not self._worker_task.done():
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass
        self._executor.shutdown(wait=False, cancel_futures=True)

    def is_idle(self) -> bool:
        return self._active_id is None and self._queue.empty()

    async def release_gpu(self) -> None:
        """Free the SAM model kept loaded between queued songs (frees ~10 GB of VRAM)."""
        from analysis.sam_split import release_sam

        loop = self._loop or asyncio.get_running_loop()
        await loop.run_in_executor(self._executor, release_sam)

    def queue_snapshot(self) -> dict[str, Any]:
        return {
            "active_track_id": self._active_id,
            "pending_track_ids": sorted(self._pending_ids),
        }

    async def enqueue(self, track_id: str) -> bool:
        track = self.db.get_track(track_id)
        if not track or track["kind"] != "music" or track.get("source", "file") != "file":
            return False
        if track_id == self._active_id or track_id in self._pending_ids:
            return True

        self.start()
        self._pending_ids.add(track_id)
        self.db.set_track_analysis_state(
            track_id, status="pending", step="queued", progress=0, error=""
        )
        await self._queue.put(track_id)
        await self.state_mgr.broadcast_event(
            "analysis_progress",
            {"track_id": track_id, "status": "pending", "step": "queued", "progress": 0},
        )
        await self.state_mgr.broadcast_event("library_updated")
        return True

    async def _run_loop(self) -> None:
        while True:
            track_id = await self._queue.get()
            self._pending_ids.discard(track_id)
            self._active_id = track_id
            try:
                await self._process_track(track_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Analysis worker error for %s: %s", track_id, exc)
            finally:
                self._active_id = None
                self._queue.task_done()
            if self._queue.empty():
                await self.release_gpu()

    async def _process_track(self, track_id: str) -> None:
        track = self.db.get_track(track_id)
        if not track:
            return

        track_dir = self.db.library_dir / track_id
        orig_rel = track.get("original_path") or track.get("ogg_path")
        audio_path = self.db.library_dir / orig_rel
        if not audio_path.exists():
            ogg_rel = track.get("ogg_path")
            audio_path = self.db.library_dir / ogg_rel
        if not audio_path.exists():
            self.db.set_track_analysis_state(
                track_id, status="error", step="", progress=0, error="Audio file not found"
            )
            await self.state_mgr.broadcast_event("library_updated")
            return

        self.db.set_track_analysis_state(
            track_id, status="analyzing", step="stems", progress=5, error=""
        )
        await self.state_mgr.broadcast_event(
            "analysis_progress",
            {"track_id": track_id, "status": "analyzing", "step": "stems", "progress": 5},
        )
        await self.state_mgr.broadcast_event("library_updated")

        loop = self._loop or asyncio.get_running_loop()

        def on_progress(step: str, pct: int) -> None:
            self.db.set_track_analysis_state(
                track_id, status="analyzing", step=step, progress=pct, error=""
            )
            loop.call_soon_threadsafe(
                lambda s=step, p=pct: asyncio.create_task(
                    self.state_mgr.broadcast_event(
                        "analysis_progress",
                        {"track_id": track_id, "status": "analyzing", "step": s, "progress": p},
                    )
                )
            )

        try:
            res = await loop.run_in_executor(
                self._executor,
                lambda: run_track_analysis(
                    track_id=track_id,
                    track_dir=track_dir,
                    audio_path=audio_path,
                    duration_ms=track["duration_ms"],
                    existing_tags=track["tags"],
                    on_progress=on_progress,
                ),
            )
            merged_tags = res.get("merged_tags", track["tags"])
            self.db.update_track(track_id, tags=merged_tags)
            self.db.set_track_analysis_state(
                track_id, status="ready", step="done", progress=100, error=""
            )
            await self.state_mgr.broadcast_event(
                "analysis_progress",
                {"track_id": track_id, "status": "ready", "step": "done", "progress": 100},
            )
            await self.state_mgr.broadcast_event("library_updated")
        except Exception as exc:
            err_msg = str(exc)[:300]
            logger.exception("GPU analysis failed for %s: %s", track_id, err_msg)
            self.db.set_track_analysis_state(
                track_id, status="error", step="error", progress=0, error=err_msg
            )
            await self.state_mgr.broadcast_event(
                "analysis_progress",
                {"track_id": track_id, "status": "error", "step": "error", "progress": 0, "error": err_msg},
            )
            await self.state_mgr.broadcast_event("library_updated")
