"""Deuxième source : les copies de vidéos déposées sur archive.org par des
internautes (outil « tubeup » et équivalents), sous la forme d'items nommés
« youtube-<ID> » contenant la vidéo, sa miniature, sa description et son .info.json.

Beaucoup de vidéos absentes de la Wayback Machine s'y trouvent."""

from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import requests

from .wayback import Busy, Cancelled, WaybackClient

METADATA_API = "https://archive.org/metadata/"
SEARCH_API = "https://archive.org/advancedsearch.php"
DOWNLOAD_URL = "https://archive.org/download/"

VIDEO_EXTS = (".mp4", ".mkv", ".webm", ".flv", ".mov", ".avi", ".3gp", ".m4v", ".ogv")
SIDE_EXTS = (".info.json", ".description", ".jpg", ".jpeg", ".png", ".webp", ".vtt", ".srt", ".ass")
_ITEM_ID_RE = re.compile(r"^youtube-([A-Za-z0-9_-]{11})$")
_UC_RE = re.compile(r"UC[A-Za-z0-9_-]{22}")

Progress = Callable[[float | None, str], None]


@dataclass
class ArchiveItem:
    identifier: str
    title: str = ""
    date: str = ""
    creator: str = ""
    description: str = ""
    files: list[dict] = field(default_factory=list)

    def video_file(self) -> dict | None:
        """Le meilleur fichier vidéo : l'original de préférence, sinon le plus gros."""
        videos = [f for f in self.files
                  if f.get("name", "").lower().endswith(VIDEO_EXTS) and f.get("private") != "true"]
        if not videos:
            return None
        return max(videos, key=lambda f: (f.get("source") == "original", int(f.get("size") or 0)))

    def side_files(self) -> list[dict]:
        return [f for f in self.files
                if f.get("name", "").lower().endswith(SIDE_EXTS) and f.get("private") != "true"
                and f.get("source") == "original" and not f.get("name", "").startswith("__ia_thumb")]

    def channel_ids(self) -> set[str]:
        return set(_UC_RE.findall(self.description))


def item_identifier(video_id: str) -> str:
    return f"youtube-{video_id}"


def find_item(client: WaybackClient, video_id: str) -> ArchiveItem | None:
    """Cherche l'item archive.org d'une vidéo. Lève `Busy` si archive.org ne répond pas."""
    ident = item_identifier(video_id)
    resp = client.get(METADATA_API + ident, timeout=45)
    if resp.status_code == 404:
        return None
    if not resp.ok:
        raise Busy(f"HTTP {resp.status_code}")
    try:
        data = resp.json()
    except ValueError:
        return None
    if not isinstance(data, dict) or not data.get("files") or data.get("is_dark"):
        return None
    meta = data.get("metadata") or {}

    def text(key: str) -> str:
        value = meta.get(key, "")
        return " ".join(value) if isinstance(value, list) else str(value or "")

    return ArchiveItem(ident, title=text("title"), date=text("date")[:10], creator=text("creator"),
                       description=text("description"), files=list(data["files"]))


def search_channel_videos(client: WaybackClient, channel_id: str | None, title: str = "") -> set[str]:
    """IDs des vidéos de la chaîne déposées sur archive.org."""
    terms = []
    if channel_id:
        terms.append(f'"{channel_id}"')
    if title and len(title) >= 3:
        terms.append(f'creator:"{title.replace(chr(34), "")}"')
    if not terms:
        return set()
    query = f"identifier:youtube-* AND ({' OR '.join(terms)})"
    ids: set[str] = set()
    for page in range(1, 21):
        try:
            resp = client.get(SEARCH_API, timeout=60, params=[
                ("q", query), ("fl[]", "identifier"), ("rows", "1000"), ("page", str(page)), ("output", "json")])
            resp.raise_for_status()
            docs = resp.json().get("response", {}).get("docs", [])
        except (requests.RequestException, ValueError, Busy, AttributeError) as exc:
            client.log(f"Recherche sur archive.org impossible : {exc}")
            break
        for doc in docs:
            match = _ITEM_ID_RE.match(str(doc.get("identifier", "")))
            if match:
                ids.add(match.group(1))
        if len(docs) < 1000:
            break
    return ids


def _safe(name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    return name[:120].rstrip(" .") or "video"


def entry_name(video_id: str, title: str, date: str) -> str:
    """Même nommage que les vidéos de la Wayback Machine : « 2014-05-03 - Titre [ID] »."""
    prefix = f"{date} - " if re.match(r"^\d{4}-\d{2}-\d{2}$", date or "") else ""
    return f"{prefix}{_safe(title or video_id)} [{video_id}]"


def download_file(client: WaybackClient, url: str, target: Path, size: int | None,
                  cancel: threading.Event, progress: Progress | None = None) -> None:
    """Téléchargement reprenable (fichier .part + en-tête Range)."""
    if target.exists() and (not size or target.stat().st_size == size):
        return
    part = target.with_name(target.name + ".part")
    done = part.stat().st_size if part.exists() else 0
    headers = {"Range": f"bytes={done}-"} if done else {}
    client.limiter.wait()
    with client.session.get(url, stream=True, timeout=60, headers=headers) as resp:
        if resp.status_code == 416:  # déjà complet
            part.replace(target)
            return
        if resp.status_code in (429, 503):
            raise Busy(f"HTTP {resp.status_code}")
        resp.raise_for_status()
        if done and resp.status_code != 206:
            done = 0  # le serveur ignore la reprise : on recommence
        with open(part, "ab" if done else "wb") as fh:
            for chunk in resp.iter_content(1 << 16):
                if cancel.is_set():
                    raise Cancelled()
                fh.write(chunk)
                done += len(chunk)
                if progress:
                    text = f"{done / 1e6:.1f} Mo" + (f" / {size / 1e6:.1f} Mo" if size else "")
                    progress(done / size if size else None, text + " (archive.org)")
    if size and part.stat().st_size != size:
        raise Busy("téléchargement incomplet")
    part.replace(target)


def read_info_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
