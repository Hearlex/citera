"""Configuration paths and runtime settings for Citera."""

from __future__ import annotations

import json
import os
import socket
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
LIBRARY_DIR = BASE_DIR / "library"
CERTS_DIR = BASE_DIR / "certs"
IMPORT_DIR = BASE_DIR / "soundpacks"  # sound packs to import (not tracked by git)
DB_PATH = BASE_DIR / "citera.db"
PRESETS_PATH = BASE_DIR / "presets.json"
WEB_DIST_DIR = BASE_DIR / "web" / "dist"


def detect_lan_ips() -> list[str]:
    """Best-effort detection of local non-loopback IPv4 addresses."""
    ips: set[str] = set()
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127."):
                ips.add(ip)
    except OSError:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127."):
                ips.add(ip)
    except OSError:
        pass
    return sorted(ips)


@dataclass
class ServerConfig:
    """Server startup configuration."""

    host: str = field(default_factory=lambda: os.getenv("CITERA_HOST", "0.0.0.0"))
    https_enabled: bool = field(
        default_factory=lambda: os.getenv("CITERA_HTTPS", "1").lower() not in {"0", "false", "no"}
    )
    port: int = field(
        default_factory=lambda: int(
            os.getenv("CITERA_PORT", "8443" if os.getenv("CITERA_HTTPS", "1").lower() not in {"0", "false", "no"} else "8000")
        )
    )
    public_host: str | None = field(default_factory=lambda: os.getenv("CITERA_PUBLIC_HOST") or None)
    default_session_code: str = field(default_factory=lambda: os.getenv("CITERA_SESSION_CODE", "KOCSMA-42"))
    cert_path: Path = field(default_factory=lambda: Path(os.getenv("CITERA_CERT_FILE", str(CERTS_DIR / "cert.pem"))))
    key_path: Path = field(default_factory=lambda: Path(os.getenv("CITERA_KEY_FILE", str(CERTS_DIR / "key.pem"))))
    enable_auto_analysis: bool = field(
        default_factory=lambda: os.getenv("CITERA_AUTO_ANALYSIS", "1").lower() not in {"0", "false", "no"}
    )


def load_presets() -> dict[str, Any]:
    """Load presets.json with safe defaults if missing."""
    defaults: dict[str, Any] = {
        "fade": {
            "default_transition_ms": 4000,
            "default_element_fade_ms": 2000,
            "quick_fade_out_ms": 3000,
            "ambience_loop_crossfade_ms": 1500,
        },
        "ducking": {
            "music_duck_gain": 0.28,
            "ambience_duck_gain": 0.42,
            "attack_ms": 180,
            "release_ms": 650,
            "narration_music_gain": 0.2,
            "narration_ambience_gain": 0.3,
            "narration_fade_ms": 3000,
        },
        "sync": {
            "schedule_lead_ms": 140,
            "clock_ping_interval_ms": 5000,
        },
    }
    from backend.adaptive import DEFAULT_ADAPTIVE_PRESETS, DEFAULT_MOOD_MAPPING, DEFAULT_PLACES

    defaults["adaptive"] = dict(DEFAULT_ADAPTIVE_PRESETS)
    defaults["mood_mapping"] = json.loads(json.dumps(DEFAULT_MOOD_MAPPING))
    defaults["places"] = json.loads(json.dumps(DEFAULT_PLACES))
    if not PRESETS_PATH.exists():
        return defaults
    try:
        data = json.loads(PRESETS_PATH.read_text(encoding="utf-8"))
        for key, value in defaults.items():
            if key not in data:
                data[key] = value
            elif isinstance(value, dict) and isinstance(data[key], dict):
                for sub_key, sub_value in value.items():
                    data[key].setdefault(sub_key, sub_value)
        return data
    except Exception:
        return defaults
