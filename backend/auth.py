"""Session code authentication and QR code SVG generation."""

from __future__ import annotations

import hmac
import io

import qrcode
import qrcode.image.svg

from backend.db import Database


def normalize_session_code(code: str | None) -> str:
    """Normalize session codes for case-insensitive comparison."""
    return (code or "").strip().upper()


def verify_session_code(provided: str | None, db: Database) -> bool:
    """Verify the provided session code against the persisted session code."""
    expected = normalize_session_code(db.get_setting("session_code"))
    candidate = normalize_session_code(provided)
    if not expected:
        return True
    return bool(candidate) and hmac.compare_digest(candidate, expected)


def generate_qr_svg(data: str) -> str:
    """Render a clean SVG QR code string for a join URL."""
    factory = qrcode.image.svg.SvgPathImage
    img = qrcode.make(data, image_factory=factory, box_size=10, border=2)
    buf = io.BytesIO()
    img.save(buf)
    return buf.getvalue().decode("utf-8")
