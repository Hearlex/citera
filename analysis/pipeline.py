"""End-to-end GPU analysis pipeline orchestrator for Citera Phase 2."""

from __future__ import annotations

import json
import time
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
) -> dict[str, Any]:
    """Run full Phase 2 GPU analysis on a music track and persist analysis.json + tags.json."""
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

    # Phase 3: SAM Audio refinement of a dominant 'other' stem (orchestral music)
    result.step = "sam"
    result.progress = 92
    save_analysis_json(track_dir, result.to_dict())
    report("sam", 92)
    from backend.config import load_presets

    sam_threshold = float(load_presets().get("adaptive", {}).get("sam_other_energy_threshold", 0.35))
    refined = apply_sam_to_analysis(
        result.to_dict(),
        track_dir=track_dir,
        track_id=track_id,
        tags=list(tag_info["ai_tags"]) + list(existing_tags or []),
        threshold=sam_threshold,
    )
    result.stems = refined["stems"]
    result.stem_energies = refined["stem_energies"]
    result.sam_status = refined.get("sam_status", "skipped")
    result.sam_error = refined.get("sam_error")
    result.sam_stems = refined.get("sam_stems", [])

    # Model-free split of a still-dominant 'other' stem (harmonic/percussive + bands)
    result.step = "split"
    result.progress = 95
    save_analysis_json(track_dir, result.to_dict())
    report("split", 95)
    if result.sam_status in ("done", "off"):
        # instruments were separated by SAM (or separation is switched off): 'other' stays one stem, no bands
        result.split_status = "skipped"
    else:
        split_min = float(load_presets().get("adaptive", {}).get("split_other_min_share", 0.15))
        refined = apply_split_to_analysis(result.to_dict(), track_dir=track_dir, track_id=track_id, min_share=split_min)
        result.stems = refined["stems"]
        result.stem_energies = refined["stem_energies"]
        result.split_status = refined.get("split_status", "skipped")
    result.stem_roles = suggest_roles(result.stems, result.stem_energies, existing=refined.get("stem_roles"))

    # Busyness / brightness per stem and chroma (Energia + Szín use them live)
    result.step = "features"
    result.progress = 97
    save_analysis_json(track_dir, result.to_dict())
    report("features", 97)
    from analysis.features import analyze_features

    feats = analyze_features(track_dir, result.stems)
    result.stem_activity = feats["stem_activity"]
    result.chroma = feats["chroma"]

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
