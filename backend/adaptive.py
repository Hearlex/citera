"""Phase 3 – adaptive music timeline (server-authoritative, deterministic).

The music item of a deck carries an ``adaptive`` block.  Playback is described by
an ordered list of *epochs*; each epoch says: "from server time ``from_ms`` play
section ``section_id`` starting at buffer position ``pos`` (seconds) with
playback ``rate``; when a section ends continue with the next section of
``order`` (cyclically)".  A ``final`` epoch stops at the end of its section.

Every speaker runs the exact same algorithm (``web/src/audio/sequencer.ts``),
so positions agree across speakers without streaming any position data.
Any change that alters the future (tempo, order, jumps, endings) is applied by
appending a new epoch – the past is never rewritten.
"""

from __future__ import annotations

import math
from typing import Any

EPS = 1e-3
MIN_RATE = 0.5
MAX_RATE = 1.5

DEFAULT_ADAPTIVE_PRESETS: dict[str, Any] = {
    "mood_ramp_bars": 1.5,
    "jump_crossfade_ms": 90,
    "loop_crossfade_ms": 40,
    "loop_tail_ms": 220,
    "abrupt_end_bars": 2,
    "abrupt_end_fade_ms": 350,
    "manual_tempo_range": [0.8, 1.2],
}

# Mood axes (UX redesign): each slider does ONE clearly audible thing.
#   energy – how many layers play and how hard they drive (vertical layering)
#   space  – reverb size/amount + stereo width (close room -> vast hall)
#   color  – tilt EQ: dark (muffled, warm lows) <-> bright (airy highs)
#   focus  – background (melody back, room for the narrator's voice) <-> foreground
# energy.layers: role -> [fade-in start, fade-in end, floor gain below start]
DEFAULT_MOOD_MAPPING: dict[str, Any] = {
    # Alapállás = the original song: Energia 1 (top), Tér 0 (bottom), Szín 0.5, Fókusz 0.5.
    # There every stem gain is 1 and every effect is off.  Three-value ranges are
    # [bottom, middle, top] for the two-way faders (Szín, Fókusz).
    "energy": {
        "layers": {
            "melody": [0.0, 0.15, 0.8],
            "harmony": [0.0, 0.35, 0.3],
            "texture": [0.0, 0.3, 0.45],
            "low": [0.15, 0.5, 0.0],
            "rhythm": [0.4, 0.85, 0.0],
        },
        "drive_boost": [1.0, 1.0],
        # low energy: gently squashed dynamics; full energy: untouched (ratio 1 = off)
        "compressor_ratio": [2.5, 1.0],
        "tempo_factor": [1.0, 1.0],
        # busiest / brightest stems of a section drop out first (onset density + brightness)
        "activity_gate": {"span": 0.8, "width": 0.25, "onset_weight": 0.65},
    },
    "space": {"reverb_wet": [0.0, 0.6], "hall_mix": [0.0, 1.0], "stereo_width": [1.0, 1.35], "predelay_ms": [5, 45]},
    # prefer_tone: below the 1st value minor-leaning sections are preferred, above the 2nd major-leaning ones
    "color": {
        "lowshelf_db": [4.0, 0.0, -2.0],
        "highshelf_db": [-10.0, 0.0, 4.0],
        "lowpass_hz": [4500, 20000],
        "lowpass_until": 0.4,
        "prefer_tone": [0.2, 0.8],
    },
    "focus": {"melody_gain": [0.55, 1.0, 1.3], "others_gain": [1.0, 1.0, 0.8], "speech_cut_db": [-7.0, 0.0, 0.0]},
}

# Alapállás: the original song, untouched
DEFAULT_MOOD: dict[str, float] = {"energy": 1.0, "space": 0.0, "color": 0.5, "focus": 0.5}

# Helyszín palettes: one click sets all four faders to a clearly different sound
DEFAULT_PLACES: list[dict[str, Any]] = [
    {"id": "kocsma", "name": "Tavern", "energy": 0.85, "space": 0.2, "color": 0.65, "focus": 0.5},
    {"id": "tabortuz", "name": "Campfire", "energy": 0.3, "space": 0.05, "color": 0.6, "focus": 0.75},
    {"id": "erdo_ejjel", "name": "Night forest", "energy": 0.35, "space": 0.3, "color": 0.15, "focus": 0.2},
    {"id": "barlang", "name": "Cave", "energy": 0.45, "space": 0.95, "color": 0.2, "focus": 0.35},
    {"id": "kripta", "name": "Crypt", "energy": 0.1, "space": 0.65, "color": 0.05, "focus": 0.1},
    {"id": "templom", "name": "Temple", "energy": 0.4, "space": 0.9, "color": 0.8, "focus": 0.6},
    {"id": "tronterem", "name": "Throne room", "energy": 0.75, "space": 0.7, "color": 0.85, "focus": 0.8},
    {"id": "hegycsucs", "name": "Mountain peak", "energy": 0.6, "space": 0.75, "color": 0.95, "focus": 0.5},
    {"id": "csatater", "name": "Battlefield", "energy": 1.0, "space": 0.45, "color": 0.5, "focus": 0.9},
]

