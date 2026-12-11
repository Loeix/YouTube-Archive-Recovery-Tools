from yt_archive_recovery.organizer import find_legacy_videos
from yt_archive_recovery.report import FAILED, OK, RecoveryState, Report, VideoRecord


def test_report_roundtrip(tmp_path):
    report = Report(tmp_path)
    report.update(VideoRecord("AAAAAAAAAAA", statut=OK, titre="Titre, avec virgule", dossier="d"))
    report.update(VideoRecord("BBBBBBBBBBB", statut=FAILED, detail="non archivée"))

    again = Report(tmp_path)
    assert again.get("AAAAAAAAAAA").titre == "Titre, avec virgule"
    assert again.get("BBBBBBBBBBB").statut == FAILED
    assert again.get("CCCCCCCCCCC") is None


def test_reads_version_1_report(tmp_path):
    (tmp_path / "rapport.csv").write_text(
        "video_id,status,capture_utilisee,nb_captures\n"
        "AAAAAAAAAAA,OK,20150101000000,3\n"
        "BBBBBBBBBBB,ECHEC,,0\n",
        encoding="utf-8",
    )
    report = Report(tmp_path)
    assert report.get("AAAAAAAAAAA").statut == OK
    assert report.get("AAAAAAAAAAA").detail == "capture 20150101000000"
    assert report.get("BBBBBBBBBBB").statut == FAILED


def test_state_roundtrip(tmp_path):
    state = RecoveryState(channel="@x", channel_id="UC" + "a" * 22, video_ids=["AAAAAAAAAAA"])
    state.save(tmp_path)
    loaded = RecoveryState.load(tmp_path)
    assert loaded == state
    (tmp_path / "etat_recuperation.json").write_text("pas du json", encoding="utf-8")
    assert RecoveryState.load(tmp_path) == RecoveryState()


def test_find_legacy_videos(tmp_path):
    (tmp_path / "AAAAAAAAAAA - Ma vidéo.mp4").write_bytes(b"")
    (tmp_path / "BBBBBBBBBBB - Autre.WEBM").write_bytes(b"")
    (tmp_path / "rapport.csv").write_text("", encoding="utf-8")
    (tmp_path / "CCCCCCCCCCC - Dossier.mp4").mkdir()
    found = find_legacy_videos(tmp_path)
    assert [vid for vid, _ in found] == ["AAAAAAAAAAA", "BBBBBBBBBBB"]
