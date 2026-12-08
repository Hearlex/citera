"""SAM Audio (Meta) instrument separation of the 'other' stem.

Text-prompted separation pulls strings, brass, choir, woodwinds and harp out of
the 'other' stem, leaving the rest as the new 'other'.  This step is mandatory
whenever 'other' is audible: if the package or the gated weights
(``facebook/sam-audio-*``) are missing, the analysis fails with a clear error
instead of silently falling back to frequency bands.
"""

from __future__ import annotations

import gc
import logging
import math
import os
import threading
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

logger = logging.getLogger(__name__)

SAM_PROMPTS: dict[str, str] = {
    "strings": "strings",
    "brass": "brass instruments",
    "choir": "choir",
    "woodwinds": "woodwind instruments",
    "harp": "harp",
}

OTHER_AUDIBLE_SHARE = 0.03  # below this the 'other' stem is practically silent: nothing to separate

ORCHESTRAL_HINTS = (
    "orchestral",
    "orchestra",
    "classical",
    "soundtrack",
    "score",
    "epic",
    "cinematic",
    "choir",
    "strings",
    "neo-classical",
    "modern classical",
    "romantic",
    "baroque",
)

MIN_STEM_SHARE = 0.03  # extracted stems quieter than this (relative to 'other') are discarded


class SamUnavailable(RuntimeError):
    pass


def should_run_sam(stem_energies: dict[str, float], tags: list[str], threshold: float = 0.35) -> bool:
    other = float(stem_energies.get("other", 0.0))
    if other >= threshold:
        return True
    lowered = " ".join(t.lower() for t in tags)
    return other >= threshold * 0.6 and any(h in lowered for h in ORCHESTRAL_HINTS)


def _patch_xformers_for_windows() -> None:
    """New xformers moved its attention kernels to `mslk`, which has no Windows build.

    SAM Audio's encoder only imports `AttentionBias` / `fmha` for type checks and uses
    PyTorch's built-in SDPA attention by default, so placeholders are enough.
    """
    try:
        import xformers.ops as xo  # type: ignore[import-not-found]
    except Exception:
        return
    if not hasattr(xo, "AttentionBias"):
        class AttentionBias:  # noqa: D401 - placeholder type
            pass

        xo.AttentionBias = AttentionBias  # type: ignore[attr-defined]
    if not hasattr(xo, "fmha"):
        import types

        xo.fmha = types.SimpleNamespace()  # type: ignore[attr-defined]


# The model takes ~1 minute to load and 10 GB of VRAM: it stays loaded while songs are queued
# (release_sam() frees it when the queue runs empty). One lock: the model is not re-entrant.
_SAM_CACHE: tuple[Any, Any] | None = None
_SAM_LOCK = threading.RLock()


def _get_sam(device):
    global _SAM_CACHE
    if _SAM_CACHE is None:
        # free what the phase-1 models left in PyTorch's cache: SAM needs the card to itself
        gc.collect()
        try:
            import torch

            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:  # pragma: no cover
            pass
        model, processor = load_sam()
        model = model.to(device).eval()
        _chunk_codec_decode(model.audio_codec)
        _SAM_CACHE = (model, processor)
    return _SAM_CACHE


DECODE_CHUNK_FRAMES = 125  # ~5 s of latent frames per decoder call
DECODE_OVERLAP_FRAMES = 8


def _chunk_codec_decode(codec) -> None:
    """Decode SAM's latents in short overlapping pieces instead of one 30 s call.

    The DACVAE decoder runs with cuDNN off; on a whole 30 s chunk its buffers overflow
    a 16 GB card into shared memory and one decode takes 9-27 s. In ~5 s pieces it takes
    ~3 s with a negligible difference (~0.5 % RMS) in the waveform.
    """
    if getattr(codec, "_citera_chunked", False):
        return
    whole = codec.decode
    hop = int(codec.hop_length)

    def decode(encoded_frames):
        import torch

        total = encoded_frames.shape[-1]
        if total <= DECODE_CHUNK_FRAMES + 2 * DECODE_OVERLAP_FRAMES:
            return whole(encoded_frames)
        pieces, start = [], 0
        while start < total:
            end = min(total, start + DECODE_CHUNK_FRAMES)
            a, b = max(0, start - DECODE_OVERLAP_FRAMES), min(total, end + DECODE_OVERLAP_FRAMES)
            wav = whole(encoded_frames[..., a:b])
            pieces.append(wav[..., (start - a) * hop : (end - a) * hop])
            start = end
        return torch.cat(pieces, dim=-1)

    codec.decode = decode
    codec._citera_chunked = True


