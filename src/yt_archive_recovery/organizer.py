"""Range un dossier produit par la version 1 (toutes les vidéos à plat,
nommées « ID - Titre.ext ») : un sous-dossier par vidéo, avec sa miniature
et sa description récupérées sur la Wayback Machine."""

from __future__ import annotations

import re
import shutil
import threading
from pathlib import Path
from typing import Callable

import yt_dlp
from yt_dlp.utils import DownloadError, ExtractorError

from .downloader import YdlLogger, base_options, rename_descriptions
from .report import Report
from .wayback import Cancelled

LEGACY_FILE_RE = re.compile(r"^([A-Za-z0-9_-]{11}) - (.+)\.(mp4|mkv|webm|m4a|flv|3gp)$", re.IGNORECASE)


def find_legacy_videos(folder: Path) -> list[tuple[str, Path]]:
    found = []
    for path in sorted(folder.iterdir()):
        match = LEGACY_FILE_RE.match(path.name)
        if path.is_file() and match:
            found.append((match.group(1), path))
    return found


def organize_folder(folder: Path, log: Callable[[str], None],
                    cancel: threading.Event | None = None,
                    stage: Callable[[str, int, int], None] | None = None) -> int:
    """Renvoie le nombre de vidéos rangées."""
    cancel = cancel or threading.Event()
    videos = find_legacy_videos(folder)
    if not videos:
        log("Aucune vidéo à ranger (fichiers « ID - Titre.mp4 ») dans ce dossier.")
        return 0

    report = Report(folder)
    log(f"{len(videos)} vidéo(s) à ranger.")
    for i, (video_id, source) in enumerate(videos, 1):
        if cancel.is_set():
            raise Cancelled()
        if stage:
            stage("Rangement", i, len(videos))
        name = source.stem.rstrip(". ")
        target_dir = folder / name
        target_dir.mkdir(exist_ok=True)
        shutil.move(str(source), str(target_dir / source.name))
        log(f"[{i}/{len(videos)}] {name}")

        record = report.get(video_id)
        capture = ""
        if record and record.detail.startswith("capture "):
            capture = record.detail.split()[1]
        url = f"ytarchive:{video_id}:{capture}" if len(capture) == 14 else f"ytarchive:{video_id}"

        logger = YdlLogger(log)
        opts = base_options(log, logger) | {
            "skip_download": True,
            "writethumbnail": True,
            "writedescription": True,
            "outtmpl": {"default": str(target_dir / name).replace("%", "%%") + ".%(ext)s"},
        }
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.extract_info(url, download=True)
            rename_descriptions(target_dir)
            log("    miniature et description récupérées")
        except (DownloadError, ExtractorError) as exc:
            log(f"    métadonnées indisponibles : {logger.last_error or exc}")
        if record:
            record.dossier = name
            report.update(record)
        if cancel.wait(1.5):
            raise Cancelled()
    return len(videos)