SILENT_STEM_SHARE = 0.002
TONE_NEUTRAL = 0.15  # |tone| below this: neither clearly minor nor major

# Krumhansl–Kessler key profiles (C major / C minor)
_KK_MAJOR = (6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88)
_KK_MINOR = (6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17)

MOOD_KEYS = ("energy", "space", "color", "focus")


def clamp01(v: Any) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 0.0
    if math.isnan(f):
        return 0.0
    return max(0.0, min(1.0, f))


def lerp(pair: list[float] | tuple[float, ...], t: float) -> float:
    """Two values: bottom→top.  Three values: bottom→middle→top (like MusicVoice.ts)."""
    if len(pair) == 3:
        lo, mid, hi = (float(x) for x in pair)
        return lo + (mid - lo) * t * 2 if t <= 0.5 else mid + (hi - mid) * (t - 0.5) * 2
    a, b = float(pair[0]), float(pair[1])
    return a + (b - a) * t


# ---------------------------------------------------------------------------
# Mood → tempo
# ---------------------------------------------------------------------------


def initial_mood(valence: float | None = None, arousal: float | None = None) -> dict[str, float]:
    """Every song starts in Alapállás: it sounds exactly like the original file."""
    return dict(DEFAULT_MOOD)


def normalize_mood(mood: dict[str, Any] | None) -> dict[str, float]:
    """Mood in the current axes; values from the old four sliders are converted."""
    mood = dict(mood or {})
    if "energy" not in mood and any(k in mood for k in ("intensity", "tension", "emotion", "size")):
        i, t, e = clamp01(mood.get("intensity", 0.6)), clamp01(mood.get("tension", 0)), clamp01(mood.get("emotion", 0))
        mood = {"energy": 0.7 * i + 0.3 * t, "space": 0.3 + 0.4 * e, "color": 0.6 - 0.25 * e - 0.2 * t, "focus": 0.7}
    return {k: round(clamp01(mood.get(k, DEFAULT_MOOD[k])), 3) for k in MOOD_KEYS}


def compute_rate(mood: dict[str, float], manual_tempo: float, mapping: dict[str, Any] | None = None) -> float:
    """Tempo is the manual slider; the mapping may let energy push it a little (default: no)."""
    m = mapping or DEFAULT_MOOD_MAPPING
    energy_tf = (m.get("energy") or {}).get("tempo_factor", [1.0, 1.0])
    rate = float(manual_tempo) * lerp(energy_tf, clamp01(mood.get("energy", DEFAULT_MOOD["energy"])))
    return round(max(MIN_RATE, min(MAX_RATE, rate)), 4)


# ---------------------------------------------------------------------------
# Per-section features (from the per-second series of analysis.features)
# ---------------------------------------------------------------------------


def _window_slice(series_len: int, hop: float, start: float, end: float) -> tuple[int, int]:
    a = max(0, int(math.floor(start / hop)))
    b = min(series_len, max(a + 1, int(math.ceil(end / hop))))
    return a, b


def _pearson(x: list[float], y: tuple[float, ...]) -> float:
    n = len(x)
    mx, my = sum(x) / n, sum(y) / n
    num = sum((a - mx) * (b - my) for a, b in zip(x, y))
    den = math.sqrt(sum((a - mx) ** 2 for a in x) * sum((b - my) ** 2 for b in y))
    return num / den if den > 1e-12 else 0.0


def chroma_tone(chroma: list[float]) -> tuple[float, str | None]:
    """Minor (-1) … major (+1) leaning of a 12-bin chroma vector, plus the clear mode if any."""
    if len(chroma) != 12 or sum(chroma) <= 1e-9:
        return 0.0, None
    best_major = max(_pearson(chroma, tuple(_KK_MAJOR[(i - k) % 12] for i in range(12))) for k in range(12))
    best_minor = max(_pearson(chroma, tuple(_KK_MINOR[(i - k) % 12] for i in range(12))) for k in range(12))
    tone = math.tanh((best_major - best_minor) * 8.0)
    mode = "major" if tone > TONE_NEUTRAL else "minor" if tone < -TONE_NEUTRAL else None
    return round(tone, 3), mode