def release_sam() -> None:
    """Free the cached SAM model and its VRAM (no-op when it is not loaded)."""
    global _SAM_CACHE
    with _SAM_LOCK:
        if _SAM_CACHE is None:
            return
        _SAM_CACHE = None
        gc.collect()
        try:
            import torch

            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:  # pragma: no cover
            pass


def sam_loaded() -> bool:
    return _SAM_CACHE is not None


def _model_id() -> str:
    return os.getenv("CITERA_SAM_MODEL", "facebook/sam-audio-large")


# bf16 copy of the weights; keep it on a fast (NVMe) drive – it is read on every analysis
SAM_CACHE_DIR = Path(os.getenv("CITERA_SAM_CACHE", str(Path.home() / ".cache" / "citera" / "sam")))


def load_sam(model_id: str | None = None):
    """(model in bf16 on CPU, processor).

    * Rankers (ImageBind, CLAP, Judge) only pick the best of several candidates; we generate one,
      and they are multi-GB extras that do not fit next to the model in 32 GB RAM.
    * The 15 GB fp32 checkpoint is memory-mapped once and stored as a 7.5 GB bf16 copy under
      ``models/sam`` – later loads read that instead (faster, and it keeps the C: drive free).
    """
    import json
    import time

    import torch

    _patch_xformers_for_windows()
    _patch_hub_mixin_kwargs()
    from huggingface_hub import snapshot_download
    from sam_audio import SAMAudio, SAMAudioProcessor  # type: ignore[import-not-found]

    from safetensors.torch import save_model

    mid = model_id or _model_id()
    t0 = time.perf_counter()
    cached = SAM_CACHE_DIR / f"{mid.replace('/', '--')}-bf16.safetensors"
    local = Path(snapshot_download(mid, allow_patterns=["config.json", "*.md"] if cached.exists() else None))
    cfg = json.loads((local / "config.json").read_text(encoding="utf-8"))
    cfg["visual_ranker"] = None
    cfg["text_ranker"] = None
    if cached.exists():
        # every weight comes from the cache (strict load): skip the slow random initialisation
        with _skip_weight_init():
            model = SAMAudio(SAMAudio.config_cls(**cfg)).to(torch.bfloat16)
        _copy_weights_from_safetensors(model, cached)
    else:
        model = SAMAudio(SAMAudio.config_cls(**cfg)).to(torch.bfloat16)
        state = torch.load(local / "checkpoint.pt", weights_only=True, map_location="cpu", mmap=True)
        model.load_state_dict(state, strict=True)
        del state
        SAM_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = cached.with_suffix(".tmp")
        save_model(model, str(tmp))
        tmp.replace(cached)
    logger.info("SAM model loaded in %.1fs", time.perf_counter() - t0)
    return model, SAMAudioProcessor.from_pretrained(str(local))


def _copy_weights_from_safetensors(model, path: Path) -> None:
    """Stream every tensor of the file into the model's parameters (sequential read, no second copy in RAM).

    SAMAudio overrides ``load_state_dict`` in a way that ignores ``strict=False``, so the generic
    safetensors loader cannot be used.  Names missing from the file must be aliases of stored ones.
    """
    import torch
    from safetensors import safe_open

    target = model.state_dict(keep_vars=True)
    loaded_ptrs: set[int] = set()
    with safe_open(str(path), framework="pt", device="cpu") as f, torch.no_grad():
        keys = set(f.keys())
        unknown = keys - set(target)
        if unknown:
            raise RuntimeError(f"SAM cache has unknown weights: {sorted(unknown)[:5]}")
        for k in keys:
            dst = target[k]
            dst.copy_(f.get_tensor(k).to(dst.dtype))
            loaded_ptrs.add(dst.data_ptr())
    missing = [k for k in target if k not in keys and target[k].data_ptr() not in loaded_ptrs]
    if missing:
        raise RuntimeError(f"SAM cache is missing weights: {missing[:5]}")


