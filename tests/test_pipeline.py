"""Déroulé complet sans réseau : Archive.org et yt-dlp sont simulés."""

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


def setup(monkeypatch, outcomes):
    calls = []

    def fake_cdx(self, url, match_type="exact", html_only=True, limit=None):
        if url == "www.youtube.com/@test":
            return [Snapshot(ts, "https://www.youtube.com/@test") for ts in PAGES]
        return []

    monkeypatch.setattr(WaybackClient, "cdx", fake_cdx)
    monkeypatch.setattr(WaybackClient, "fetch", lambda self, snap: PAGES[snap.timestamp])
    monkeypatch.setattr(WaybackClient, "resolve_channel_id", lambda self, ref: CID)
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
    opts = Options("@test", tmp_path, delay=0)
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
    Recovery(Options("@test", tmp_path, delay=0, retry_failed=True), Listener()).run()
    assert calls == ["CCCCCCCCCCC"]


def test_transient_errors_are_retried_then_postponed(tmp_path, monkeypatch):
    busy = DownloadResult(FAILED, detail="HTTP Error 429: Too Many Requests", transient=True)
    calls = setup(monkeypatch, {
        "AAAAAAAAAAA": [busy, DownloadResult(OK, title="A")],  # réussit après une pause
        "BBBBBBBBBBB": [busy, busy],                            # toujours saturé : reportée
        "CCCCCCCCCCC": DownloadResult(OK, title="C"),
    })
    Recovery(Options("@test", tmp_path, delay=0), Listener()).run()

    report = Report(tmp_path)
    assert report.get("AAAAAAAAAAA").statut == OK
    assert report.get("BBBBBBBBBBB") is None  # pas marquée « introuvable »
    assert calls.count("AAAAAAAAAAA") == 2


def test_is_transient():
    assert is_transient("HTTP Error 429: Too Many Requests")
    assert is_transient("Read timed out. (read timeout=30.0)")
    assert not is_transient("Video is not available in the archive")
