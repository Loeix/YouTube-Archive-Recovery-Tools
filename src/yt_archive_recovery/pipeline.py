"""Déroulé complet d'une récupération : identification de la chaîne,
exploration des captures, puis téléchargement vidéo par vidéo.

Ce module n'affiche rien lui-même : il signale tout à un « listener »,
ce qui permet de le brancher sur l'interface graphique ou sur la console."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .downloader import DownloadResult, download_video
from .report import FAILED, OK, OTHER_CHANNEL, RecoveryState, Report, VideoRecord
from .wayback import Cancelled, WaybackClient, extract_video_ids, format_timestamp, parse_channel

# États intermédiaires, uniquement pour l'affichage
PENDING = "EN_ATTENTE"
RUNNING = "EN_COURS"

# Pauses successives quand Archive.org renvoie « trop de requêtes »
BACKOFF_SECONDS = (60, 180, 300)


class Listener(Protocol):
    def log(self, message: str) -> None: ...
    def stage(self, title: str, done: int, total: int) -> None: ...
    def video(self, record: VideoRecord) -> None: ...
    def download_progress(self, fraction: float | None, text: str) -> None: ...


@dataclass
class Options:
    channel: str
    output_dir: Path
    only_this_channel: bool = True
    retry_failed: bool = False
    write_metadata: bool = True
    delay: float = 1.5
    thorough: bool = False


@dataclass
class Summary:
    found: int = 0
    ok: int = 0
    failed: int = 0
    other_channel: int = 0
    cancelled: bool = False


class Recovery:
    def __init__(self, options: Options, listener: Listener, cancel: threading.Event | None = None):
        self.opts = options
        self.ui = listener
        self.cancel = cancel or threading.Event()
        self.client = WaybackClient(delay=options.delay, cancel=self.cancel, log=listener.log)
        self.report = Report(options.output_dir)
        self.video_ids: list[str] = []

    def run(self) -> Summary:
        self.opts.output_dir.mkdir(parents=True, exist_ok=True)
        summary = Summary()
        try:
            channel_id = self._discover()
            self._download_all(channel_id)
        except Cancelled:
            summary.cancelled = True
            self.ui.log("Arrêté. Relancez avec le même dossier pour reprendre là où vous en étiez.")

        summary.found = len(self.video_ids)
        for vid in self.video_ids:
            rec = self.report.get(vid)
            status = rec.statut if rec else ""
            summary.ok += status == OK
            summary.failed += status == FAILED
            summary.other_channel += status == OTHER_CHANNEL
        return summary

    # ------------------------------------------------------------------

    def _add_videos(self, ids: list[str]) -> None:
        for vid in ids:
            self.video_ids.append(vid)
            self.ui.video(self.report.get(vid) or VideoRecord(vid, statut=PENDING))

    def _discover(self) -> str | None:
        out = self.opts.output_dir
        ref = parse_channel(self.opts.channel)
        state = RecoveryState.load(out)
        if state.channel and state.channel != ref.path:
            self.ui.log(f"Ce dossier contenait une autre chaîne ({state.channel}) : nouvelle exploration.")
            state = RecoveryState()
        state.channel = ref.path

        self.ui.stage("Identification de la chaîne", 0, 0)
        self.ui.log(f"Chaîne : {ref.url}")
        if not state.channel_id:
            state.channel_id = self.client.resolve_channel_id(ref) or ""
            if not state.channel_id:
                self.ui.log("Identifiant de chaîne introuvable : les vidéos d'autres chaînes ne pourront pas être écartées.")
        state.save(out)
        channel_id = state.channel_id or None

        # Les vidéos trouvées lors d'une session précédente s'affichent tout de suite
        self._add_videos(state.video_ids)
        if state.discovery_done and (state.thorough or not self.opts.thorough):
            self.ui.log(f"Exploration déjà faite lors d'une session précédente : {len(state.video_ids)} vidéo(s).")
            return channel_id

        self.ui.stage("Recherche des captures", 0, 0)
        refs = self.client.channel_bases(ref, channel_id)
        snapshots = self.client.find_channel_snapshots(refs, channel_id, thorough=self.opts.thorough)
        if not snapshots:
            self.ui.log("Aucune capture de cette chaîne sur Archive.org.")
            return channel_id

        self.ui.log(f"{len(snapshots)} capture(s) à explorer, du {format_timestamp(snapshots[0].timestamp)}"
                    f" au {format_timestamp(snapshots[-1].timestamp)}.")
        scanned = set(state.snapshots_scanned)
        seen = set(self.video_ids)
        for i, snap in enumerate(snapshots, 1):
            self.ui.stage("Exploration des captures", i, len(snapshots))
            if snap.key in scanned:
                continue
            html = self.client.fetch(snap)
            if html is None:
                continue  # sera retentée à la prochaine reprise
            new = sorted(extract_video_ids(html) - seen)
            if new:
                seen.update(new)
                self._add_videos(new)
                self.ui.log(f"  capture du {format_timestamp(snap.timestamp)} : "
                            f"+{len(new)} vidéo(s) (total {len(self.video_ids)})")
            scanned.add(snap.key)
            state.snapshots_scanned = sorted(scanned)
            state.video_ids = list(self.video_ids)
            state.save(out)

        state.discovery_done = True
        state.thorough = state.thorough or self.opts.thorough
        state.save(out)
        self.ui.log(f"Exploration terminée : {len(self.video_ids)} vidéo(s) trouvée(s).")
        return channel_id

    def _download_all(self, channel_id: str | None) -> None:
        skip = {OK, OTHER_CHANNEL} if self.opts.retry_failed else {OK, OTHER_CHANNEL, FAILED}
        todo = [v for v in self.video_ids if (r := self.report.get(v)) is None or r.statut not in skip]
        if not todo:
            self.ui.log("Rien de nouveau à télécharger.")
            return
        already = len(self.video_ids) - len(todo)
        if already:
            self.ui.log(f"{already} vidéo(s) déjà traitée(s) lors d'une session précédente.")
        self.ui.log(f"Téléchargement de {len(todo)} vidéo(s)…")

        expected = channel_id if self.opts.only_this_channel else None
        for i, vid in enumerate(todo, 1):
            self.client.check_cancel()
            self.ui.stage("Téléchargement des vidéos", i, len(todo))
            previous = self.report.get(vid) or VideoRecord(vid)
            self.ui.video(VideoRecord(vid, statut=RUNNING, titre=previous.titre))
            self.ui.log(f"[{i}/{len(todo)}] {vid}")

            result = self._download_with_backoff(vid, expected)
            self.ui.download_progress(None, "")
            if result.transient:
                # On n'enregistre rien : la vidéo sera retentée à la prochaine reprise
                self.ui.video(VideoRecord(vid, statut=PENDING, titre=previous.titre))
                self.ui.log(f"    Archive.org ne répond pas ({result.detail}) : vidéo reportée à la prochaine reprise.")
                continue
            record = VideoRecord(
                video_id=vid, statut=result.status,
                titre=result.title or previous.titre,
                date_publication=result.upload_date or previous.date_publication,
                chaine_id=result.channel_id or previous.chaine_id,
                dossier=result.folder.name if result.folder else "",
                detail=result.detail,
            )
            self.report.update(record)
            self.ui.video(record)
            if result.status == OK:
                self.ui.log(f"    récupérée : {result.title}")
            elif result.status == OTHER_CHANNEL:
                self.ui.log(f"    écartée ({result.detail})")
            else:
                self.ui.log(f"    échec : {result.detail}")
            self.client.pause()

    def _download_with_backoff(self, vid: str, expected_channel_id: str | None) -> DownloadResult:
        """Quand Archive.org sature (erreur 429…), on patiente de plus en plus
        longtemps avant de retenter, plutôt que de déclarer la vidéo introuvable."""
        for attempt, wait in enumerate((*BACKOFF_SECONDS, None), 1):
            result = download_video(
                vid, self.opts.output_dir, expected_channel_id=expected_channel_id,
                write_metadata=self.opts.write_metadata, cancel=self.cancel,
                delay=self.opts.delay, log=self.ui.log, progress=self.ui.download_progress,
            )
            if not result.transient or wait is None:
                return result
            self.ui.log(f"    Archive.org sature ({result.detail}). Nouvelle tentative dans {wait // 60} min…")
            self.ui.stage(f"Pause : Archive.org sature (tentative {attempt + 1})", 0, 0)
            self.client.pause(wait)
        return result
