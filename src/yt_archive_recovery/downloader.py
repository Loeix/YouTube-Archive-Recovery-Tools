"""Téléchargement d'une vidéo archivée avec yt-dlp (extracteur « ytarchive: »,
qui cherche lui-même les captures du flux vidéo sur la Wayback Machine)."""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import yt_dlp
from yt_dlp.utils import DownloadCancelled, DownloadError, ExtractorError

from .report import FAILED, OK, OTHER_CHANNEL
from .wayback import Cancelled

# « 2014-05-03 - Titre de la vidéo [dQw4w9WgXcQ] » ; la date est omise si inconnue
ENTRY_NAME = "%(upload_date>%Y-%m-%d|)s%(upload_date& - |)s%(title).120B [%(id)s]"
OUTTMPL = f"{ENTRY_NAME}/{ENTRY_NAME}.%(ext)s"

Progress = Callable[[float | None, str], None]


@dataclass
class DownloadResult:
    status: str
    title: str = ""
    upload_date: str = ""
    channel_id: str = ""
    folder: Path | None = None
    detail: str = ""
    # Erreur due à Archive.org (saturation, coupure) plutôt qu'à la vidéo : à retenter plus tard
    transient: bool = False


_TRANSIENT_RE = re.compile(
    r"429|Too Many Requests|timed out|Connection (?:aborted|reset|refused)|10054|10060|"
    r"Temporary failure|HTTP Error 50[234]|RemoteDisconnected",
    re.IGNORECASE,
)


def is_transient(message: str) -> bool:
    return bool(_TRANSIENT_RE.search(message))


class YdlLogger:
    def __init__(self, log: Callable[[str], None]):
        self.log = log
        self.last_error = ""
        self.warnings: list[str] = []

    def debug(self, msg: str) -> None:
        pass

    def info(self, msg: str) -> None:
        pass

    def warning(self, msg: str) -> None:
        # yt-dlp est très bavard quand Archive.org rame : on garde ses avertissements
        # pour comprendre un échec, sans encombrer le journal
        self.warnings.append(_clean(msg))

    def error(self, msg: str) -> None:
        self.last_error = _clean(msg)


def _clean(msg: str) -> str:
    msg = re.sub(r"\x1b\[[0-9;]*m", "", str(msg))
    msg = re.sub(r"^(ERROR|WARNING):\s*", "", msg)
    msg = re.sub(r"^\[[^\]]+\]\s*[\w-]{11}:\s*", "", msg)
    return msg.strip().splitlines()[0] if msg.strip() else "erreur inconnue"


def _format_date(raw: str | None) -> str:
    if raw and len(raw) == 8 and raw.isdigit():
        return f"{raw[:4]}-{raw[4:6]}-{raw[6:]}"
    return ""


def base_options(log: Callable[[str], None], logger: YdlLogger | None = None, delay: float = 1.0) -> dict:
    return {
        "quiet": True,
        "noprogress": True,
        "no_warnings": False,
        "logger": logger or YdlLogger(log),
        "retries": 4,
        "fragment_retries": 4,
        "socket_timeout": 30,
        "noplaylist": True,
        "windowsfilenames": True,
        "overwrites": False,
        # Espace les requêtes faites par yt-dlp pour éviter les erreurs 429 d'Archive.org
        "sleep_interval_requests": delay,
    }


def rename_descriptions(folder: Path) -> None:
    """Les descriptions sont plus pratiques à ouvrir en .txt."""
    for desc in folder.glob("*.description"):
        target = desc.with_suffix(".txt")
        if not target.exists():
            desc.rename(target)


def download_video(video_id: str, output_dir: Path, *, expected_channel_id: str | None,
                   write_metadata: bool, cancel: threading.Event, delay: float = 1.0,
                   log: Callable[[str], None], progress: Progress | None = None) -> DownloadResult:
    logger = YdlLogger(log)

    def hook(d: dict) -> None:
        if cancel.is_set():
            raise DownloadCancelled()
        if progress and d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            done = d.get("downloaded_bytes") or 0
            frac = done / total if total else None
            speed = d.get("speed")
            text = f"{done / 1e6:.1f} Mo" + (f" / {total / 1e6:.1f} Mo" if total else "")
            if speed:
                text += f" — {speed / 1e6:.2f} Mo/s"
            progress(frac, text)

    opts = base_options(log, logger, delay) | {
        "paths": {"home": str(output_dir)},
        "outtmpl": {"default": OUTTMPL},
        "progress_hooks": [hook],
        "writethumbnail": write_metadata,
        "writedescription": write_metadata,
        "writeinfojson": write_metadata,
    }

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"ytarchive:{video_id}", download=False, process=False)
            if cancel.is_set():
                raise Cancelled()
            result = DownloadResult(
                status=OK,
                title=info.get("title") or "",
                upload_date=_format_date(info.get("upload_date")),
                channel_id=info.get("channel_id") or "",
            )
            if expected_channel_id and result.channel_id and result.channel_id != expected_channel_id:
                result.status = OTHER_CHANNEL
                result.detail = f"publiée par {info.get('uploader') or result.channel_id}"
                return result

            info = ydl.process_ie_result(info, download=True)
            downloads = info.get("requested_downloads") or []
            path = downloads[0].get("filepath") if downloads else None
            result.folder = Path(path).parent if path else Path(ydl.prepare_filename(info)).parent
            if write_metadata and result.folder.exists():
                rename_descriptions(result.folder)
            return result
    except DownloadCancelled:
        raise Cancelled()
    except (DownloadError, ExtractorError) as exc:
        detail = logger.last_error or _clean(str(exc))
        transient = is_transient(detail) or sum(map(is_transient, logger.warnings)) >= 2
        return DownloadResult(status=FAILED, detail=detail, transient=transient)
