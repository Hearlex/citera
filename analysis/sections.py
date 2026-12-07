"""Music structure (section) segmentation using ASLP-lab/SongFormer on CUDA."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
import torch

from analysis.models import map_section_label

os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")


def _patch_conformer_for_transformers5(conformer: Any) -> None:
    """Adapt MuQ/MusicFM conformer encoders to transformers 5.x BaseModelOutput."""
    from transformers.masking_utils import create_bidirectional_mask
    from transformers.modeling_outputs import BaseModelOutput

    conformer.config._attn_implementation = "eager"

    def forward_with_hidden(hidden_states: torch.Tensor, attention_mask: torch.Tensor | None = None, **kwargs: Any) -> BaseModelOutput:
        if attention_mask is not None:
            expand_attention_mask = attention_mask.unsqueeze(-1).repeat(1, 1, hidden_states.shape[2])
            hidden_states[~expand_attention_mask] = 0.0
        attention_mask = create_bidirectional_mask(
            config=conformer.config,
            inputs_embeds=hidden_states,
            attention_mask=attention_mask,
        )
        hidden_states = conformer.dropout(hidden_states)
        rel_pos = conformer.embed_positions(hidden_states) if conformer.embed_positions is not None else None
        all_hidden = [hidden_states]
        for layer in conformer.layers:
            hidden_states = layer(
                hidden_states,
                attention_mask=attention_mask,
                relative_position_embeddings=rel_pos,
            )
            all_hidden.append(hidden_states)
        hidden_states = conformer.layer_norm(hidden_states)
        all_hidden[-1] = hidden_states
        return BaseModelOutput(last_hidden_state=hidden_states, hidden_states=tuple(all_hidden))

    conformer.forward = forward_with_hidden


def snap_time_to_grid(
    t: float,
    downbeats: list[float],
    beats: list[float],
    duration_sec: float,
) -> float:
    """Snap a boundary time to the nearest downbeat (or beat fallback)."""
    if t <= 0.6:
        return 0.0
    if duration_sec - t <= 0.6:
        return round(duration_sec, 3)

    if downbeats:
        db_arr = np.asarray(downbeats, dtype=np.float64)
        idx = int(np.argmin(np.abs(db_arr - t)))
        if abs(float(db_arr[idx]) - t) <= 1.6:
            return round(float(db_arr[idx]), 3)

    if beats:
        b_arr = np.asarray(beats, dtype=np.float64)
        idx = int(np.argmin(np.abs(b_arr - t)))
        if abs(float(b_arr[idx]) - t) <= 0.8:
            return round(float(b_arr[idx]), 3)

    return round(t, 3)


def _evict_modules(prefixes: tuple[str, ...]) -> None:
    """Remove cached top-level modules (and their submodules) that several HF repos share by name."""
    for k in list(sys.modules.keys()):
        if any(k == p or k.startswith(f"{p}.") for p in prefixes):
            sys.modules.pop(k, None)


def analyze_sections(
    audio_path: Path,
    *,
    beats: list[float],
    downbeats: list[float],
    duration_sec: float,
) -> list[dict[str, Any]]:
    """Segment track into sections (Intro, Verse, Chorus, Bridge, Outro) aligned to downbeats."""
    from huggingface_hub import snapshot_download
    from safetensors.torch import load_file

    with tempfile.TemporaryDirectory() as tmpdir:
        wav_path = Path(tmpdir) / "sf_24k.wav"
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(audio_path), "-ac", "1", "-ar", "24000", str(wav_path)],
            capture_output=True,
            check=True,
            timeout=90,
        )
        waveform, _ = sf.read(str(wav_path), dtype="float32")

    actual_dur = max(duration_sec, len(waveform) / 24000.0)

    sf_dir = snapshot_download(
        repo_id="ASLP-lab/SongFormer",
        ignore_patterns=["SongFormer.pt", "SongFormer.safetensors"],
    )
    inserted = False
    if sf_dir not in sys.path:
        sys.path.insert(0, sf_dir)
        inserted = True
    os.environ["SONGFORMER_LOCAL_DIR"] = sf_dir

    # Other model repos (e.g. music2emo) also ship top-level `model` / `utils` packages.
    # Drop any cached copy so SongFormer imports its own.
    _evict_modules(("model", "utils", "configuration_songformer", "modeling_songformer"))

    try:
        from configuration_songformer import SongFormerConfig  # type: ignore[import-not-found]
        from modeling_songformer import SongFormerModel  # type: ignore[import-not-found]

        cfg = SongFormerConfig.from_pretrained(sf_dir)
        model = SongFormerModel(cfg)
        sd = load_file(os.path.join(sf_dir, "model.safetensors"))
        model.load_state_dict(sd, strict=False)
        _patch_conformer_for_transformers5(model.muq.model.conformer)
        _patch_conformer_for_transformers5(model.musicfm.conformer)

        device = "cuda" if torch.cuda.is_available() else "cpu"
        model = model.to(device).eval()
        with torch.no_grad():
            raw_segments = model(waveform.astype(np.float32))

        del model
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    finally:
        if inserted and sf_dir in sys.path:
            sys.path.remove(sf_dir)
        for mod_name in list(sys.modules.keys()):
            mod = sys.modules.get(mod_name)
            mod_file = getattr(mod, "__file__", "") or ""
            if sf_dir in mod_file:
                sys.modules.pop(mod_name, None)
        _evict_modules(("model", "utils"))

    if not raw_segments:
        return [
            {
                "id": "sec_0",
                "label": "Verse",
                "raw_label": "verse",
                "start": 0.0,
                "end": round(actual_dur, 3),
                "loopable": True,
            }
        ]

    # Snap boundaries to downbeat/beat grid & merge adjacent duplicates/micro-segments
    snapped: list[dict[str, Any]] = []
    for idx, seg in enumerate(raw_segments):
        raw_label = str(seg.get("label", "verse")).strip().lower()
        label = map_section_label(raw_label)
        start = 0.0 if idx == 0 else snap_time_to_grid(float(seg.get("start", 0.0)), downbeats, beats, actual_dur)
        end = (
            round(actual_dur, 3)
            if idx == len(raw_segments) - 1
            else snap_time_to_grid(float(seg.get("end", actual_dur)), downbeats, beats, actual_dur)
        )
        if snapped:
            start = snapped[-1]["end"]
        if end - start < 0.8 and snapped:
            snapped[-1]["end"] = max(snapped[-1]["end"], end)
            continue
        if end <= start:
            continue
        snapped.append(
            {
                "id": f"sec_{len(snapped)}",
                "label": label,
                "raw_label": raw_label,
                "start": round(start, 3),
                "end": round(end, 3),
                "loopable": label not in {"Intro", "Outro", "Csend"},
            }
        )

    if snapped:
        snapped[0]["start"] = 0.0
        snapped[-1]["end"] = round(actual_dur, 3)

    return snapped
