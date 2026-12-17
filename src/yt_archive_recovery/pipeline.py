"""Déroulé complet d'une récupération : identification de la chaîne,
exploration des captures, puis récupération vidéo par vidéo (en parallèle).

Pour chaque vidéo :
1. vérification express auprès de la Wayback Machine (une seule requête) ;
2. si le fichier y est archivé, téléchargement avec yt-dlp ;
3. sinon (ou en cas d'échec), recherche d'une copie déposée sur archive.org.

Ce module n'affiche rien lui-même : il signale tout à un « listener »,
ce qui permet de le brancher sur l'interface graphique ou sur la console.
Les méthodes du listener peuvent être appelées depuis plusieurs threads."""

from __future__ import annotations

import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Protocol

from . import archive_items
from .downloader import DownloadResult, download_item, download_video
from .report import FAILED, OK, OTHER_CHANNEL, RecoveryState, Report, VideoRecord
from .wayback import (
    Busy, Cancelled, ChannelRef, Snapshot, WaybackClient, extract_channel_aliases, extract_channel_id,
    extract_video_ids, format_timestamp, parse_channel,
)

# États intermédiaires, uniquement pour l'affichage
PENDING = "EN_ATTENTE"
RUNNING = "EN_COURS"

# Pauses successives quand Archive.org renvoie « trop de requêtes » pendant un téléchargement
BACKOFF_SECONDS = (60, 180, 300)
NOT_ARCHIVED = "fichier vidéo non archivé"


class Listener(Protocol):
    def log(self, message: str) -> None: ...
    def stage(self, title: str, done: int, total: int) -> None: ...
    def video(self, record: VideoRecord) -> None: ...
    def download_progress(self, video_id: str, fraction: float | None, text: str) -> None: ...


@dataclass
class Options:
    channel: str
    output_dir: Path
    only_this_channel: bool = True
    retry_failed: bool = False
    write_metadata: bool = True
    delay: float = 0.6          # intervalle minimal entre deux requêtes à Archive.org (tous threads)
    thorough: bool = False
    workers: int = 3            # vidéos traitées en même temps
    use_archive_org: bool = True


@dataclass
class Summary:
    found: int = 0
    ok: int = 0
    failed: int = 0
    other_channel: int = 0
    from_archive_org: int = 0
    postponed: int = 0
    cancelled: bool = False


