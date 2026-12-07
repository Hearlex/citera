"""Import a whole folder of sound packs in one go, with metadata.

Layout (see soundpacks/README.md, created on first start):

    soundpacks/
      music/<pack>/...        -> music (analysed automatically)
      ambience/<pack>/...     -> ambience layers (loop)
      effects/<pack>/...      -> effect pads; numbered files become variants of one pad
                                 (footstep00.ogg … footstep09.ogg -> pad "Footstep", 10 variants)

Any folder may hold a ``citera.json``; its settings apply to that folder and everything below it,
deeper files override shallower ones:

    {
      "kind": "music" | "ambience" | "effects",
      "tags": ["fantasy", "tavern"],          # added to every file below
      "artist": "Kevin MacLeod",
      "credit": "Kevin MacLeod (incompetech.com), CC BY 4.0",
      "loop": true,                           # music/ambience: loopable; effects: pad loops
      "skip": ["*_preview.*"],               # file patterns to leave out
      "category": "Combat",                   # effects: pad category
      "duck": true,                           # effects: duck music/ambience while playing
      "favorite": false,                      # effects
      "group": "name" | "folder" | "file",    # effects: how files become pads (default: name)
      "files": {"Song.mp3": {"title": "…", "tags": […], "artist": "…", "credit": "…", "loop": false, "skip": true}},
      "effects": {"Footstep": {"title": "Footsteps", "category": "Environment", "hotkey": "7",
                               "favorite": true, "loop": false, "duck": false}}
    }

Re-running the import is safe: files already in the library (same content) are skipped, and new
variants are added to an existing pad with the same name and category.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from backend.db import Database
from backend.media import SUPPORTED_AUDIO_EXTS, compute_sha256, ingest_audio_file

META_FILE = "citera.json"
# parallel conversions (ffmpeg); leave a few cores for playback and the analysis
IMPORT_WORKERS = max(1, min(8, (os.cpu_count() or 4) - 2))
KIND_ALIASES = {
    "music": "music",
    "zene": "music",
    "ambience": "ambience",
    "ambient": "ambience",
    "effects": "sfx",
    "effect": "sfx",
    "sfx": "sfx",
}
CATEGORIES = ("Combat", "Magic", "Environment", "Monsters", "Town")

GUIDE = """# Sound packs for Citera

This folder is not tracked by git. Put sound packs here, then press **Import** in Citera's library:
every new file is added at once, with the settings below.

## Where to put things

    music/<pack>/...      songs (analysed automatically for adaptive music)
    ambience/<pack>/...   background layers (they loop)
    effects/<pack>/...    soundboard pads

In `effects/`, numbered files become variants of one pad: `footstep00.ogg` … `footstep09.ogg`
make one "Footstep" pad that plays a random variant each time.

## Settings: citera.json

Any folder may contain a `citera.json`. It applies to that folder and everything below it;
a deeper file overrides a shallower one. Everything is optional.

Files that are not inside `music/`, `ambience/` or `effects/` (and have no `"kind"` in a
`citera.json`) are skipped and listed after the import.

```json
{
  "kind": "ambience",
  "tags": ["fantasy", "tavern"],
  "artist": "Tabletop Audio",
  "credit": "Tabletop Audio (tabletopaudio.com), CC BY-NC-ND 4.0",
  "loop": true,
  "skip": ["*_preview.*"],
  "category": "Combat",
  "duck": true,
  "favorite": false,
  "group": "name",
  "files": {
    "Some Song.mp3": { "title": "A nicer title", "tags": ["boss"], "loop": false }
  },
  "effects": {
    "Footstep": { "title": "Footsteps", "category": "Environment", "hotkey": "7", "favorite": true }
  }
}
```

| Key | Meaning |
|---|---|
| `kind` | `music`, `ambience` or `effects`. Normally the top folder decides. |
| `tags` | Added to every file below (searchable in the library). Folder names are added as tags too. |
| `artist` | Artist / creator, shown in the library and searchable. |
| `credit` | Author / licence line, kept with every track (shown on hover in the library). Needed for CC BY music. |
| `loop` | Music / ambience: loopable. Effects: the pad loops instead of playing once. |
| `skip` | File name patterns to leave out. |
| `category` | Effects: `Combat`, `Magic`, `Environment`, `Monsters` or `Town` (default: `Environment`). |
| `duck` | Effects: turn music and ambience down while the effect plays (default: true). |
| `favorite` | Effects: show the pad under Favourites. |
| `group` | Effects: `name` (numbered files form one pad – default), `folder` (each folder is one pad), `file` (every file is its own pad). |
| `files` | Per-file settings, by file name: `title`, `tags`, `artist`, `credit`, `loop`, `skip: true`. |
| `effects` | Per-pad settings, by pad name (as shown in Citera): `title`, `category`, `hotkey` (`0`–`9`), `favorite`, `loop`, `duck`. |

