"""Musical roles for stems – the mood sliders act on roles, not instrument names.

That way any instrumentation works: a rattle can be 'rhythm', a drone 'low',
a flute 'melody', a synth pad 'harmony', crickets 'texture'.
"""

from __future__ import annotations

from typing import Any

ROLES = ("rhythm", "low", "melody", "harmony", "texture")

ROLE_LABELS_HU = {
    "rhythm": "Rhythm",
    "low": "Low",
    "melody": "Melody",
    "harmony": "Harmony",
    "texture": "Texture",
}

NAME_ROLES: dict[str, str] = {
    "drums": "rhythm",
    "other_perc": "rhythm",
    "bass": "low",
    "other_low": "low",
    "vocals": "melody",
    "piano": "harmony",
    "guitar": "harmony",
    "other": "harmony",
    "other_mid": "harmony",
    "strings": "harmony",
    "brass": "harmony",
    "woodwinds": "harmony",
    "choir": "harmony",
    "other_high": "texture",
}

# stems that can carry the tune when there are no vocals
MELODY_CANDIDATES = ("piano", "guitar", "other_mid", "other", "strings", "woodwinds", "brass", "choir", "other_high")


def suggest_roles(
    stems: dict[str, Any],
    energies: dict[str, float] | None,
    existing: dict[str, str] | None = None,
) -> dict[str, str]:
    """Role per stem. Manually set roles in ``existing`` win; others are suggested."""
    energies = energies or {}
    existing = {k: v for k, v in (existing or {}).items() if k in stems and v in ROLES}
    roles: dict[str, str] = {}
    for name in stems:
        if name in existing:
            roles[name] = existing[name]
        elif name == "vocals":
            # quiet vocals (humming, distant chant) work better as texture than as the lead
            roles[name] = "melody" if energies.get("vocals", 0.0) >= 0.08 else "texture"
        else:
            roles[name] = NAME_ROLES.get(name, "texture")

    if not any(r == "melody" for r in roles.values()):
        candidates = [s for s in MELODY_CANDIDATES if s in stems and s not in existing]
        if candidates:
            roles[max(candidates, key=lambda s: energies.get(s, 0.0))] = "melody"
    return roles


def lead_from_roles(roles: dict[str, str], energies: dict[str, float] | None) -> str | None:
    melody = [s for s, r in roles.items() if r == "melody"]
    if not melody:
        return None
    energies = energies or {}
    return max(melody, key=lambda s: energies.get(s, 0.0))