class _skip_weight_init:
    """Turns torch's random weight initialisers into no-ops while a model is built."""

    _NAMES = (
        "uniform_", "normal_", "trunc_normal_", "xavier_uniform_", "xavier_normal_",
        "kaiming_uniform_", "kaiming_normal_", "orthogonal_", "constant_", "zeros_", "ones_",
    )

    def __enter__(self):
        import torch

        self._saved = {n: getattr(torch.nn.init, n) for n in self._NAMES if hasattr(torch.nn.init, n)}
        for n in self._saved:
            setattr(torch.nn.init, n, lambda tensor, *a, **k: tensor)
        self._resets = {}
        for cls in (torch.nn.Linear, torch.nn.Embedding, torch.nn.Conv1d, torch.nn.Conv2d, torch.nn.ConvTranspose1d, torch.nn.LayerNorm):
            if "reset_parameters" in cls.__dict__:
                self._resets[cls] = cls.__dict__["reset_parameters"]
                cls.reset_parameters = lambda self, *a, **k: None
        return self

    def __exit__(self, *exc):
        import torch

        for n, f in self._saved.items():
            setattr(torch.nn.init, n, f)
        for cls, f in self._resets.items():
            cls.reset_parameters = f
        return False


def _patch_hub_mixin_kwargs() -> None:
    """huggingface_hub >= 1.0 no longer passes `proxies` / `resume_download` to `_from_pretrained`,
    but sam_audio's BaseModel still requires them as keyword-only arguments."""
    try:
        from sam_audio.model.base import BaseModel  # type: ignore[import-not-found]
    except Exception:
        return
    if getattr(BaseModel, "_citera_patched", False):
        return
    original = BaseModel.__dict__["_from_pretrained"].__func__

    def _from_pretrained(cls, **kwargs):  # type: ignore[no-untyped-def]
        kwargs.setdefault("proxies", None)
        kwargs.setdefault("resume_download", False)
        return original(cls, **kwargs)

    BaseModel._from_pretrained = classmethod(_from_pretrained)  # type: ignore[method-assign]
    BaseModel._citera_patched = True  # type: ignore[attr-defined]


# How SAM's result is used (presets.json "separation.sam_mode"):
#   generate – SAM's own generated audio becomes the stems (mono; the stems do not add up to the original)
#   mask     – SAM only decides which frequencies belong to which instrument; the stems are carved out of
#              the original stereo 'other' stem, so they add up to it exactly
#   off      – no instrument separation: 'other' stays one stem (BS-Roformer SW's 6 stems only)
SAM_MODES = ("generate", "mask", "off")


def sam_mode() -> str:
    try:
        from backend.config import load_presets

        mode = str(load_presets().get("separation", {}).get("sam_mode", "generate"))
    except Exception:  # pragma: no cover - presets unreadable
        mode = "generate"
    return mode if mode in SAM_MODES else "generate"


def mask_split(other: np.ndarray, guides: dict[str, np.ndarray], n_fft: int = 4096, hop: int = 1024) -> dict[str, np.ndarray]:
    """Split ``other`` (n, channels) by soft masks from the mono ``guides`` (name -> n samples, same rate).

    ``guides`` must contain every separated instrument plus ``'other'`` (SAM's remainder).
    Returns name -> (n, channels) for the instruments plus ``'other'``; they sum to ``other`` exactly.
    """
    import librosa

    n = len(other)
    fit = {k: np.pad(v, (0, max(0, n - len(v))))[:n].astype(np.float32) for k, v in guides.items()}
    power = {k: np.abs(librosa.stft(v, n_fft=n_fft, hop_length=hop)) ** 2 for k, v in fit.items()}
    total = sum(power.values()) + 1e-10
    spec = [librosa.stft(np.ascontiguousarray(other[:, c]), n_fft=n_fft, hop_length=hop) for c in range(other.shape[1])]
    out: dict[str, np.ndarray] = {}
    for name in guides:
        if name == "other":
            continue
        m = power[name] / total
        out[name] = np.stack(
            [librosa.istft(spec[c] * m, hop_length=hop, length=n) for c in range(other.shape[1])], axis=1
        ).astype(np.float32)
    out["other"] = (other - sum(out.values())).astype(np.float32) if out else other.astype(np.float32)
    return out


def ensure_sam_available() -> None:
    """Cheap pre-flight: the package imports and the gated weights are reachable. Raises SamUnavailable."""
    if os.getenv("CITERA_SAM_OPTIONAL") == "1":  # tests / machines without a GPU
        return
    if sam_mode() == "off":
        return
    try:
        _patch_xformers_for_windows()
        import sam_audio  # type: ignore[import-not-found]  # noqa: F401
    except Exception as exc:
        raise SamUnavailable(f"The instrument separator (sam_audio) could not be loaded: {exc}") from exc
    try:
        from huggingface_hub import hf_hub_download

        hf_hub_download(_model_id(), "config.json")
    except Exception as exc:
        if "gated" in str(exc).lower() or "403" in str(exc) or "401" in str(exc):
            raise SamUnavailable(
                f"No access to the SAM Audio model. Request access at https://huggingface.co/{_model_id()} "
                "(with your Hugging Face account), then restart the analysis."
            ) from exc
        raise SamUnavailable(f"SAM Audio model not available ({_model_id()}): {exc}") from exc


