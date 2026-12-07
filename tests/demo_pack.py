"""Test fixture: a small synthesized RPG library (tracks, effect groups, scenes) – no downloads needed."""

from __future__ import annotations

import math
import random
import shutil
import struct
import uuid
import wave
from pathlib import Path
from typing import Any

from backend.db import Database
from backend.media import ingest_audio_file

# ----------------------------------------------------------------------
# Procedural Demo RPG Soundpack Generator (no external downloads needed)
# ----------------------------------------------------------------------

SAMPLE_RATE = 44100


def _write_stereo_wav(path: Path, samples_l: list[float], samples_r: list[float]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    peak = max(1e-6, max((abs(x) for x in samples_l), default=0.0), max((abs(x) for x in samples_r), default=0.0))
    scale = min(0.88 / peak, 1.0)
    frames = bytearray()
    for l_val, r_val in zip(samples_l, samples_r):
        il = max(-32767, min(32767, int(l_val * scale * 32767)))
        ir = max(-32767, min(32767, int(r_val * scale * 32767)))
        frames.extend(struct.pack("<hh", il, ir))

    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(bytes(frames))


def _synth_tavern_music(duration_s: float = 17.1428) -> tuple[list[float], list[float]]:
    """Warm plucked D-Dorian tavern loop at ~112 BPM."""
    n = int(SAMPLE_RATE * duration_s)
    left = [0.0] * n
    right = [0.0] * n
    beat_s = 60.0 / 112.0
    chords = [
        [146.83, 220.00, 261.63, 329.63],  # Dm7
        [130.81, 196.00, 246.94, 293.66],  # C6/G
        [116.54, 174.61, 220.00, 293.66],  # Bbmaj7
        [130.81, 196.00, 261.63, 329.63],  # C
    ]
    melody = [587.33, 523.25, 440.00, 523.25, 659.25, 587.33, 493.88, 440.00]
    total_beats = int(round(duration_s / beat_s))

    for beat in range(total_beats):
        t0 = int(beat * beat_s * SAMPLE_RATE)
        chord = chords[(beat // 4) % len(chords)]
        # Bass on beats 0, 2
        if beat % 2 == 0:
            bass_freq = chord[0] * 0.5
            dur = int(min(n - t0, SAMPLE_RATE * 0.9))
            for i in range(dur):
                t = i / SAMPLE_RATE
                env = math.exp(-t * 3.5) * (1.0 - math.exp(-t * 80.0))
                val = 0.45 * env * (math.sin(2 * math.pi * bass_freq * t) + 0.3 * math.sin(4 * math.pi * bass_freq * t))
                idx = (t0 + i) % n
                left[idx] += val
                right[idx] += val
        # Plucked chord arpeggio
        note_freq = chord[(beat % 4)]
        dur = int(SAMPLE_RATE * 0.65)
        for i in range(dur):
            t = i / SAMPLE_RATE
            env = math.exp(-t * 5.2) * (1.0 - math.exp(-t * 140.0))
            val = 0.25 * env * (
                math.sin(2 * math.pi * note_freq * t)
                + 0.45 * math.sin(4 * math.pi * note_freq * t)
                + 0.18 * math.sin(6 * math.pi * note_freq * t)
            )
            idx = (t0 + i) % n
            left[idx] += val * 0.85
            right[idx] += val * 1.15
        # Soft melody note
        if beat % 2 == 0:
            m_freq = melody[(beat // 2) % len(melody)]
            dur_m = int(SAMPLE_RATE * 0.8)
            for i in range(dur_m):
                t = i / SAMPLE_RATE
                env = math.exp(-t * 3.8) * (1.0 - math.exp(-t * 90.0))
                val = 0.22 * env * math.sin(2 * math.pi * m_freq * t)
                idx = (t0 + i) % n
                left[idx] += val * 1.1
                right[idx] += val * 0.9
    return left, right


def _synth_combat_music(duration_s: float = 16.0) -> tuple[list[float], list[float]]:
    """Driving 120 BPM low percussion + epic fifths pulse."""
    n = int(SAMPLE_RATE * duration_s)
    left = [0.0] * n
    right = [0.0] * n
    beat_s = 0.5
    roots = [110.0, 110.0, 130.81, 98.0]  # A2, A2, C3, G2
    total_beats = int(duration_s / beat_s)

    for beat in range(total_beats):
        t0 = int(beat * beat_s * SAMPLE_RATE)
        root = roots[(beat // 4) % len(roots)]
        # Heavy war drum hit
        for i in range(int(SAMPLE_RATE * 0.35)):
            t = i / SAMPLE_RATE
            freq = 95.0 * math.exp(-t * 14.0) + 42.0
            env = math.exp(-t * 9.5)
            val = 0.55 * env * math.sin(2 * math.pi * freq * t)
            idx = (t0 + i) % n
            left[idx] += val
            right[idx] += val
        # Brass-like fifth pulse on bars
        if beat % 2 == 0:
            for i in range(int(SAMPLE_RATE * 0.9)):
                t = i / SAMPLE_RATE
                env = math.sin(math.pi * min(1.0, t / 0.9)) ** 0.8
                sig = (
                    math.sin(2 * math.pi * root * t)
                    + 0.6 * math.sin(2 * math.pi * root * 1.5 * t)
                    + 0.35 * math.sin(2 * math.pi * root * 2.0 * t)
                )
                val = 0.24 * env * sig
                idx = (t0 + i) % n
                left[idx] += val * 0.92
                right[idx] += val * 1.08
    return left, right


def _synth_grief_music(duration_s: float = 16.0) -> tuple[list[float], list[float]]:
    """Slow, melancholic pad and soft piano tones in A minor."""
    n = int(SAMPLE_RATE * duration_s)
    left = [0.0] * n
    right = [0.0] * n
    chords = [
        [220.0, 261.63, 329.63],  # Am
        [174.61, 220.0, 261.63],  # F
        [196.0, 246.94, 293.66],  # G
        [164.81, 196.0, 246.94],  # Em
    ]
    bar_n = n // len(chords)
    for c_idx, chord in enumerate(chords):
        start = c_idx * bar_n
        for i in range(bar_n):
            t = i / SAMPLE_RATE
            env = math.sin(math.pi * i / bar_n) ** 0.7
            val = sum(math.sin(2 * math.pi * f * t) for f in chord) * 0.14 * env
            idx = start + i
            left[idx] += val * 0.95
            right[idx] += val * 1.05
    return left, right


def _synth_ambience(kind_name: str, seed: int, duration_s: float = 10.0) -> tuple[list[float], list[float]]:
    rng = random.Random(seed)
    n = int(SAMPLE_RATE * duration_s)
    left = [0.0] * n
    right = [0.0] * n
    lp_l = lp_r = 0.0
    bp_l = bp_r = 0.0

    for i in range(n):
        t = i / SAMPLE_RATE
        wl = rng.uniform(-1.0, 1.0)
        wr = rng.uniform(-1.0, 1.0)

        if kind_name == "rain":
            lp_l = 0.82 * lp_l + 0.18 * wl
            lp_r = 0.82 * lp_r + 0.18 * wr
            mod = 0.85 + 0.15 * math.sin(2 * math.pi * t / duration_s)
            left[i] = lp_l * 0.45 * mod
            right[i] = lp_r * 0.45 * mod
        elif kind_name == "fire":
            lp_l = 0.96 * lp_l + 0.04 * wl
            lp_r = 0.96 * lp_r + 0.04 * wr
            crackle_l = wl * 0.6 if rng.random() < 0.0025 else 0.0
            crackle_r = wr * 0.6 if rng.random() < 0.0025 else 0.0
            left[i] = lp_l * 0.7 + crackle_l
            right[i] = lp_r * 0.7 + crackle_r
        elif kind_name == "crowd":
            lp_l = 0.94 * lp_l + 0.06 * wl
            lp_r = 0.94 * lp_r + 0.06 * wr
            bp_l = 0.85 * bp_l + 0.15 * (lp_l - wl * 0.1)
            bp_r = 0.85 * bp_r + 0.15 * (lp_r - wr * 0.1)
            swell = 0.75 + 0.25 * math.sin(2 * math.pi * 2 * t / duration_s)
            left[i] = bp_l * 0.65 * swell
            right[i] = bp_r * 0.65 * swell
        elif kind_name == "forest":
            lp_l = 0.95 * lp_l + 0.05 * wl
            lp_r = 0.95 * lp_r + 0.05 * wr
            wind = 0.5 + 0.5 * math.sin(2 * math.pi * t / duration_s)
            drone = 0.08 * math.sin(2 * math.pi * 73.42 * t)
            left[i] = lp_l * (0.25 + 0.3 * wind) + drone
            right[i] = lp_r * (0.25 + 0.3 * wind) + drone
        else:  # battle wind
            lp_l = 0.91 * lp_l + 0.09 * wl
            lp_r = 0.91 * lp_r + 0.09 * wr
            gust = 0.4 + 0.6 * (0.5 + 0.5 * math.sin(2 * math.pi * 2 * t / duration_s))
            left[i] = lp_l * 0.55 * gust
            right[i] = lp_r * 0.55 * gust

    return left, right


def _synth_sfx(effect_type: str, variant: int = 0) -> tuple[list[float], list[float]]:
    rng = random.Random(1000 + variant * 73)
    if effect_type == "sword":
        dur = 0.75
        n = int(SAMPLE_RATE * dur)
        left, right = [0.0] * n, [0.0] * n
        base_f = [1420.0, 1680.0, 1260.0][variant % 3]
        for i in range(n):
            t = i / SAMPLE_RATE
            whoosh = rng.uniform(-1, 1) * math.exp(-((t - 0.08) ** 2) / 0.002) * 0.45
            clang = math.exp(-t * 7.5) * (
                math.sin(2 * math.pi * base_f * t)
                + 0.7 * math.sin(2 * math.pi * base_f * 1.41 * t)
                + 0.4 * math.sin(2 * math.pi * base_f * 2.13 * t)
            ) * (1.0 if t > 0.05 else 0.0)
            val = whoosh + 0.45 * clang
            left[i] = val * 0.95
            right[i] = val * 1.05
        return left, right

    if effect_type == "shield":
        dur = 0.65
        n = int(SAMPLE_RATE * dur)
        left, right = [0.0] * n, [0.0] * n
        f0 = 150.0 + variant * 25.0
        for i in range(n):
            t = i / SAMPLE_RATE
            thud = math.exp(-t * 14.0) * math.sin(2 * math.pi * f0 * math.exp(-t * 4.0) * t)
            wood = rng.uniform(-1, 1) * math.exp(-t * 28.0) * 0.5
            left[i] = right[i] = thud * 0.8 + wood
        return left, right

    if effect_type == "arrows":
        dur = 1.1
        n = int(SAMPLE_RATE * dur)
        left, right = [0.0] * n, [0.0] * n
        for k in range(5):
            offset = int((0.05 + k * 0.16) * SAMPLE_RATE)
            pan = 0.3 + 0.4 * (k / 4.0)
            for i in range(int(0.28 * SAMPLE_RATE)):
                if offset + i >= n:
                    break
                t = i / SAMPLE_RATE
                env = math.exp(-((t - 0.09) ** 2) / 0.002)
                sig = rng.uniform(-1, 1) * 0.35 * env + math.sin(2 * math.pi * (900 - t * 2400) * t) * 0.12 * env
                left[offset + i] += sig * (1.0 - pan * 0.5)
                right[offset + i] += sig * (0.5 + pan * 0.5)
        return left, right

    if effect_type == "wardrums":
        dur = 2.0
        n = int(SAMPLE_RATE * dur)
        left, right = [0.0] * n, [0.0] * n
        for beat_t in [0.0, 0.5, 0.75, 1.0, 1.5]:
            offset = int(beat_t * SAMPLE_RATE)
            for i in range(int(0.38 * SAMPLE_RATE)):
                if offset + i >= n:
                    break
                t = i / SAMPLE_RATE
                freq = 88.0 * math.exp(-t * 12.0) + 46.0
                val = 0.8 * math.exp(-t * 8.5) * math.sin(2 * math.pi * freq * t)
                left[offset + i] += val
                right[offset + i] += val
        return left, right

    if effect_type == "heartbeat":
        dur = 1.2
        n = int(SAMPLE_RATE * dur)
        left, right = [0.0] * n, [0.0] * n
        for pulse_t, amp in [(0.0, 0.9), (0.28, 0.65)]:
            offset = int(pulse_t * SAMPLE_RATE)
            for i in range(int(0.22 * SAMPLE_RATE)):
                if offset + i >= n:
                    break
                t = i / SAMPLE_RATE
                val = amp * math.exp(-t * 18.0) * math.sin(2 * math.pi * 52.0 * t)
                left[offset + i] += val
                right[offset + i] += val
        return left, right

    if effect_type == "fireball":
        dur = 1.4
        n = int(SAMPLE_RATE * dur)
        left, right = [0.0] * n, [0.0] * n
        lp = 0.0
        for i in range(n):
            t = i / SAMPLE_RATE
            w = rng.uniform(-1, 1)
            lp = 0.92 * lp + 0.08 * w
            boom = math.exp(-t * 3.2) * (lp * 0.9 + 0.35 * math.sin(2 * math.pi * (65.0 - variant * 8) * t))
            left[i] = boom * 0.95
            right[i] = boom * 1.05
        return left, right

    if effect_type == "heal":
        dur = 1.3
        n = int(SAMPLE_RATE * dur)
        left, right = [0.0] * n, [0.0] * n
        for i in range(n):
            t = i / SAMPLE_RATE
            env = math.sin(math.pi * min(1.0, t / dur)) ** 0.7 * math.exp(-t * 1.4)
            sig = (
                math.sin(2 * math.pi * 523.25 * t)
                + 0.7 * math.sin(2 * math.pi * 659.25 * t)
                + 0.5 * math.sin(2 * math.pi * 783.99 * t)
                + 0.3 * math.sin(2 * math.pi * 1046.5 * t)
            )
            left[i] = right[i] = sig * 0.25 * env
        return left, right

    if effect_type == "horn":
        dur = 1.8
        n = int(SAMPLE_RATE * dur)
        left, right = [0.0] * n, [0.0] * n
        for i in range(n):
            t = i / SAMPLE_RATE
            env = math.sin(math.pi * min(1.0, t / dur)) ** 0.55
            f = 146.83 * (1.0 - 0.04 * math.exp(-t * 8.0))
            sig = (
                math.sin(2 * math.pi * f * t)
                + 0.65 * math.sin(2 * math.pi * f * 2 * t)
                + 0.35 * math.sin(2 * math.pi * f * 3 * t)
            )
            left[i] = right[i] = sig * 0.35 * env
        return left, right

    # door creak
    dur = 1.4
    n = int(SAMPLE_RATE * dur)
    left, right = [0.0] * n, [0.0] * n
    for i in range(n):
        t = i / SAMPLE_RATE
        f = 220.0 + 90.0 * math.sin(2 * math.pi * 1.8 * t)
        env = math.sin(math.pi * t / dur)
        sig = math.sin(2 * math.pi * f * t + 1.5 * math.sin(2 * math.pi * 42.0 * t))
        left[i] = right[i] = sig * 0.35 * env
    return left, right


def generate_demo_pack(db: Database) -> dict[str, Any]:
    """Create a complete synthesized RPG demo pack (tracks, effect groups, and scenes)."""
    existing_tracks = {t["title"]: t for t in db.list_tracks()}
    temp_dir = db.library_dir / "_demo_tmp"
    temp_dir.mkdir(parents=True, exist_ok=True)
    created_tracks = 0
    created_effects = 0
    created_scenes = 0

    def ensure_demo_track(
        title: str,
        kind: str,
        tags: list[str],
        loopable: bool,
        synth_fn: Any,
    ) -> dict[str, Any]:
        nonlocal created_tracks
        if title in existing_tracks:
            return existing_tracks[title]
        wav_path = temp_dir / f"{uuid.uuid4().hex[:8]}.wav"
        l_ch, r_ch = synth_fn()
        _write_stereo_wav(wav_path, l_ch, r_ch)
        track = ingest_audio_file(
            db=db,
            source_path=wav_path,
            original_filename=f"{title}.wav",
            title=title,
            kind=kind,
            tags=tags,
            loopable=loopable,
        )
        existing_tracks[title] = track
        created_tracks += 1
        return track

    try:
        # Music
        t_tavern = ensure_demo_track("Kocsmazene", "music", ["vidám", "kelta", "kocsma"], True, _synth_tavern_music)
        t_battle = ensure_demo_track("Harci zene", "music", ["epikus", "feszült", "harc"], True, _synth_combat_music)
        t_grief = ensure_demo_track("Gyászos dallam", "music", ["melankolikus", "gyász"], True, _synth_grief_music)

        # Ambience
        t_rain = ensure_demo_track("Eső az ablakon", "ambience", ["eső", "környezet"], True, lambda: _synth_ambience("rain", 11))
        t_fire = ensure_demo_track("Kandalló", "ambience", ["tűz", "kocsma"], True, lambda: _synth_ambience("fire", 22))
        t_crowd = ensure_demo_track("Tömeg", "ambience", ["kocsma", "város"], True, lambda: _synth_ambience("crowd", 33))
        t_forest = ensure_demo_track("Sötét erdő", "ambience", ["erdő", "éjjel", "feszült"], True, lambda: _synth_ambience("forest", 44))
        t_wind = ensure_demo_track("Szél és csatazaj", "ambience", ["harc", "szél", "epikus"], True, lambda: _synth_ambience("battle", 55))

        # Effect tracks & groups
        existing_groups = {g["title"]: g for g in db.list_effect_groups()}

        def ensure_demo_effect(
            title: str,
            category: str,
            hotkey: str | None,
            loopable: bool,
            duck_enabled: bool,
            favorite: bool,
            variants: list[tuple[str, Any]],
        ) -> dict[str, Any]:
            nonlocal created_effects
            if title in existing_groups:
                return existing_groups[title]
            v_ids: list[str] = []
            for v_name, fn in variants:
                tr = ensure_demo_track(v_name, "sfx", [category.lower(), "demo"], loopable, fn)
                v_ids.append(tr["id"])
            grp = db.create_effect_group(
                title=title,
                category=category,
                hotkey=hotkey,
                loopable=loopable,
                duck_enabled=duck_enabled,
                favorite=favorite,
                variant_track_ids=v_ids,
            )
            existing_groups[title] = grp
            created_effects += 1
            return grp

        ensure_demo_effect(
            "Kardcsapás", "Harc", "1", False, True, True,
            [
                ("Kardcsapás #1", lambda: _synth_sfx("sword", 0)),
                ("Kardcsapás #2", lambda: _synth_sfx("sword", 1)),
                ("Kardcsapás #3", lambda: _synth_sfx("sword", 2)),
            ],
        )
        ensure_demo_effect(
            "Pajzsütés", "Harc", "2", False, True, False,
            [
                ("Pajzsütés #1", lambda: _synth_sfx("shield", 0)),
                ("Pajzsütés #2", lambda: _synth_sfx("shield", 1)),
            ],
        )
        ensure_demo_effect("Nyílzápor", "Harc", "3", False, True, False, [("Nyílzápor", lambda: _synth_sfx("arrows", 0))])
        g_drums = ensure_demo_effect("Harci dobok", "Harc", "4", True, False, True, [("Harci dobok", lambda: _synth_sfx("wardrums", 0))])
        ensure_demo_effect(
            "Tűzlabda", "Mágia", "5", False, True, True,
            [
                ("Tűzlabda #1", lambda: _synth_sfx("fireball", 0)),
                ("Tűzlabda #2", lambda: _synth_sfx("fireball", 1)),
            ],
        )
        ensure_demo_effect("Gyógyítás", "Mágia", "6", False, True, False, [("Gyógyítás", lambda: _synth_sfx("heal", 0))])
        g_door = ensure_demo_effect("Ajtó nyikorgás", "Környezet", "7", True, False, False, [("Ajtó nyikorgás", lambda: _synth_sfx("door", 0))])
        ensure_demo_effect("Kürt", "Város", "8", False, True, True, [("Kürt", lambda: _synth_sfx("horn", 0))])
        g_heart = ensure_demo_effect("Szívverés", "Szörnyek", "0", True, False, True, [("Szívverés", lambda: _synth_sfx("heartbeat", 0))])

        # Sample Scenes
        existing_scenes = {s["name"]: s for s in db.list_scenes()}
        demo_scenes = [
            (
                "Kocsma éjjel",
                {"track_id": t_tavern["id"], "volume": 0.75},
                [
                    {"track_id": t_rain["id"], "volume": 0.65},
                    {"track_id": t_fire["id"], "volume": 0.50},
                    {"track_id": t_crowd["id"], "volume": 0.35},
                ],
                [{"group_id": g_door["id"], "volume": 0.35}],
                4000,
            ),
            (
                "Rajtaütés",
                {"track_id": t_battle["id"], "volume": 0.85},
                [{"track_id": t_wind["id"], "volume": 0.55}],
                [{"group_id": g_drums["id"], "volume": 0.65}],
                4000,
            ),
            (
                "Erdei les",
                None,
                [
                    {"track_id": t_forest["id"], "volume": 0.72},
                    {"track_id": t_rain["id"], "volume": 0.45},
                ],
                [{"group_id": g_heart["id"], "volume": 0.48}],
                5000,
            ),
            (
                "Főellenség",
                {"track_id": t_battle["id"], "volume": 0.95},
                [{"track_id": t_wind["id"], "volume": 0.7}],
                [{"group_id": g_drums["id"], "volume": 0.78}],
                2500,
            ),
            (
                "Gyász",
                {"track_id": t_grief["id"], "volume": 0.75},
                [{"track_id": t_rain["id"], "volume": 0.52}],
                [],
                6000,
            ),
        ]
        for s_name, music, ambience, loop_fx, fade_ms in demo_scenes:
            if s_name not in existing_scenes:
                db.create_scene(
                    name=s_name,
                    music=music,
                    ambience=ambience,
                    loop_effects=loop_fx,
                    default_fade_ms=fade_ms,
                )
                created_scenes += 1
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)

    return {
        "created_tracks": created_tracks,
        "created_effects": created_effects,
        "created_scenes": created_scenes,
    }