def section_tones(sections: list[dict[str, Any]], chroma: dict[str, Any] | None) -> None:
    """Adds ``tone`` / ``mode`` to every section in place (no-op without chroma)."""
    frames = (chroma or {}).get("frames") or []
    hop = float((chroma or {}).get("hop") or 1.0)
    for s in sections:
        if not frames:
            s.setdefault("tone", 0.0)
            s.setdefault("mode", None)
            continue
        a, b = _window_slice(len(frames), hop, s["start"], s["end"])
        acc = [0.0] * 12
        for fr in frames[a:b]:
            for i, v in enumerate(fr[:12]):
                acc[i] += float(v)
        s["tone"], s["mode"] = chroma_tone(acc)


def section_features(sections: list[dict[str, Any]], activity: dict[str, Any] | None, stems: dict[str, Any]) -> dict[str, dict[str, list[float]]]:
    """Per section, per stem: [loudness, onsets per second, brightness Hz] for the live Energia gate."""
    out: dict[str, dict[str, list[float]]] = {}
    for s in sections:
        per: dict[str, list[float]] = {}
        for stem, ser in (activity or {}).items():
            if stem not in stems:
                continue
            hop = float(ser.get("hop") or 1.0)
            rms = ser.get("rms") or []
            if not rms:
                continue
            a, b = _window_slice(len(rms), hop, s["start"], s["end"])
            r = [float(v) for v in rms[a:b]]
            on = [float(v) for v in (ser.get("onsets") or [])[a:b]]
            cen = [float(v) for v in (ser.get("centroid") or [])[a:b]]
            loud = math.sqrt(sum(v * v for v in r) / len(r)) if r else 0.0
            dens = sum(on) / len(on) if on else 0.0
            wsum = sum(r[: len(cen)])
            bright = sum(c * w for c, w in zip(cen, r)) / wsum if wsum > 1e-9 else 0.0
            per[stem] = [round(loud, 5), round(dens, 3), round(bright, 1)]
        out[s["id"]] = per
    return out


def effective_order(adaptive: dict[str, Any]) -> list[str]:
    """The section order the timeline follows right now: the Szín fader prefers minor or major sections.

    Dark colour keeps the minor-leaning (and neutral) sections, bright colour the major-leaning ones.
    If no section matches, the plain order is kept.
    """
    order = list(adaptive.get("order") or [])
    lo, hi = adaptive.get("prefer_tone") or DEFAULT_MOOD_MAPPING["color"]["prefer_tone"]
    color = normalize_mood(adaptive.get("mood"))["color"]
    if lo < color < hi:
        return order
    want = "minor" if color <= lo else "major"
    avoid = "major" if want == "minor" else "minor"
    modes = {s["id"]: s.get("mode") for s in adaptive.get("sections", [])}
    if not any(modes.get(sid) == want for sid in order):
        return order
    kept = [sid for sid in order if modes.get(sid) != avoid]
    return kept or order


# ---------------------------------------------------------------------------
# Building the adaptive block
# ---------------------------------------------------------------------------


def normalize_sections(sections: list[dict[str, Any]] | None, duration_sec: float) -> list[dict[str, Any]]:
    """Sorted, non-overlapping playable sections.  Falls back to one full-length section."""
    out: list[dict[str, Any]] = []
    for idx, s in enumerate(sorted(sections or [], key=lambda x: float(x.get("start", 0)))):
        start = max(0.0, float(s.get("start", 0)))
        end = float(s.get("end", start))
        if duration_sec > 0:
            end = min(end, duration_sec)
        if out:
            start = max(start, out[-1]["end"])
        if end - start < 0.05:
            continue
        out.append(
            {
                "id": str(s.get("id") or f"sec_{idx}"),
                "label": str(s.get("label") or "Szakasz"),
                "start": round(start, 4),
                "end": round(end, 4),
                "loopable": bool(s.get("loopable", True)),
            }
        )
    if not out:
        out = [{"id": "full", "label": "Full", "start": 0.0, "end": round(max(duration_sec, 0.1), 4), "loopable": True}]
    return out


