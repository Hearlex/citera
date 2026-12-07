"""Style, instrument, mood tagging and valence/arousal estimation using MAEST and Music2Emo."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
import torch

os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

logger = logging.getLogger(__name__)


def _clean_discogs_label(raw: str) -> str:
    if "---" in raw:
        _, style = raw.split("---", 1)
    else:
        style = raw
    return style.strip().lower().replace("_", " ")


def analyze_style_maest(audio_path: Path, top_k: int = 3) -> list[str]:
    """Predict top Discogs music style tags using mtg-upf/discogs-maest-30s-pw-129e."""
    from transformers import AutoModelForAudioClassification, AutoProcessor

    with tempfile.TemporaryDirectory() as tmpdir:
        wav_path = Path(tmpdir) / "maest_16k.wav"
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(audio_path), "-ac", "1", "-ar", "16000", str(wav_path)],
            capture_output=True,
            check=True,
            timeout=90,
        )
        waveform, _ = sf.read(str(wav_path), dtype="float32")

    model_id = "mtg-upf/discogs-maest-30s-pw-129e"
    processor = AutoProcessor.from_pretrained(model_id, trust_remote_code=True)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    model = AutoModelForAudioClassification.from_pretrained(model_id, trust_remote_code=True).to(device).eval()

    chunk_samples = 16000 * 30
    chunks: list[np.ndarray] = []
    if len(waveform) <= chunk_samples:
        chunks.append(waveform)
    else:
        for start in range(0, len(waveform), chunk_samples):
            chunk = waveform[start : start + chunk_samples]
            if len(chunk) >= 16000 * 3:
                chunks.append(chunk)
        if not chunks:
            chunks.append(waveform[:chunk_samples])

    probs_sum = None
    with torch.no_grad():
        for chunk in chunks[:6]:
            inputs = processor(chunk, sampling_rate=16000, return_tensors="pt")
            inputs = {k: v.to(device) if isinstance(v, torch.Tensor) else v for k, v in inputs.items()}
            logits = model(**inputs).logits
            probs = torch.sigmoid(logits).squeeze(0).cpu().numpy()
            probs_sum = probs if probs_sum is None else (probs_sum + probs)

    tags: list[str] = []
    if probs_sum is not None:
        avg_probs = probs_sum / len(chunks[:6])
        top_indices = np.argsort(avg_probs)[::-1][:top_k]
        for idx in top_indices:
            label = model.config.id2label.get(int(idx)) or model.config.id2label.get(str(idx)) or ""
            cleaned = _clean_discogs_label(label)
            if cleaned and cleaned not in tags:
                tags.append(cleaned)

    del model
    if torch.cuda.is_available():
        torch.cuda.empty_cache()
    return tags


def derive_instrument_tags(stem_energies: dict[str, float]) -> list[str]:
    """Derive primary instrument tags from separated 6-stem energy ratios."""
    mapping = [
        ("drums", 0.14, "drums"),
        ("bass", 0.12, "bass"),
        ("guitar", 0.10, "guitar"),
        ("piano", 0.10, "piano"),
        ("vocals", 0.12, "vocals"),
        ("other", 0.36, "orchestral"),
    ]
    result: list[str] = []
    for stem_key, thresh, label in mapping:
        if stem_energies.get(stem_key, 0.0) >= thresh:
            result.append(label)
    return result[:3]


def _patch_mert_encoder(mert_model: Any) -> None:
    """Ensure MERT encoder returns all layer hidden_states under transformers 5.x."""
    from transformers.masking_utils import create_bidirectional_mask
    from transformers.modeling_outputs import BaseModelOutput

    enc = mert_model.encoder

    def forward_with_hidden(hidden_states: torch.Tensor, attention_mask: torch.Tensor | None = None, **kwargs: Any) -> BaseModelOutput:
        if attention_mask is not None:
            expand_attention_mask = attention_mask.unsqueeze(-1).repeat(1, 1, hidden_states.shape[2])
            hidden_states[~expand_attention_mask] = 0
        attention_mask = create_bidirectional_mask(
            config=enc.config,
            inputs_embeds=hidden_states,
            attention_mask=attention_mask,
        )
        position_embeddings = enc.pos_conv_embed(hidden_states)
        hidden_states = hidden_states + position_embeddings.to(hidden_states.device)
        hidden_states = enc.layer_norm(hidden_states)
        hidden_states = enc.dropout(hidden_states)

        all_hidden = [hidden_states]
        for layer in enc.layers:
            hidden_states = layer(hidden_states, attention_mask=attention_mask)
            all_hidden.append(hidden_states)

        return BaseModelOutput(last_hidden_state=hidden_states, hidden_states=tuple(all_hidden))

    enc.forward = forward_with_hidden


def analyze_mood_music2emo(audio_path: Path, threshold: float = 0.42) -> tuple[list[str], float | None, float | None]:
    """Run Music2Emo (MERT + chord/key + multitask head) for mood tags and 0-1 valence/arousal."""
    import importlib
    import librosa
    from huggingface_hub import snapshot_download
    from music21 import converter

    m2e_dir = Path(
        snapshot_download(
            repo_id="amaai-lab/music2emo",
            allow_patterns=["model/*", "utils/*", "inference/data/*", "saved_models/J_all.ckpt", "config/*"],
        )
    )

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        wav_path = tmp_path / "m2e_24k.wav"
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(audio_path), "-ac", "1", "-ar", "24000", str(wav_path)],
            capture_output=True,
            check=True,
            timeout=90,
        )
        waveform_np, _ = sf.read(str(wav_path), dtype="float32")

        prev_cwd = os.getcwd()
        m2e_str = str(m2e_dir)
        inserted = False
        if m2e_str not in sys.path:
            sys.path.insert(0, m2e_str)
            inserted = True

        try:
            os.chdir(m2e_str)
            # Evict any colliding top-level modules (e.g. SongFormer's model.py / utils)
            for mod_prefix in ("model", "utils"):
                for k in list(sys.modules.keys()):
                    if k == mod_prefix or k.startswith(f"{mod_prefix}."):
                        sys.modules.pop(k, None)

            # Lazy imports from m2e_dir
            import mir_eval
            import pretty_midi as pm

            from model.linear_mt_attn_ck import FeedforwardModelMTAttnCK  # type: ignore[import-not-found]
            from utils.btc_model import BTC_model  # type: ignore[import-not-found]
            from utils.hparams import HParams  # type: ignore[import-not-found]
            from utils.mert import FeatureExtractorMERT  # type: ignore[import-not-found]
            from utils.mir_eval_modules import audio_file_to_features, idx2voca_chord  # type: ignore[import-not-found]
            import json as _json

            device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
            mert_extractor = FeatureExtractorMERT(model_name="m-a-p/MERT-v1-95M", device=device, sr=24000)
            _patch_mert_encoder(mert_extractor.model)

            wf_tensor = torch.from_numpy(waveform_np).float()
            seg_len = 24000 * 30
            segments = [wf_tensor[i : i + seg_len] for i in range(0, len(wf_tensor), seg_len) if len(wf_tensor[i : i + seg_len]) >= 24000 * 2]
            if not segments:
                segments = [wf_tensor]

            mert_embs = []
            for idx, seg in enumerate(segments[:6]):
                npy_file = tmp_path / f"seg_{idx}.npy"
                mert_extractor.extract_features_from_segment(seg, 24000, str(npy_file))
                arr = np.load(npy_file)
                concat = np.squeeze(np.concatenate([arr[:, 5, :], arr[:, 6, :]], axis=1))
                mert_embs.append(concat)
            final_mert = torch.from_numpy(np.mean(np.array(mert_embs), axis=0)).float().to(device)

            # Chord extraction
            hparams = HParams.load("inference/data/run_config.yaml")
            hparams.feature["large_voca"] = True
            hparams.model["num_chords"] = 170
            idx_to_chord = idx2voca_chord()
            btc = BTC_model(config=hparams.model).to(device)
            btc_ckpt = torch.load("inference/data/btc_model_large_voca.pt", map_location=device, weights_only=False)
            btc.load_state_dict(btc_ckpt["model"])
            btc.eval()

            feature, feat_per_sec, _ = audio_file_to_features(str(wav_path), hparams)
            feature = ((feature.T - btc_ckpt["mean"]) / btc_ckpt["std"])
            n_timestep = hparams.model["timestep"]
            num_pad = n_timestep - (feature.shape[0] % n_timestep)
            feature = np.pad(feature, ((0, num_pad), (0, 0)), mode="constant", constant_values=0)
            num_inst = feature.shape[0] // n_timestep

            lines: list[str] = []
            start_t = 0.0
            prev_chord = 0
            with torch.no_grad():
                feat_t = torch.tensor(feature, dtype=torch.float32).unsqueeze(0).to(device)
                for t_idx in range(num_inst):
                    sa_out, _ = btc.self_attn_layers(feat_t[:, n_timestep * t_idx : n_timestep * (t_idx + 1), :])
                    pred, _ = btc.output_layer(sa_out)
                    pred = pred.squeeze()
                    for i in range(n_timestep):
                        if t_idx == 0 and i == 0:
                            prev_chord = int(pred[i].item())
                            continue
                        cur = int(pred[i].item())
                        if cur != prev_chord:
                            lines.append(f"{start_t:.3f} {feat_per_sec * (n_timestep * t_idx + i):.3f} {idx_to_chord[prev_chord]}\n")
                            start_t = feat_per_sec * (n_timestep * t_idx + i)
                            prev_chord = cur
                        if t_idx == num_inst - 1 and i + num_pad == n_timestep:
                            if start_t != feat_per_sec * (n_timestep * t_idx + i):
                                lines.append(f"{start_t:.3f} {feat_per_sec * (n_timestep * t_idx + i):.3f} {idx_to_chord[prev_chord]}\n")
                            break

            lab_path = tmp_path / "chords.lab"
            lab_path.write_text("".join(lines), encoding="utf-8")

            # Key estimation via music21 MIDI projection
            intervals, chords = mir_eval.io.load_labeled_intervals(str(lab_path))
            starts, ends, pitches = [], [], []
            for p_idx in range(12):
                for interval, chord_lbl in zip(intervals, chords):
                    try:
                        _, semitone, _ = mir_eval.chord.encode(chord_lbl)
                        if semitone[p_idx] == 1:
                            starts.append(interval[0])
                            ends.append(interval[1])
                            pitches.append(p_idx + 48)
                    except Exception:
                        continue

            key_sig, key_type = "C", "major"
            if starts:
                midi = pm.PrettyMIDI()
                inst = pm.Instrument(program=0)
                for st, en, pt in zip(starts, ends, pitches):
                    inst.notes.append(pm.Note(velocity=100, pitch=pt, start=float(st), end=float(en)))
                midi.instruments.append(inst)
                midi_path = tmp_path / "chords.mid"
                midi.write(str(midi_path))
                score = converter.parse(str(midi_path))
                analyzed_key = score.analyze("key")
                key_sig = analyzed_key.tonic.name.replace("-", "b")
                key_type = analyzed_key.mode

            encoded_mode = 0 if key_type == "major" else 1
            mode_tensor = torch.tensor([encoded_mode], dtype=torch.long).to(device)

            chord_to_idx = _json.loads(Path("inference/data/chord.json").read_text(encoding="utf-8"))
            chord_root_dic = _json.loads(Path("inference/data/chord_root.json").read_text(encoding="utf-8"))
            chord_attr_dic = _json.loads(Path("inference/data/chord_attr.json").read_text(encoding="utf-8"))

            pitch_classes = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
            pitch_num = {p: i for i, p in enumerate(pitch_classes)}
            enharmonic = {"Db": "C#", "Eb": "D#", "Gb": "F#", "Ab": "G#", "Bb": "A#", "Cb": "B", "Fb": "E"}
            norm_key = enharmonic.get(key_sig, key_sig).upper()
            shift_major = {p: i for i, p in enumerate(pitch_classes)}
            shift_minor = {"A": 0, "A#": 1, "B": 2, "C": 3, "C#": 4, "D": 5, "D#": 6, "E": 7, "F": 8, "F#": 9, "G": 10, "G#": 11}
            shift = (shift_major if key_type == "major" else shift_minor).get(norm_key, 0)

            enc_chords, enc_root, enc_attr = [], [], []
            for raw_line in lines:
                parts = raw_line.split()
                if len(parts) < 3:
                    continue
                c_raw = parts[2]
                if c_raw in {"N", "X"}:
                    c_norm = c_raw
                elif ":" in c_raw:
                    p_part, a_part = c_raw.split(":", 1)
                    p_idx = pitch_num.get(p_part, 0)
                    c_norm = f"{pitch_classes[(p_idx - shift) % 12]}:{a_part}"
                else:
                    p_idx = pitch_num.get(c_raw, 0)
                    c_norm = pitch_classes[(p_idx - shift) % 12]

                c_arr = c_norm.split(":")
                if len(c_arr) == 1:
                    r_id = chord_root_dic.get(c_arr[0], 0)
                    a_id = 0 if c_arr[0] in {"N", "X"} else 1
                else:
                    r_id = chord_root_dic.get(c_arr[0], 0)
                    a_id = chord_attr_dic.get(c_arr[1], 0)
                if c_norm in chord_to_idx:
                    enc_chords.append(chord_to_idx[c_norm])
                    enc_root.append(r_id)
                    enc_attr.append(a_id)

            max_len = 100
            enc_chords = (enc_chords[:max_len] + [0] * max_len)[:max_len]
            enc_root = (enc_root[:max_len] + [0] * max_len)[:max_len]
            enc_attr = (enc_attr[:max_len] + [0] * max_len)[:max_len]

            m2e_model = FeedforwardModelMTAttnCK(
                input_size=768 * 2,
                output_size_classification=56,
                output_size_regression=2,
            )
            ckpt = torch.load("saved_models/J_all.ckpt", map_location=device, weights_only=False)
            sd = {k.replace("model.", ""): v for k, v in ckpt["state_dict"].items()}
            model_keys = set(m2e_model.state_dict().keys())
            m2e_model.load_state_dict({k: v for k, v in sd.items() if k in model_keys})
            m2e_model = m2e_model.to(device).eval()

            with torch.no_grad():
                cls_out, reg_out = m2e_model(
                    {
                        "x_mert": final_mert.unsqueeze(0),
                        "x_chord": torch.tensor(enc_chords, dtype=torch.long, device=device).unsqueeze(0),
                        "x_chord_root": torch.tensor(enc_root, dtype=torch.long, device=device).unsqueeze(0),
                        "x_chord_attr": torch.tensor(enc_attr, dtype=torch.long, device=device).unsqueeze(0),
                        "x_key": mode_tensor.unsqueeze(0),
                    }
                )
                probs = torch.sigmoid(cls_out).squeeze(0).cpu().numpy()
                raw_val, raw_aro = [float(x) for x in reg_out.squeeze(0).cpu().tolist()]

            tag_list = np.load("inference/data/tag_list.npy")[127:]
            mood_names = [str(t).replace("mood/theme---", "").lower() for t in tag_list]
            ranked = sorted(zip(mood_names, probs.tolist()), key=lambda x: x[1], reverse=True)
            mood_tags = [name for name, p in ranked if p >= threshold][:4]
            if not mood_tags and ranked:
                mood_tags = [ranked[0][0], ranked[1][0]]

            valence = round(max(0.0, min(1.0, (raw_val - 1.0) / 8.0)), 3)
            arousal = round(max(0.0, min(1.0, (raw_aro - 1.0) / 8.0)), 3)

            del mert_extractor, btc, m2e_model
            if torch.cuda.is_available():
                torch.cuda.empty_cache()

            return mood_tags, valence, arousal
        finally:
            os.chdir(prev_cwd)
            if inserted and m2e_str in sys.path:
                sys.path.remove(m2e_str)
            # Leave no music2emo `model` / `utils` behind: SongFormer imports its own `model` next.
            for mod_prefix in ("model", "utils"):
                for k in list(sys.modules.keys()):
                    if k == mod_prefix or k.startswith(f"{mod_prefix}."):
                        sys.modules.pop(k, None)


def analyze_tags(audio_path: Path, stem_energies: dict[str, float]) -> dict[str, Any]:
    """Run style (MAEST), instrument (stem energies), and mood (Music2Emo) tagging."""
    style_tags: list[str] = []
    mood_tags: list[str] = []
    valence: float | None = None
    arousal: float | None = None

    try:
        style_tags = analyze_style_maest(audio_path)
    except Exception as exc:
        logger.warning("MAEST tagging failed: %s", exc)

    instrument_tags = derive_instrument_tags(stem_energies)

    try:
        mood_tags, valence, arousal = analyze_mood_music2emo(audio_path)
    except Exception as exc:
        logger.warning("Music2Emo tagging failed: %s", exc)

    merged: list[str] = []
    for t in style_tags[:2] + mood_tags[:2] + instrument_tags[:2]:
        if t and t not in merged:
            merged.append(t)

    return {
        "style_tags": style_tags,
        "instrument_tags": instrument_tags,
        "mood_tags": mood_tags,
        "valence": valence,
        "arousal": arousal,
        "ai_tags": merged[:6],
    }
