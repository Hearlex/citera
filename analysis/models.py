"""Data contracts and helpers for Citera Phase 2/3 audio analysis."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


CANONICAL_SECTION_LABELS = {
    "intro": "Intro",
    "verse": "Verse",
    "chorus": "Chorus",
    "refrain": "Chorus",
    "refrén": "Chorus",
    "bridge": "Bridge",
    "híd": "Bridge",
    "outro": "Outro",
    "inst": "Instrumental",
    "instrumental": "Instrumental",
    "solo": "Solo",
    "break": "Break",
    "pre-chorus": "Pre-chorus",
    "silence": "Silence",
}

# Labels, roles and tags written by earlier (Hungarian) versions: shown in English, files are not rewritten
LEGACY_LABELS = {
    "Refrén": "Chorus",
    "Híd": "Bridge",
    "Hangszeres": "Instrumental",
    "Szóló": "Solo",
    "Előrefrén": "Pre-chorus",
    "Csend": "Silence",
    "Szakasz": "Section",
    "Teljes": "Full",
}
LEGACY_TAGS = {
    "dob": "drums",
    "basszus": "bass",
    "gitár": "guitar",
    "zongora": "piano",
    "ének": "vocals",
    "zenekari": "orchestral",
}


def english_label(label: str) -> str:
    return LEGACY_LABELS.get(label, label)


def english_tags(tags: list[str]) -> list[str]:
    out: list[str] = []
    for t in tags:
        en = LEGACY_TAGS.get(t, t)
        if en not in out:
            out.append(en)
    return out


def map_section_label(raw_label: str) -> str:
    """Normalize SongFormer/MSAF labels into the UI section labels."""
    key = raw_label.strip().lower()
    if key in CANONICAL_SECTION_LABELS:
        return CANONICAL_SECTION_LABELS[key]
    for k, v in CANONICAL_SECTION_LABELS.items():
        if k in key:
            return v
    return raw_label.strip().capitalize() or "Section"


@dataclass
class SectionItem:
    id: str
    label: str
    raw_label: str
    start: float
    end: float
    loopable: bool = True


@dataclass
class AnalysisResult:
    version: int = 2
    status: str = "none"  # none | pending | analyzing | ready | error
    step: str = ""
    progress: int = 0
    error: str | None = None
    duration_ms: int = 0
    analysis_time_sec: float | None = None
    bpm: float | None = None
    beats: list[float] = field(default_factory=list)
    downbeats: list[float] = field(default_factory=list)
    sections: list[dict[str, Any]] = field(default_factory=list)
    stems: dict[str, str] = field(default_factory=dict)
    stem_energies: dict[str, float] = field(default_factory=dict)
    style_tags: list[str] = field(default_factory=list)
    instrument_tags: list[str] = field(default_factory=list)
    mood_tags: list[str] = field(default_factory=list)
    valence: float | None = None
    arousal: float | None = None
    sam_status: str = "none"  # none | pending (deferred, runs later) | skipped | unavailable | done | no_match
    sam_error: str | None = None
    sam_stems: list[str] = field(default_factory=list)
    split_status: str = "none"  # none | skipped | done | no_gain | error
    stem_roles: dict[str, str] = field(default_factory=dict)  # stem -> rhythm|low|melody|harmony|texture
    # per-second time series (analysis.features): busyness/brightness per stem, chroma of the harmony
    stem_activity: dict[str, Any] = field(default_factory=dict)
    chroma: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def load_analysis_json(track_dir: Path) -> dict[str, Any]:
    path = track_dir / "analysis.json"
    if not path.exists():
        return AnalysisResult().to_dict()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        base = AnalysisResult().to_dict()
        base.update(data)
        for sec in base.get("sections") or []:
            if isinstance(sec, dict) and isinstance(sec.get("label"), str):
                sec["label"] = english_label(sec["label"])
        for key in ("tags", "instrument_tags"):
            if isinstance(base.get(key), list):
                base[key] = english_tags(base[key])
        return base
    except Exception:
        return AnalysisResult().to_dict()


def save_analysis_json(track_dir: Path, data: dict[str, Any]) -> None:
    track_dir.mkdir(parents=True, exist_ok=True)
    (track_dir / "analysis.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