QUIET_LABELS = ("csend", "silence")
EDGE_LABELS = ("intro", "outro", "csend", "silence")


def default_target_section(sections: list[dict[str, Any]]) -> str:
    """Csúcspont default: first chorus, else a loopable middle section."""
    for s in sections:
        if s["label"].lower() in ("refrén", "chorus"):
            return s["id"]
    middle = [s for s in sections if s["label"].lower() not in EDGE_LABELS]
    loopable = [s for s in middle if s.get("loopable")]
    pick = (loopable or middle or sections)[len(loopable or middle or sections) // 2]
    return pick["id"]


def build_adaptive(
    *,
    analysis: dict[str, Any] | None,
    duration_ms: int,
    start_ms: int,
    mapping: dict[str, Any] | None = None,
) -> dict[str, Any]:
    analysis = analysis or {}
    ready = analysis.get("status") == "ready"
    duration_sec = max(0.1, duration_ms / 1000.0)
    sections = normalize_sections(analysis.get("sections") if ready else None, duration_sec)
    mood = initial_mood(analysis.get("valence"), analysis.get("arousal")) if ready else dict(DEFAULT_MOOD)
    tempo = 1.0
    rate = compute_rate(mood, tempo, mapping) if ready else 1.0
    stems = dict(analysis.get("stems") or {}) if ready else {}
    energies = dict(analysis.get("stem_energies") or {}) if ready else {}
    if energies:
        # silent stems (e.g. 'guitar' in a song without guitar) only cost memory on the speakers
        audible = {k: v for k, v in stems.items() if energies.get(k, 1.0) >= SILENT_STEM_SHARE}
        if audible:
            stems = audible
    from analysis.roles import lead_from_roles, suggest_roles

    roles = suggest_roles(stems, energies, existing=analysis.get("stem_roles")) if stems else {}
    if ready:
        section_tones(sections, analysis.get("chroma"))
    order = [s["id"] for s in sections]
    target = default_target_section(sections)
    color_map = (mapping or {}).get("color") or {}
    adaptive = {
        "enabled": ready and len(sections) > 0,
        "duration_sec": round(duration_sec, 4),
        "bpm": analysis.get("bpm") if ready else None,
        "downbeats": [round(float(d), 4) for d in (analysis.get("downbeats") or [])] if ready else [],
        "sections": sections,
        "order": order,
        "selected_section_id": target,
        "mood": mood,
        "tempo": tempo,
        "rate": rate,
        "stems": stems,
        "stem_energies": energies,
        "stem_roles": roles,
        "lead_stem": lead_from_roles(roles, energies) if roles else None,
        "stem_mutes": {},
        "section_features": section_features(sections, analysis.get("stem_activity"), stems) if ready else {},
        "prefer_tone": list(color_map.get("prefer_tone") or DEFAULT_MOOD_MAPPING["color"]["prefer_tone"]),
        "epochs": [],
        "loop_section_id": None,
        "end": None,
    }
    eff = effective_order(adaptive)
    first = eff[0] if eff else order[0]
    first_sec = next(s for s in sections if s["id"] == first)
    adaptive["epochs"] = [
        {"from_ms": int(start_ms), "section_id": first, "pos": first_sec["start"], "rate": rate, "final": False, "order": eff, "loop": None}
    ]
    return adaptive


def restart_timeline(adaptive: dict[str, Any], start_ms: int) -> None:
    secs = {s["id"]: s for s in adaptive["sections"]}
    eff = effective_order(adaptive)
    first = next((sid for sid in eff if sid in secs), adaptive["sections"][0]["id"])
    adaptive["epochs"] = [
        {
            "from_ms": int(start_ms),
            "section_id": first,
            "pos": secs[first]["start"],
            "rate": adaptive["rate"],
            "final": False,
            "order": eff,
            "loop": adaptive.get("loop_section_id"),
        }
    ]
    adaptive["end"] = None


# ---------------------------------------------------------------------------
# Deterministic sequencer (mirrors web/src/audio/sequencer.ts)
# ---------------------------------------------------------------------------


def _section_map(adaptive: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {s["id"]: s for s in adaptive["sections"]}


def next_section_id(
    adaptive: dict[str, Any], current_id: str, order: list[str] | None = None, loop: str | None = None
) -> str:
    secs = _section_map(adaptive)
    if loop and loop == current_id and loop in secs:
        return current_id  # section loop: repeat until switched off
    order = [sid for sid in (order if order is not None else adaptive["order"]) if sid in secs] or [adaptive["sections"][0]["id"]]
    if current_id in order:
        return order[(order.index(current_id) + 1) % len(order)]
    return order[0]


def _active_epoch(adaptive: dict[str, Any], t_ms: float) -> dict[str, Any]:
    epochs = adaptive["epochs"]
    current = epochs[0]
    for ep in epochs:
        if ep["from_ms"] <= t_ms:
            current = ep
        else:
            break
    return current


def locate(adaptive: dict[str, Any], t_ms: float) -> dict[str, Any]:
    """Where is the playhead at server time ``t_ms``?

    Returns ``{section_id, pos, rate, ended}``.
    """
    secs = _section_map(adaptive)
    ep = _active_epoch(adaptive, t_ms)
    rate = float(ep["rate"])
    sid = ep["section_id"]
    pos = float(ep["pos"])
    if t_ms <= ep["from_ms"]:
        return {"section_id": sid, "pos": pos, "rate": rate, "ended": False}
    remaining = (t_ms - ep["from_ms"]) / 1000.0 * rate  # buffer seconds to advance
    guard = 0
    while guard < 100000:
        guard += 1
        sec = secs.get(sid) or adaptive["sections"][0]
        left = sec["end"] - pos
        if remaining < left - 1e-9:
            return {"section_id": sid, "pos": pos + remaining, "rate": rate, "ended": False}
        if ep.get("final"):
            return {"section_id": sid, "pos": sec["end"], "rate": rate, "ended": True}
        remaining -= max(left, 0.0)
        sid = next_section_id(adaptive, sid, ep.get("order"), ep.get("loop"))
        pos = secs[sid]["start"]
    return {"section_id": sid, "pos": pos, "rate": rate, "ended": False}


def pass_end_ms(adaptive: dict[str, Any], t_ms: float) -> float | None:
    """Server time when the current pass through the section order finishes (the song's end).

    Used by playlists to move on to the next song.  ``None`` while a section loop is on
    (the song repeats until the loop is switched off).
    """
    secs = _section_map(adaptive)
    ep = _active_epoch(adaptive, t_ms)
    if ep.get("loop") or adaptive.get("loop_section_id"):
        return None
    loc = locate(adaptive, t_ms)
    if loc["ended"]:
        return t_ms
    order = [sid for sid in (ep.get("order") or adaptive["order"]) if sid in secs]
    sid = loc["section_id"]
    left = secs[sid]["end"] - loc["pos"]
    if not ep.get("final") and sid in order:
        for later in order[order.index(sid) + 1 :]:
            left += secs[later]["end"] - secs[later]["start"]
    return t_ms + max(0.0, left) / float(loc["rate"] or 1.0) * 1000.0


def next_bar_time(adaptive: dict[str, Any], t_ms: float) -> tuple[float, dict[str, Any]]:
    """Server time of the next downbeat (or section boundary) after ``t_ms``."""
    loc = locate(adaptive, t_ms)
    if loc["ended"]:
        return t_ms, loc
    sec = _section_map(adaptive)[loc["section_id"]]
    pos = loc["pos"]
    rate = loc["rate"]
    target = sec["end"]
    for d in adaptive.get("downbeats") or []:
        if pos + EPS < d < sec["end"] - EPS:
            target = d
            break
    if adaptive.get("bpm"):
        bar = 240.0 / float(adaptive["bpm"])
        if target - pos > 1.5 * bar:
            # No detected downbeat nearby (e.g. ambient intro): use a bar grid from the last known downbeat
            anchor = sec["start"]
            for d in adaptive.get("downbeats") or []:
                if sec["start"] <= d <= pos:
                    anchor = d
            k = math.floor((pos - anchor) / bar + EPS) + 1
            target = min(sec["end"], anchor + k * bar)
    t_bar = t_ms + (target - pos) / rate * 1000.0
    return t_bar, {"section_id": loc["section_id"], "pos": target, "rate": rate}


def _prune_epochs(adaptive: dict[str, Any], now: float) -> None:
    epochs = adaptive["epochs"]
    keep_from = 0
    for i, ep in enumerate(epochs):
        if ep["from_ms"] <= now - 5000:
            keep_from = i
    adaptive["epochs"] = epochs[keep_from:]


def _append_epoch(adaptive: dict[str, Any], epoch: dict[str, Any], now: float) -> None:
    # every epoch snapshots the section loop, so changing it never rewrites the past
    epoch.setdefault("loop", None if epoch.get("final") else adaptive.get("loop_section_id"))
    epochs = [e for e in adaptive["epochs"] if e["from_ms"] < epoch["from_ms"]]
    epochs.append(epoch)
    adaptive["epochs"] = epochs
    _prune_epochs(adaptive, now)


def rebase_continuous(adaptive: dict[str, Any], at_ms: float, now: float, *, final: bool = False) -> None:
    """New epoch continuing exactly where the playhead is (seamless): used for tempo / order changes."""
    loc = locate(adaptive, at_ms)
    if loc["ended"]:
        return
    _append_epoch(
        adaptive,
        {
            "from_ms": int(at_ms),
            "section_id": loc["section_id"],
            "pos": round(loc["pos"], 5),
            "rate": adaptive["rate"],
            "final": final or bool(_active_epoch(adaptive, at_ms).get("final")),
            "order": effective_order(adaptive),
        },
        now,
    )


def jump_to_section(adaptive: dict[str, Any], section_id: str, now: float, lead_ms: int, *, final: bool = False) -> int:
    """Jump at the next bar boundary. Returns the server time of the jump."""
    secs = _section_map(adaptive)
    if section_id not in secs:
        raise KeyError(section_id)
    t_bar, _ = next_bar_time(adaptive, now + lead_ms)
    _append_epoch(
        adaptive,
        {"from_ms": int(t_bar), "section_id": section_id, "pos": secs[section_id]["start"], "rate": adaptive["rate"], "final": final, "order": effective_order(adaptive)},
        now,
    )
    adaptive["end"] = None if not final else adaptive.get("end")
    return int(t_bar)


def find_outro(adaptive: dict[str, Any]) -> dict[str, Any]:
    outros = [s for s in adaptive["sections"] if s["label"].lower() == "outro"]
    if outros:
        return outros[-1]
    audible = [s for s in adaptive["sections"] if s["label"].lower() not in QUIET_LABELS]
    return (audible or adaptive["sections"])[-1]


def plan_musical_ending(adaptive: dict[str, Any], now: float, lead_ms: int) -> dict[str, int]:
    """'Zenei lezárás': at the next bar go to the outro and stop at its end."""
    outro = find_outro(adaptive)
    loc = locate(adaptive, now + lead_ms)
    rate = adaptive["rate"]
    if loc["section_id"] == outro["id"]:
        at = int(now + lead_ms)
        rebase_continuous(adaptive, at, now, final=True)
        stop_at = int(at + (outro["end"] - loc["pos"]) / rate * 1000.0)
    else:
        at = jump_to_section(adaptive, outro["id"], now, lead_ms, final=True)
        stop_at = int(at + (outro["end"] - outro["start"]) / rate * 1000.0)
    adaptive["end"] = {"mode": "outro", "at_ms": at, "stop_at_ms": stop_at, "fade_ms": 120}
    return adaptive["end"]


def plan_abrupt_ending(adaptive: dict[str, Any], now: float, lead_ms: int, presets: dict[str, Any] | None = None) -> dict[str, int]:
    """'Hirtelen vég': at the next bar jump to the last bars of the song, then short fade."""
    p = {**DEFAULT_ADAPTIVE_PRESETS, **(presets or {})}
    bars = int(p["abrupt_end_bars"])
    audible = [s for s in adaptive["sections"] if s["label"].lower() not in QUIET_LABELS] or adaptive["sections"]
    duration = audible[-1]["end"]
    downbeats = [d for d in adaptive.get("downbeats") or [] if d < duration - 0.5]
    if len(downbeats) > bars:
        target = downbeats[-bars]
    elif adaptive.get("bpm"):
        target = max(0.0, duration - bars * 240.0 / float(adaptive["bpm"]))
    else:
        target = max(0.0, duration - 4.0)
    sec = next((s for s in adaptive["sections"] if s["start"] - EPS <= target < s["end"]), adaptive["sections"][-1])
    t_bar, _ = next_bar_time(adaptive, now + lead_ms)
    rate = adaptive["rate"]
    _append_epoch(
        adaptive,
        {"from_ms": int(t_bar), "section_id": sec["id"], "pos": round(target, 4), "rate": rate, "final": True, "order": list(adaptive["order"])},
        now,
    )
    stop_at = int(t_bar + (sec["end"] - target) / rate * 1000.0)
    adaptive["end"] = {"mode": "abrupt", "at_ms": int(t_bar), "stop_at_ms": stop_at, "fade_ms": int(p["abrupt_end_fade_ms"])}
    return adaptive["end"]