Importing again is safe: files already in the library are skipped.
"""


def ensure_soundpacks_dir(root: Path) -> None:
    """Create the folder layout and the guide (never overwrites anything)."""
    for sub in ("music", "ambience", "effects"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    guide = root / "README.md"
    if not guide.exists():
        guide.write_text(GUIDE, encoding="utf-8")


def pretty_title(stem: str) -> str:
    s = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", stem)  # camelCase -> camel Case
    s = re.sub(r"[_\-]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:1].upper() + s[1:] if s else stem


def variant_key(stem: str) -> str:
    """footstep00 / sword_03 / Door Creak (2) / knifeSlice2 -> one pad name."""
    base = re.sub(r"[\s_\-.]*\(?\d+\)?$", "", stem).strip(" _-.")
    return pretty_title(base or stem)


def _load_meta(folder: Path, errors: list[str]) -> dict[str, Any]:
    path = folder / META_FILE
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict):
            return data
        errors.append(f"{path}: not a JSON object")
    except (OSError, json.JSONDecodeError) as exc:
        errors.append(f"{path}: {exc}")
    return {}


def _merged_meta(root: Path, folder: Path, cache: dict[Path, dict[str, Any]], errors: list[str]) -> dict[str, Any]:
    """citera.json settings of every folder from root down to ``folder``; tags and per-pad settings accumulate."""
    if folder in cache:
        return cache[folder]
    parent = {} if folder == root else _merged_meta(root, folder.parent, cache, errors)
    own = _load_meta(folder, errors)
    merged = {**parent, **{k: v for k, v in own.items() if k not in ("tags", "effects", "files", "skip")}}
    merged["tags"] = list(dict.fromkeys([*parent.get("tags", []), *[str(t) for t in own.get("tags", [])]]))
    merged["skip"] = [*parent.get("skip", []), *[str(p) for p in own.get("skip", [])]]
    merged["effects"] = {**parent.get("effects", {}), **(own.get("effects") or {})}
    merged["files"] = own.get("files") or {}  # per-file settings only apply in their own folder
    cache[folder] = merged
    return merged


def _kind_for(rel: Path, meta: dict[str, Any]) -> str | None:
    if meta.get("kind"):
        return KIND_ALIASES.get(str(meta["kind"]).lower())
    for part in rel.parts[:-1]:
        if part.lower() in KIND_ALIASES:
            return KIND_ALIASES[part.lower()]
    return None


def _folder_tags(rel: Path) -> list[str]:
    return [p.lower() for p in rel.parts[:-1] if p.strip() and p.lower() not in KIND_ALIASES]


def import_soundpacks(
    *,
    db: Database,
    root: Path,
    default_kind: str = "music",
    progress: Callable[[int, int], None] | None = None,
    on_track: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Import every new audio file under ``root``; effects become pads (effect groups) with variants."""
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []
    cache: dict[Path, dict[str, Any]] = {}
    files = sorted(p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in SUPPORTED_AUDIO_EXTS)
    # in a sound-pack layout (music/ ambience/ effects/), files outside those folders are left alone:
    # guessing would turn a whole effects bundle into music
    layout = any((root / sub).is_dir() for sub in ("music", "ambience", "effects"))
    unsorted: dict[str, int] = {}

    imported: list[dict[str, Any]] = []
    skipped = 0
    # pad key -> settings and variant track ids (new or already in the library)
    pads: dict[tuple[str, str], dict[str, Any]] = {}

    # 1) plan: settings for every file (cheap, sequential)
    plan: list[dict[str, Any]] = []
    for item in files:
        rel = item.relative_to(root)
        meta = _merged_meta(root, item.parent, cache, errors)
        fmeta = meta["files"].get(item.name) or {}
        if fmeta.get("skip") or any(fnmatch.fnmatch(item.name, pat) for pat in meta["skip"]):
            continue
        kind = KIND_ALIASES.get(str(fmeta.get("kind", "")).lower()) or _kind_for(rel, meta)
        if kind is None:
            if layout:
                unsorted[rel.parts[0]] = unsorted.get(rel.parts[0], 0) + 1
                continue
            kind = default_kind
        plan.append({"item": item, "rel": rel, "meta": meta, "fmeta": fmeta, "kind": kind})

    # 2) hash + convert in parallel: ffmpeg is single-threaded, a big pack keeps every core busy
    def hash_one(entry: dict[str, Any]) -> None:
        try:
            entry["hash"] = compute_sha256(entry["item"])
        except Exception as exc:
            entry["error"] = f"{entry['rel']}: {exc}"

    with ThreadPoolExecutor(max_workers=IMPORT_WORKERS) as pool:
        list(pool.map(hash_one, plan))

    first_of_hash: dict[str, dict[str, Any]] = {}
    to_ingest: list[dict[str, Any]] = []
    for entry in plan:
        if "error" in entry:
            continue
        existing = db.find_track_by_hash(entry["hash"])
        if existing:
            entry["track"] = existing
            skipped += 1
        elif entry["hash"] in first_of_hash:  # the same file twice in this import
            entry["same_as"] = first_of_hash[entry["hash"]]
            skipped += 1
        else:
            first_of_hash[entry["hash"]] = entry
            to_ingest.append(entry)

    done = 0
    done_lock = threading.Lock()

    def ingest_one(entry: dict[str, Any]) -> None:
        nonlocal done
        meta, fmeta, kind, item, rel = entry["meta"], entry["fmeta"], entry["kind"], entry["item"], entry["rel"]
        tags = list(dict.fromkeys([*_folder_tags(rel), *meta["tags"], *[str(t) for t in fmeta.get("tags", [])]]))
        loop = fmeta.get("loop", meta.get("loop"))
        try:
            entry["track"] = ingest_audio_file(
                db=db,
                source_path=item,
                original_filename=item.name,
                title=str(fmeta.get("title") or pretty_title(item.stem)),
                kind=kind,
                tags=tags,
                # effect variants play once; the pad itself carries the loop setting
                loopable=False if kind == "sfx" else (bool(loop) if loop is not None else True),
                credit=str(fmeta.get("credit", meta.get("credit", "")) or ""),
                artist=str(fmeta.get("artist", meta.get("artist", "")) or ""),
                source_hash=entry["hash"],
            )
            if on_track:
                on_track(entry["track"])
        except Exception as exc:  # one broken file must not stop the whole import
            entry["error"] = f"{rel}: {exc}"
        with done_lock:
            done += 1
            if progress:
                progress(done, len(to_ingest))

    # music first, so its (long) analysis can start while the rest is still converting
    order = sorted(to_ingest, key=lambda e: e["kind"] != "music")
    with ThreadPoolExecutor(max_workers=IMPORT_WORKERS) as pool:
        list(pool.map(ingest_one, order))

    # 3) results and pads, in file order
    new_ids = {id(e) for e in to_ingest}
    for entry in plan:
        if "same_as" in entry:
            entry["track"] = entry["same_as"].get("track")
        if "error" in entry or not entry.get("track"):
            if "error" in entry:
                errors.append(entry["error"])
            continue
        track, meta, fmeta, kind, item = entry["track"], entry["meta"], entry["fmeta"], entry["kind"], entry["item"]
        if id(entry) in new_ids:
            imported.append(track)
        if kind != "sfx":
            continue
        group_mode = str(meta.get("group", "name"))
        # a per-file title names the pad too ("Sword Hit 01" and "Sword Hit 02" -> pad "Sword Hit")
        stem = str(fmeta.get("title") or item.stem)
        if group_mode == "folder":
            name = pretty_title(item.parent.name)
        elif group_mode == "file":
            name = pretty_title(stem)
        else:
            name = variant_key(stem)
        pmeta = meta["effects"].get(name) or {}
        title = str(pmeta.get("title") or name)
        category = str(pmeta.get("category") or meta.get("category") or "Environment")
        pad = pads.setdefault(
            (title, category),
            {
                "title": title,
                "category": category,
                "hotkey": str(pmeta["hotkey"]) if pmeta.get("hotkey") is not None else None,
                "loopable": bool(pmeta.get("loop", meta.get("loop", False))),
                "duck": bool(pmeta.get("duck", meta.get("duck", True))),
                "favorite": bool(pmeta.get("favorite", meta.get("favorite", False))),
                "ids": [],
            },
        )
        if track["id"] not in pad["ids"]:
            pad["ids"].append(track["id"])

    for top, count in unsorted.items():
        errors.append(
            f"{top}: {count} file(s) skipped, not inside music/, ambience/ or effects/ "
            '(move the folder there, or add a citera.json with "kind")'
        )

    created = updated = 0
    existing_groups = {(g["title"], g["category"]): g for g in db.list_effect_groups()}
    for key, pad in pads.items():
        group = existing_groups.get(key)
        if group:
            new_ids = [t for t in pad["ids"] if t not in group["variant_track_ids"]]
            if new_ids:
                db.update_effect_group(group["id"], variant_track_ids=[*group["variant_track_ids"], *new_ids])
                updated += 1
            continue
        db.create_effect_group(
            title=pad["title"],
            category=pad["category"],
            hotkey=pad["hotkey"],
            loopable=pad["loopable"],
            duck_enabled=pad["duck"],
            favorite=pad["favorite"],
            variant_track_ids=pad["ids"],
        )
        created += 1

    return {
        "folder": str(root),
        "imported_count": len(imported),
        "skipped_count": skipped,
        "effect_groups_created": created,
        "effect_groups_updated": updated,
        "errors": errors,
        "tracks": imported,
    }