def _rms(x: np.ndarray) -> float:
    return float(math.sqrt(float(np.mean(np.square(x))))) if x.size else 0.0


CHUNK_SEC = 30.0  # SAM's memory grows with length: long songs are separated in overlapping chunks
OVERLAP_SEC = 2.0


def separate_chunked(separate_fn, audio: np.ndarray, sr: int, chunk_sec: float = CHUNK_SEC, overlap_sec: float = OVERLAP_SEC):
    """Run ``separate_fn(segment) -> (target, residual)`` over overlapping chunks, crossfaded linearly.

    Pure helper (tested with a fake separator).
    """
    n = len(audio)
    chunk = int(chunk_sec * sr)
    ov = int(overlap_sec * sr)
    if n <= chunk:
        t, r = separate_fn(audio)
        return _fit(t, n), _fit(r, n)
    hop = chunk - ov
    target = np.zeros(n, dtype=np.float32)
    residual = np.zeros(n, dtype=np.float32)
    weight = np.zeros(n, dtype=np.float32)
    start = 0
    while start < n:
        end = min(n, start + chunk)
        seg = audio[start:end]
        t, r = separate_fn(seg)
        m = end - start
        w = np.ones(m, dtype=np.float32)
        if start > 0:
            k = min(ov, m)
            w[:k] = np.linspace(0.0, 1.0, k, dtype=np.float32)
        if end < n:
            k = min(ov, m)
            w[m - k :] = np.minimum(w[m - k :], np.linspace(1.0, 0.0, k, dtype=np.float32))
        target[start:end] += _fit(t, m) * w
        residual[start:end] += _fit(r, m) * w
        weight[start:end] += w
        if end >= n:
            break
        start += hop
    weight = np.maximum(weight, 1e-6)
    return target / weight, residual / weight


def _fit(x: np.ndarray, n: int) -> np.ndarray:
    x = np.asarray(x, dtype=np.float32).reshape(-1)
    if len(x) >= n:
        return x[:n]
    return np.pad(x, (0, n - len(x)))


def run_sam_split(
    *,
    other_path: Path,
    track_dir: Path,
    track_id: str,
    prompts: dict[str, str] | None = None,
) -> tuple[dict[str, str], dict[str, float]]:
    """Separate prompts from the 'other' stem. Returns (new stem urls, relative energies).

    Writes ``stems/<name>.ogg`` for each kept prompt and overwrites ``stems/other.ogg``
    with the residual.  Raises :class:`SamUnavailable` if SAM Audio cannot be loaded.
    """
    try:
        import torch
    except Exception as exc:  # pragma: no cover - depends on the install
        raise SamUnavailable(f"PyTorch could not be loaded: {exc}") from exc

    with _SAM_LOCK:
        return _run_sam_split_locked(
            other_path=other_path, track_dir=track_dir, track_id=track_id, prompts=prompts or SAM_PROMPTS, torch=torch
        )


