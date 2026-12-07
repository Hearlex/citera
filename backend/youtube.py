"""Phase 4 – YouTube stream sources (embedded IFrame player, no download, no analysis)."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
    "www.youtube-nocookie.com",
    "youtube-nocookie.com",
}


class YouTubeError(ValueError):
    pass


@dataclass
class YouTubeRef:
    video_id: str
    start_sec: int = 0

    @property
    def watch_url(self) -> str:
        return f"https://www.youtube.com/watch?v={self.video_id}"


def _parse_time(value: str) -> int:
    """'90', '90s', '1m30s', '1h2m3s' -> seconds."""
    value = value.strip().lower()
    if value.isdigit():
        return int(value)
    total = 0
    for amount, unit in re.findall(r"(\d+)([hms])", value):
        total += int(amount) * {"h": 3600, "m": 60, "s": 1}[unit]
    return total


def parse_youtube_url(text: str) -> YouTubeRef:
    """Accepts watch / youtu.be / shorts / embed / live / music links or a bare 11-char id."""
    raw = (text or "").strip()
    if VIDEO_ID_RE.match(raw):
        return YouTubeRef(raw)
    if not raw:
        raise YouTubeError("Empty YouTube link")
    if "://" not in raw:
        raw = "https://" + raw
    parsed = urllib.parse.urlparse(raw)
    host = (parsed.hostname or "").lower()
    if host not in YOUTUBE_HOSTS:
        raise YouTubeError("This is not a YouTube link")
    query = urllib.parse.parse_qs(parsed.query)
    video_id = ""
    if host == "youtu.be":
        video_id = parsed.path.strip("/").split("/")[0]
    elif "v" in query:
        video_id = query["v"][0]
    else:
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) >= 2 and parts[0] in ("shorts", "embed", "live", "v"):
            video_id = parts[1]
    if not VIDEO_ID_RE.match(video_id):
        raise YouTubeError("No video id in the link (playlists are not supported)")
    start = 0
    for key in ("t", "start"):
        if key in query:
            start = _parse_time(query[key][0])
            break
    return YouTubeRef(video_id, start)


def fetch_oembed(ref: YouTubeRef, timeout: float = 6.0) -> dict[str, str]:
    """Title/author/thumbnail via YouTube oEmbed. Also tells whether the video may be embedded."""
    url = "https://www.youtube.com/oembed?" + urllib.parse.urlencode({"url": ref.watch_url, "format": "json"})
    req = urllib.request.Request(url, headers={"User-Agent": "Citera/0.1"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - fixed https host
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise YouTubeError("The video owner does not allow embedding") from exc
        if exc.code in (400, 404):
            raise YouTubeError("The video was not found or is private") from exc
        raise YouTubeError(f"YouTube hiba ({exc.code})") from exc
    return {
        "title": str(data.get("title") or ""),
        "author": str(data.get("author_name") or ""),
        "thumbnail_url": str(data.get("thumbnail_url") or ""),
    }


def thumbnail_for(video_id: str) -> str:
    return f"https://i.ytimg.com/vi/{video_id}/mqdefault.jpg"
