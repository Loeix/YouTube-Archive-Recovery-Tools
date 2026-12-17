"""Rapport CSV (une ligne par vidéo) et état de reprise d'une récupération."""

from __future__ import annotations

import csv
import json
import os
import threading
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from pathlib import Path

REPORT_NAME = "rapport.csv"
STATE_NAME = "etat_recuperation.json"

OK = "OK"
FAILED = "ECHEC"
OTHER_CHANNEL = "AUTRE_CHAINE"


@dataclass
class VideoRecord:
    video_id: str
    statut: str = ""
    titre: str = ""
    date_publication: str = ""
    chaine_id: str = ""
    dossier: str = ""
    detail: str = ""
    source: str = ""
    maj: str = ""


FIELDNAMES = [f.name for f in fields(VideoRecord)]


def _atomic_write(path: Path, write) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        write(fh)
    os.replace(tmp, path)


class Report:
    """Rapport réécrit entièrement à chaque mise à jour, pour qu'il reste
    valide même si l'appli est coupée en plein milieu."""

    def __init__(self, folder: Path):
        self.path = folder / REPORT_NAME
        self.records: dict[str, VideoRecord] = {}
        self._lock = threading.RLock()
        if self.path.exists():
            self._load()

    def _load(self) -> None:
        with open(self.path, encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                vid = (row.get("video_id") or "").strip()
                if not vid:
                    continue
                # Compatibilité avec les rapports de la version 1 (colonne « status »)
                statut = row.get("statut") or row.get("status") or ""
                record = VideoRecord(video_id=vid, statut=statut)
                for name in FIELDNAMES[2:]:
                    if row.get(name):
                        setattr(record, name, row[name])
                if not record.detail and row.get("capture_utilisee"):
                    record.detail = f"capture {row['capture_utilisee']}"
                self.records[vid] = record

    def get(self, video_id: str) -> VideoRecord | None:
        return self.records.get(video_id)

    def update(self, record: VideoRecord) -> None:
        record.maj = datetime.now().isoformat(timespec="seconds")
        with self._lock:
            self.records[record.video_id] = record
            self.save()

    def save(self) -> None:
        def write(fh):
            writer = csv.DictWriter(fh, fieldnames=FIELDNAMES)
            writer.writeheader()
            for rec in sorted(self.records.values(), key=lambda r: (r.date_publication or "9", r.video_id)):
                writer.writerow(asdict(rec))

        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            _atomic_write(self.path, write)


@dataclass
class RecoveryState:
    """Ce qui a déjà été exploré, pour ne pas tout refaire à la reprise."""

    channel: str = ""
    channel_id: str = ""
    channel_title: str = ""
    aliases: list[str] = field(default_factory=list)
    snapshots_scanned: list[str] = field(default_factory=list)
    video_ids: list[str] = field(default_factory=list)
    discovery_done: bool = False
    thorough: bool = False
    archive_org_searched: bool = False

    @classmethod
    def load(cls, folder: Path) -> "RecoveryState":
        path = folder / STATE_NAME
        if not path.exists():
            return cls()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            known = {f.name for f in fields(cls)}
            return cls(**{k: v for k, v in data.items() if k in known})
        except (ValueError, TypeError):
            return cls()

    def save(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        _atomic_write(folder / STATE_NAME,
                      lambda fh: json.dump(asdict(self), fh, ensure_ascii=False, indent=1))