class Recovery:
    def __init__(self, options: Options, listener: Listener, cancel: threading.Event | None = None):
        self.opts = options
        self.ui = listener
        self.cancel = cancel or threading.Event()
        self.client = WaybackClient(delay=options.delay, cancel=self.cancel, log=listener.log)
        self.report = Report(options.output_dir)
        self.video_ids: list[str] = []
        self._ids_lock = threading.Lock()
        self.postponed = 0

    @property
    def workers(self) -> int:
        return max(1, min(8, int(self.opts.workers or 1)))

    def run(self) -> Summary:
        self.opts.output_dir.mkdir(parents=True, exist_ok=True)
        summary = Summary()
        start = time.monotonic()
        try:
            channel_id = self._discover()
            self._download_all(channel_id)
        except Cancelled:
            summary.cancelled = True
            self.ui.log("Arrêté. Relancez avec le même dossier pour reprendre là où vous en étiez.")

        summary.found = len(self.video_ids)
        summary.postponed = self.postponed
        for vid in self.video_ids:
            rec = self.report.get(vid)
            status = rec.statut if rec else ""
            summary.ok += status == OK
            summary.failed += status == FAILED
            summary.other_channel += status == OTHER_CHANNEL
            summary.from_archive_org += status == OK and rec.source == "archive.org"
        minutes = (time.monotonic() - start) / 60
        self.ui.log(f"Durée : {minutes:.1f} min.")
        return summary

    # ------------------------------------------------------------------ exploration

    def _add_videos(self, ids: Iterable[str]) -> list[str]:
        with self._ids_lock:
            known = set(self.video_ids)
            new = [v for v in ids if v not in known]
            self.video_ids.extend(new)
        for vid in new:
            self.ui.video(self.report.get(vid) or VideoRecord(vid, statut=PENDING))
        return new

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
            cid, aliases, title = self.client.resolve_channel(ref)
            state.channel_id = cid or ""
            state.channel_title = title
            state.aliases = sorted({a.path for a in aliases if a.kind != "channel"})
            if not state.channel_id:
                self.ui.log("Identifiant de chaîne introuvable : "
                            "les vidéos d'autres chaînes ne pourront pas être écartées.")
        if state.channel_title:
            self.ui.log(f"Nom de la chaîne : {state.channel_title}")
        if state.aliases:
            self.ui.log("Autres adresses connues : " + ", ".join(state.aliases))
        state.save(out)
        channel_id = state.channel_id or None

        # Les vidéos trouvées lors d'une session précédente s'affichent tout de suite
        self._add_videos(state.video_ids)
        if state.discovery_done and (state.thorough or not self.opts.thorough):
            self.ui.log(f"Exploration déjà faite lors d'une session précédente : {len(state.video_ids)} vidéo(s).")
        else:
            self._explore_wayback(ref, channel_id, state)

        if self.opts.use_archive_org and not state.archive_org_searched and (channel_id or state.channel_title):
            self.ui.stage("Recherche de copies sur archive.org", 0, 0)
            ids = archive_items.search_channel_videos(self.client, channel_id, state.channel_title)
            new = self._add_videos(sorted(ids))
            self.ui.log(f"archive.org : {len(ids)} copie(s) de vidéos de la chaîne, dont {len(new)} nouvelle(s).")
            state.archive_org_searched = True
            state.video_ids = list(self.video_ids)
            state.save(out)
        return channel_id

    def _explore_wayback(self, ref: ChannelRef, channel_id: str | None, state: RecoveryState) -> None:
        out = self.opts.output_dir
        aliases = [parse_channel("https://www.youtube.com/" + a) for a in state.aliases]
        explored: set[str] = set()
        scanned = set(state.snapshots_scanned)
        for round_no in (1, 2):
            refs = [r for r in self.client.channel_bases(ref, channel_id, aliases) if r.path.lower() not in explored]
            if not refs:
                break
            explored.update(r.path.lower() for r in refs)
            self.ui.stage("Recherche des captures", 0, 0)
            snapshots = self.client.find_channel_snapshots(
                refs, channel_id if round_no == 1 else None, thorough=self.opts.thorough, workers=self.workers)
            if not snapshots:
                if round_no == 1:
                    self.ui.log("Aucune capture de cette chaîne sur la Wayback Machine.")
                break
            self.ui.log(f"{len(snapshots)} capture(s) à explorer, du {format_timestamp(snapshots[0].timestamp)}"
                        f" au {format_timestamp(snapshots[-1].timestamp)}.")
            found_aliases = self._scan(snapshots, scanned, channel_id, state)
            new_aliases = [a for a in found_aliases if a.path.lower() not in explored and a.kind != "channel"]
            if not new_aliases:
                break
            self.ui.log("Nouvelles adresses de la chaîne repérées : " + ", ".join(a.path for a in new_aliases))
            aliases = new_aliases
            state.aliases = sorted(set(state.aliases) | {a.path for a in new_aliases})

        state.discovery_done = True
        state.thorough = state.thorough or self.opts.thorough
        state.snapshots_scanned = sorted(scanned)
        state.video_ids = list(self.video_ids)
        state.save(out)
        self.ui.log(f"Exploration terminée : {len(self.video_ids)} vidéo(s) trouvée(s).")

    def _scan(self, snapshots: list[Snapshot], scanned: set[str], channel_id: str | None,
              state: RecoveryState) -> set[ChannelRef]:
        """Lit les captures en parallèle. Renvoie les adresses de la chaîne vues dans ses pages."""
        todo = [s for s in snapshots if s.key not in scanned]
        total, done = len(snapshots), len(snapshots) - len(todo)
        aliases: set[ChannelRef] = set()
        last_save = time.monotonic()

        def read(snap: Snapshot) -> str | None:
            return self.client.fetch(snap)

        self.ui.stage("Exploration des captures", done, total)
        pool = ThreadPoolExecutor(max_workers=self.workers)
        try:
            futures = {pool.submit(read, s): s for s in todo}
            pending = set(futures)
            while pending:
                finished, pending = wait(pending, return_when=FIRST_COMPLETED)
                for fut in finished:
                    snap = futures[fut]
                    html = fut.result()  # propage Cancelled
                    done += 1
                    self.ui.stage("Exploration des captures", done, total)
                    if html is None:
                        continue  # sera retentée à la prochaine reprise
                    if not channel_id or extract_channel_id(html) in (channel_id, None):
                        aliases |= extract_channel_aliases(html)
                    new = self._add_videos(sorted(extract_video_ids(html)))
                    if new:
                        self.ui.log(f"  capture du {format_timestamp(snap.timestamp)} : "
                                    f"+{len(new)} vidéo(s) (total {len(self.video_ids)})")
                    scanned.add(snap.key)
                if time.monotonic() - last_save > 3:
                    state.snapshots_scanned = sorted(scanned)
                    state.video_ids = list(self.video_ids)
                    state.save(self.opts.output_dir)
                    last_save = time.monotonic()
        except BaseException:
            self.cancel.set()
            raise
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
            state.snapshots_scanned = sorted(scanned)
            state.video_ids = list(self.video_ids)
            state.save(self.opts.output_dir)
        return aliases

    # ------------------------------------------------------------------ téléchargements

    def _download_all(self, channel_id: str | None) -> None:
        skip = {OK, OTHER_CHANNEL} if self.opts.retry_failed else {OK, OTHER_CHANNEL, FAILED}
        todo = [v for v in self.video_ids if (r := self.report.get(v)) is None or r.statut not in skip]
        if not todo:
            self.ui.log("Rien de nouveau à télécharger.")
            return
        already = len(self.video_ids) - len(todo)
        if already:
            self.ui.log(f"{already} vidéo(s) déjà traitée(s) lors d'une session précédente.")
        self.ui.log(f"Récupération de {len(todo)} vidéo(s), {self.workers} à la fois…")

        expected = channel_id if self.opts.only_this_channel else None
        done = 0
        lock = threading.Lock()
        self.ui.stage("Récupération des vidéos", 0, len(todo))

        def job(vid: str) -> None:
            nonlocal done
            self._process(vid, expected)
            with lock:
                done += 1
                self.ui.stage("Récupération des vidéos", done, len(todo))

        pool = ThreadPoolExecutor(max_workers=self.workers)
        try:
            futures = [pool.submit(job, vid) for vid in todo]
            for fut in futures:
                fut.result()  # propage Cancelled
        except BaseException:
            self.cancel.set()  # Ctrl+C ou erreur : on arrête aussi les autres threads
            raise
        finally:
            pool.shutdown(wait=True, cancel_futures=True)

    def _process(self, vid: str, expected_channel_id: str | None) -> None:
        self.client.check_cancel()
        previous = self.report.get(vid) or VideoRecord(vid)
        self.ui.video(VideoRecord(vid, statut=RUNNING, titre=previous.titre,
                                  date_publication=previous.date_publication))

        result = DownloadResult(FAILED)
        for attempt, wait_s in enumerate((*BACKOFF_SECONDS, None), 1):
            try:
                result = self._recover(vid, expected_channel_id)
            except Cancelled:
                raise
            except Exception as exc:  # noqa: BLE001 - une vidéo ne doit pas arrêter toute la récupération
                result = DownloadResult(FAILED, detail=f"erreur inattendue : {exc!r}", transient=True)
                wait_s = None
            if not result.transient or wait_s is None:
                break
            self.ui.log(f"    {vid} : Archive.org sature ({result.detail}). Nouvel essai dans {wait_s // 60} min…")
            self.client.limiter.cool_down(wait_s / 2)
            self.client.pause(wait_s)
        self.ui.download_progress(vid, None, "")

        if result.transient:
            # On n'enregistre rien : la vidéo sera retentée à la prochaine reprise
            self.postponed += 1
            self.ui.video(VideoRecord(vid, statut=PENDING, titre=previous.titre, detail="reportée"))
            self.ui.log(f"    {vid} : Archive.org ne répond pas ({result.detail}), reportée à la prochaine reprise.")
            return
        record = VideoRecord(
            video_id=vid, statut=result.status,
            titre=result.title or previous.titre,
            date_publication=result.upload_date or previous.date_publication,
            chaine_id=result.channel_id or previous.chaine_id,
            dossier=result.folder.name if result.folder else "",
            detail=result.detail,
            source=result.source,
        )
        self.report.update(record)
        self.ui.video(record)
        if result.status == OK:
            where = " (copie archive.org)" if result.source == "archive.org" else ""
            self.ui.log(f"✔ {vid} récupérée{where} : {record.titre}")
        elif result.status == OTHER_CHANNEL:
            self.ui.log(f"↷ {vid} écartée ({result.detail})")
        elif result.detail != NOT_ARCHIVED:
            self.ui.log(f"✖ {vid} : {result.detail}")

    def _recover(self, vid: str, expected_channel_id: str | None) -> DownloadResult:
        """Essaie chaque source tour à tour."""
        archived = self.client.video_archived(vid)
        if archived is None:
            return DownloadResult(FAILED, detail="vérification impossible", transient=True)
        result = None
        if archived:
            result = download_video(
                vid, self.opts.output_dir, expected_channel_id=expected_channel_id,
                write_metadata=self.opts.write_metadata, cancel=self.cancel,
                delay=max(0.5, self.opts.delay * self.workers), log=self.ui.log,
                progress=lambda f, t: self.ui.download_progress(vid, f, t),
            )
            if result.status in (OK, OTHER_CHANNEL):
                return result
        if self.opts.use_archive_org:
            try:
                item = archive_items.find_item(self.client, vid)
            except Busy as exc:
                return result if result and result.transient else DownloadResult(
                    FAILED, detail=f"archive.org : {exc}", transient=True)
            if item:
                alt = download_item(
                    self.client, item, vid, self.opts.output_dir, expected_channel_id=expected_channel_id,
                    write_metadata=self.opts.write_metadata, cancel=self.cancel,
                    progress=lambda f, t: self.ui.download_progress(vid, f, t),
                )
                if alt.status in (OK, OTHER_CHANNEL) or alt.transient or result is None:
                    return alt
        return result or DownloadResult(FAILED, detail=NOT_ARCHIVED)
