"""End-to-end GPU analysis pipeline orchestrator for Citera Phase 2."""

from __future__ import annotations

import json
import time
from dataclasses import fields
from pathlib import Path
from typing import Any, Callable

from analysis.beats import analyze_beats
from analysis.models import AnalysisResult, save_analysis_json
from analysis.roles import suggest_roles
from analysis.sam_split import apply_sam_to_analysis
from analysis.split_other import apply_split_to_analysis
from analysis.sections import analyze_sections
from analysis.stems import separate_stems
from analysis.tagging import analyze_tags

ProgressCallback = Callable[[str, int], None]


def run_track_analysis(
    *,
    track_id: str,
    track_dir: Path,
    audio_path: Path,
    duration_ms: int,
    existing_tags: list[str] | None = None,
    on_progress: ProgressCallback | None = None,
    defer_sam: bool = False,
) -> dict[str, Any]:
    """Run full Phase 2 GPU analysis on a music track and persist analysis.json + tags.json.

    ``defer_sam``: skip the slow SAM instrument separation (sam_status "pending"); run
    :func:`refine_track_analysis` later to add it.
    """
    t_start = time.perf_counter()

    def report(step: str, pct: int) -> None:
        if on_progress:
            on_progress(step, pct)

    # Instrument separation is mandatory: fail before overwriting a previous analysis
    from analysis.sam_split import ensure_sam_available

    ensure_sam_available()

    result = AnalysisResult(
        status="analyzing",
        step="stems",
        progress=5,
        duration_ms=duration_ms,
    )
    save_analysis_json(track_dir, result.to_dict())

    report("stems", 10)
    try:
        stems, stem_energies = separate_stems(audio_path, track_dir, track_id)
    except Exception as exc:
        # the SAM model kept loaded from the previous song may leave too little VRAM: free it and retry once
        from analysis.sam_split import release_sam, sam_loaded

        if not (sam_loaded() and "out of memory" in str(exc).lower()):
            raise
        release_sam()
        stems, stem_energies = separate_stems(audio_path, track_dir, track_id)
    result.stems = stems
    result.stem_energies = stem_energies
    result.progress = 55
    result.step = "beats"
    save_analysis_json(track_dir, result.to_dict())

    report("beats", 55)
    bpm, beats, downbeats = analyze_beats(audio_path)
    result.bpm = bpm
    result.beats = beats
    result.downbeats = downbeats
    result.progress = 72
    result.step = "sections"
    save_analysis_json(track_dir, result.to_dict())

    report("sections", 72)
    duration_sec = (duration_ms / 1000.0) if duration_ms > 0 else 0.0
    sections = analyze_sections(
        audio_path,
        beats=beats,
        downbeats=downbeats,
        duration_sec=duration_sec,
    )
    result.sections = sections
    result.progress = 86
    result.step = "tagging"
    save_analysis_json(track_dir, result.to_dict())

    report("tagging", 86)
    tag_info = analyze_tags(audio_path, stem_energies)
    result.style_tags = tag_info["style_tags"]
    result.instrument_tags = tag_info["instrument_tags"]
    result.mood_tags = tag_info["mood_tags"]
    result.valence = tag_info["valence"]
    result.arousal = tag_info["arousal"]

    if defer_sam:
        # SAM runs later, alone on the GPU (it does not fit next to the other models in 16 GB):
        # the song is usable now with its 6 stems; refine_track_analysis() adds the instruments
        result.sam_status = "pending"
        result.split_status = "none"
        result.stem_roles = suggest_roles(result.stems, result.stem_energies)
        _add_features(result, track_dir, report)
    else:
        result.step = "sam"
        result.progress = 92
        save_analysis_json(track_dir, result.to_dict())
        report("sam", 92)
        tags = list(tag_info["ai_tags"]) + list(existing_tags or [])
        refined = _sam_and_split(result.to_dict(), track_dir=track_dir, track_id=track_id, tags=tags, report=report)
        for key in ("stems", "stem_energies", "sam_status", "sam_error", "sam_stems", "split_status", "stem_roles"):
            setattr(result, key, refined.get(key, getattr(result, key)))
        _add_features(result, track_dir, report)

    result.status = "ready"
    result.step = "done"
    result.progress = 100
    result.analysis_time_sec = round(time.perf_counter() - t_start, 2)
    final_dict = result.to_dict()
    save_analysis_json(track_dir, final_dict)

    # Update tags.json preserving user manual tags alongside ai_tags
    tags_file = track_dir / "tags.json"
    tags_payload: dict[str, Any] = {}
    if tags_file.exists():
        try:
            tags_payload = json.loads(tags_file.read_text(encoding="utf-8"))
        except Exception:
            tags_payload = {}
    manual_tags = list(existing_tags or tags_payload.get("tags", []))
    combined = list(manual_tags)
    for t in tag_info["ai_tags"]:
        if t not in combined:
            combined.append(t)
    tags_payload["tags"] = combined
    tags_payload["ai_tags"] = tag_info["ai_tags"]
    tags_file.write_text(json.dumps(tags_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    report("done", 100)
    return {
        "analysis": final_dict,
        "ai_tags": tag_info["ai_tags"],
        "merged_tags": combined,
    }


def _add_features(result: AnalysisResult, track_dir: Path, report: Callable[[str, int], None]) -> None:
    """Busyness / brightness per stem and chroma (Energia + Szín use them live)."""
    from analysis.features import analyze_features

    result.step = "features"
    result.progress = 97
    save_analysis_json(track_dir, result.to_dict())
    report("features", 97)
    feats = analyze_features(track_dir, result.stems)
    result.stem_activity = feats["stem_activity"]
    result.chroma = feats["chroma"]


def _sam_and_split(
    analysis: dict[str, Any], *, track_dir: Path, track_id: str, tags: list[str], report: Callable[[str, int], None]
) -> dict[str, Any]:
    """SAM refinement of a dominant 'other' stem, else the model-free split; then stem roles."""
    from backend.config import load_presets

    adaptive = load_presets().get("adaptive", {})
    sam_threshold = float(adaptive.get("sam_other_energy_threshold", 0.35))
    refined = apply_sam_to_analysis(analysis, track_dir=track_dir, track_id=track_id, tags=tags, threshold=sam_threshold)
    report("split", 95)
    if refined.get("sam_status") in ("done", "off"):
        # instruments were separated by SAM (or separation is switched off): 'other' stays one stem, no bands
        refined["split_status"] = "skipped"
    else:
        split_min = float(adaptive.get("split_other_min_share", 0.15))
        refined = apply_split_to_analysis(refined, track_dir=track_dir, track_id=track_id, min_share=split_min)
    refined["stem_roles"] = suggest_roles(refined["stems"], refined["stem_energies"], existing=refined.get("stem_roles"))
    return refined


def refine_track_analysis(
    *, track_id: str, track_dir: Path, tags: list[str], on_progress: ProgressCallback | None = None
) -> dict[str, Any]:
    """Second pass for a song analysed with ``defer_sam``: SAM instruments (or the split), roles, features.

    The song stays playable meanwhile; analysis.json is replaced only when everything is done.
    """
    from analysis.models import load_analysis_json

    def report(step: str, pct: int) -> None:
        if on_progress:
            on_progress(step, pct)

    t_start = time.perf_counter()
    analysis = load_analysis_json(track_dir)
    if analysis.get("status") != "ready" or not analysis.get("stems"):
        raise RuntimeError("Run the analysis first")
    report("sam", 10)
    refined = _sam_and_split(dict(analysis), track_dir=track_dir, track_id=track_id, tags=tags, report=report)
    known = {f.name for f in fields(AnalysisResult)}
    result = AnalysisResult(**{k: v for k, v in refined.items() if k in known})
    _add_features(result, track_dir, report)
    result.status = "ready"
    result.step = "done"
    result.progress = 100
    result.analysis_time_sec = round(float(analysis.get("analysis_time_sec") or 0) + time.perf_counter() - t_start, 2)
    final = result.to_dict()
    save_analysis_json(track_dir, final)
    report("done", 100)
    return final