def _run_sam_split_locked(*, other_path: Path, track_dir: Path, track_id: str, prompts: dict[str, str], torch):
    from backend.media import transcode_to_ogg

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    try:
        model, processor = _get_sam(device)
    except Exception as exc:  # gated model / no HF login / no weights
        if "gated" in str(exc).lower() or "403" in str(exc) or "401" in str(exc):
            raise SamUnavailable(
                f"No access to the SAM Audio model. Request access at https://huggingface.co/{_model_id()} "
                "(with your Hugging Face account), then restart the analysis."
            ) from exc
        raise SamUnavailable(f"SAM Audio model could not be loaded ({_model_id()}): {exc}") from exc

    sr = int(processor.audio_sampling_rate)
    stems_dir = track_dir / "stems"
    work_dir = track_dir / "sam_tmp"
    work_dir.mkdir(parents=True, exist_ok=True)

    data, file_sr = sf.read(str(other_path), dtype="float32", always_2d=True)
    mono = data.mean(axis=1)
    if file_sr != sr:
        import torchaudio.functional as AF

        mono = AF.resample(torch.from_numpy(mono), file_sr, sr).numpy()
    current = mono.astype(np.float32)
    base_rms = _rms(mono) or 1.0

    def make_separator(description: str):
        def run(seg: np.ndarray):
            # audio is passed as a tensor: SAM's file reader (torchcodec) needs FFmpeg DLLs on Windows
            inputs = processor(audios=[torch.from_numpy(np.ascontiguousarray(seg))[None]], descriptions=[description]).to(device)
            # SAM starts from random noise: a fixed seed makes re-analyses reproducible
            torch.manual_seed(0)
            # the model is in bf16 (fits a 16 GB card); autocast feeds it matching inputs
            with torch.inference_mode(), torch.autocast(device.type, dtype=torch.bfloat16):
                result = model.separate(inputs, predict_spans=False, reranking_candidates=1)
            return (
                result.target[0].detach().float().cpu().numpy().reshape(-1),
                result.residual[0].detach().float().cpu().numpy().reshape(-1),
            )

        return run

    urls: dict[str, str] = {}
    energies: dict[str, float] = {}
    mode = sam_mode()
    targets: dict[str, np.ndarray] = {}
    try:
        for name, description in prompts.items():
            target, residual = separate_chunked(make_separator(description), current, sr)
            share = _rms(target) / base_rms
            logger.info("SAM %s share=%.3f", name, share)
            if share >= MIN_STEM_SHARE:
                targets[name] = target
                urls[name] = f"/library/{track_id}/stems/{name}.ogg"
                current = residual
        if urls and mode == "mask":
            # SAM only steers soft masks; the stems are cut from the original stereo 'other' -> exact sum
            import torchaudio.functional as AF

            def to_file_rate(x: np.ndarray) -> np.ndarray:
                return AF.resample(torch.from_numpy(x), sr, file_sr).numpy() if sr != file_sr else x

            guides = {k: to_file_rate(v) for k, v in targets.items()}
            guides["other"] = to_file_rate(current)
            parts = mask_split(data, guides)
            other_rms = _rms(data) or 1.0
            for name, y in parts.items():
                wav = work_dir / f"{name}.wav"
                sf.write(str(wav), y, file_sr)
                transcode_to_ogg(wav, stems_dir / f"{name}.ogg")
                energies[name] = _rms(y) / other_rms
        elif urls:
            for name, target in targets.items():
                wav = work_dir / f"{name}.wav"
                sf.write(str(wav), target, sr)
                transcode_to_ogg(wav, stems_dir / f"{name}.ogg")
                energies[name] = _rms(target) / base_rms
            wav = work_dir / "residual.wav"
            sf.write(str(wav), current, sr)
            transcode_to_ogg(wav, stems_dir / "other.ogg")
            energies["other"] = _rms(current) / base_rms
    finally:
        for f in work_dir.glob("*.wav"):
            try:
                f.unlink()
            except OSError:
                pass
        try:
            work_dir.rmdir()
        except OSError:
            pass
    return urls, energies


def apply_sam_to_analysis(
    analysis: dict[str, Any],
    *,
    track_dir: Path,
    track_id: str,
    tags: list[str],
    threshold: float = 0.35,
    force: bool = False,
) -> dict[str, Any]:
    """Run SAM on an audible 'other' stem and merge the results (mutates and returns it).

    Raises :class:`SamUnavailable` when SAM cannot run: instrument separation is required.
    """
    energies = dict(analysis.get("stem_energies") or {})
    if sam_mode() == "off":
        analysis["sam_status"] = "off"
        return analysis
    if "other" not in (analysis.get("stems") or {}):
        analysis["sam_status"] = "skipped"
        return analysis
    if not force and float(energies.get("other", 0.0)) < OTHER_AUDIBLE_SHARE:
        analysis["sam_status"] = "skipped"
        return analysis
    other_path = track_dir / "stems" / "other.ogg"
    urls, rel = run_sam_split(other_path=other_path, track_dir=track_dir, track_id=track_id)
    other_total = energies.get("other", 0.0)
    stems = dict(analysis.get("stems") or {})
    stems.update(urls)
    for name, share in rel.items():
        energies[name] = round(share * other_total, 4)
    analysis["stems"] = stems
    analysis["stem_energies"] = energies
    analysis["sam_status"] = "done" if urls else "no_match"
    analysis["sam_stems"] = sorted(urls)
    return analysis
