"""Déroulé complet sans réseau : Archive.org et yt-dlp sont simulés."""

import yt_archive_recovery.archive_items as archive_items
import yt_archive_recovery.pipeline as pipeline
from yt_archive_recovery.downloader import DownloadResult, is_transient
from yt_archive_recovery.pipeline import Options, Recovery
from yt_archive_recovery.report import FAILED, OK, OTHER_CHANNEL, RecoveryState, Report
from yt_archive_recovery.wayback import Snapshot, WaybackClient

CID = "UC" + "a" * 22
PAGES = {
    "20100101000000": '{"videoId":"AAAAAAAAAAA"} {"videoId":"BBBBBBBBBBB"}',
    "20110101000000": '<a href="/watch?v=CCCCCCCCCCC">',
}


class Listener:
    def __init__(self):
        self.logs = []

    def log(self, message):
        self.logs.append(message)

    def stage(self, *a):
        pass

    def video(self, record):
        pass

    def download_progress(self, *a):
        pass


def setup(monkeypatch, outcomes, archived=None, items=None, ia_search=()):
    calls = []

    def fake_cdx(self, url, match_type="exact", html_only=True, limit=None):
        if url == "www.youtube.com/@test":
            return [Snapshot(ts, "https://www.youtube.com/@test", digest=ts) for ts in PAGES]
        return []

    monkeypatch.setattr(WaybackClient, "cdx", fake_cdx)
    monkeypatch.setattr(WaybackClient, "fetch", lambda self, snap: PAGES[snap.timestamp])
    monkeypatch.setattr(WaybackClient, "resolve_channel", lambda self, ref: (CID, set(), "Test"))
    monkeypatch.setattr(WaybackClient, "video_archived",
                        lambda self, vid: True if archived is None else archived.get(vid, False))
    monkeypatch.setattr(archive_items, "find_item", lambda client, vid: (items or {}).get(vid))
    monkeypatch.setattr(archive_items, "search_channel_videos", lambda client, cid, title: set(ia_search))
    monkeypatch.setattr(pipeline, "BACKOFF_SECONDS", (0,))

    def fake_download(vid, out, **kwargs):
        calls.append(vid)
        result = outcomes[vid]
        return result.pop(0) if isinstance(result, list) else result

    monkeypatch.setattr(pipeline, "download_video", fake_download)
    return calls


def test_full_run_and_resume(tmp_path, monkeypatch):
    calls = setup(monkeypatch, {
        "AAAAAAAAAAA": DownloadResult(OK, title="Vidéo A"),
        "BBBBBBBBBBB": DownloadResult(OTHER_CHANNEL, detail="autre"),
        "CCCCCCCCCCC": DownloadResult(FAILED, detail="non archivée"),
    })
    opts = Options("@test", tmp_path, delay=0, use_archive_org=False)
    summary = Recovery(opts, Listener()).run()

    assert (summary.found, summary.ok, summary.other_channel, summary.failed) == (3, 1, 1, 1)
    assert Report(tmp_path).get("AAAAAAAAAAA").titre == "Vidéo A"
    state = RecoveryState.load(tmp_path)
    assert state.discovery_done and state.channel_id == CID

    # Reprise : rien à refaire…
    calls.clear()
    Recovery(opts, Listener()).run()
    assert calls == []
    # …sauf les échecs si on le demande
    Recovery(Options("@test", tmp_path, delay=0, retry_failed=True, use_archive_org=False), Listener()).run()
    assert calls == ["CCCCCCCCCCC"]


def test_transient_errors_are_retried_then_postponed(tmp_path, monkeypatch):
    busy = DownloadResult(FAILED, detail="HTTP Error 429: Too Many Requests", transient=True)
    calls = setup(monkeypatch, {
        "AAAAAAAAAAA": [busy, DownloadResult(OK, title="A")],  # réussit après une pause
        "BBBBBBBBBBB": [busy, busy],                            # toujours saturé : reportée
        "CCCCCCCCCCC": DownloadResult(OK, title="C"),
    })
    Recovery(Options("@test", tmp_path, delay=0, workers=1, use_archive_org=False), Listener()).run()

    report = Report(tmp_path)
    assert report.get("AAAAAAAAAAA").statut == OK
    assert report.get("BBBBBBBBBBB") is None  # pas marquée « introuvable »
    assert calls.count("AAAAAAAAAAA") == 2


def test_is_transient():
    assert is_transient("HTTP Error 429: Too Many Requests")
    assert is_transient("Read timed out. (read timeout=30.0)")
    assert not is_transient("Video is not available in the archive")


def test_not_archived_videos_skip_ytdlp(tmp_path, monkeypatch):
    calls = setup(monkeypatch, {"AAAAAAAAAAA": DownloadResult(OK, title="A")},
                  archived={"AAAAAAAAAAA": True})
    summary = Recovery(Options("@test", tmp_path, delay=0, use_archive_org=False), Listener()).run()
    assert calls == ["AAAAAAAAAAA"]  # yt-dlp n'est lancé que pour la vidéo archivée
    assert (summary.ok, summary.failed) == (1, 2)
    assert Report(tmp_path).get("BBBBBBBBBBB").detail == pipeline.NOT_ARCHIVED


def test_archive_org_fallback_and_search(tmp_path, monkeypatch):
    item = archive_items.ArchiveItem("youtube-CCCCCCCCCCC", title="C")
    calls = setup(monkeypatch, {}, archived={}, items={"CCCCCCCCCCC": item, "ZZZZZZZZZZZ": item},
                  ia_search={"ZZZZZZZZZZZ"})
    got = []

    def fake_item_dl(client, item, vid, out, **kwargs):
        got.append(vid)
        return DownloadResult(OK, title=item.title, source="archive.org")

    monkeypatch.setattr(pipeline, "download_item", fake_item_dl)
    summary = Recovery(Options("@test", tmp_path, delay=0), Listener()).run()
    assert calls == []
    assert sorted(got) == ["CCCCCCCCCCC", "ZZZZZZZZZZZ"]  # ZZZ… n'a été trouvée que sur archive.org
    assert (summary.found, summary.ok, summary.from_archive_org) == (4, 2, 2)
    assert RecoveryState.load(tmp_path).archive_org_searched
