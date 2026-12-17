"""Copies archive.org (items « youtube-ID »), sans réseau."""

import json
import threading

import yt_archive_recovery.archive_items as ia
from yt_archive_recovery.downloader import download_item
from yt_archive_recovery.report import OK, OTHER_CHANNEL
from yt_archive_recovery.wayback import RateLimiter

CID = "UC" + "a" * 22
VID = "AAAAAAAAAAA"


class FakeResponse:
    def __init__(self, body: bytes, status=200):
        self.body, self.status_code = body, status
        self.ok = status < 400
        self.text = body.decode("utf-8", "replace")
        self.headers = {}

    def json(self):
        return json.loads(self.body)

    def raise_for_status(self):
        if not self.ok:
            raise ia.requests.HTTPError(str(self.status_code))

    def iter_content(self, size):
        yield self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


class FakeClient:
    def __init__(self, files: dict[str, bytes], metadata: dict | None = None):
        self.files, self.metadata = files, metadata
        self.cancel = threading.Event()
        self.limiter = RateLimiter(0, self.cancel)
        self.session = self
        self.log = lambda msg: None

    def get(self, url, **kwargs):
        if url.startswith(ia.METADATA_API):
            return FakeResponse(json.dumps(self.metadata or {}).encode())
        name = url.rsplit("/", 1)[1]
        return FakeResponse(self.files[name]) if name in self.files else FakeResponse(b"", 404)


def make_item(files):
    return ia.ArchiveItem(
        "youtube-" + VID, title="Ma vidéo", date="2012-03-04", creator="Bob",
        files=[{"name": n, "source": "original", "size": str(len(b))} for n, b in files.items()],
    )


def test_download_item_ok(tmp_path):
    files = {
        "Ma_video-AAAAAAAAAAA.mp4": b"video",
        "Ma_video-AAAAAAAAAAA.info.json": json.dumps({"channel_id": CID, "upload_date": "20120304"}).encode(),
        "Ma_video-AAAAAAAAAAA.jpg": b"jpg",
        "Ma_video-AAAAAAAAAAA.description": "desc".encode(),
        "Ma_video-AAAAAAAAAAA.fr.vtt": b"WEBVTT",
    }
    result = download_item(FakeClient(files), make_item(files), VID, tmp_path, expected_channel_id=CID,
                           write_metadata=True, cancel=threading.Event())
    assert result.status == OK and result.source == "archive.org"
    name = "2012-03-04 - Ma vidéo [AAAAAAAAAAA]"
    assert result.folder == tmp_path / name
    produced = sorted(p.name for p in result.folder.iterdir())
    assert produced == sorted(f"{name}{ext}" for ext in (".mp4", ".info.json", ".jpg", ".txt", ".fr.vtt"))


def test_download_item_other_channel(tmp_path):
    files = {"x.mp4": b"video", "x.info.json": json.dumps({"channel_id": "UC" + "b" * 22}).encode()}
    result = download_item(FakeClient(files), make_item(files), VID, tmp_path, expected_channel_id=CID,
                           write_metadata=True, cancel=threading.Event())
    assert result.status == OTHER_CHANNEL
    assert list(tmp_path.iterdir()) == []  # rien de gardé


def test_find_item():
    meta = {"files": [{"name": "a.mp4"}], "metadata": {"title": "T", "date": "2011-01-02T00:00:00",
                                                       "description": f"Uploader: youtube.com/channel/{CID}"}}
    item = ia.find_item(FakeClient({}, meta), VID)
    assert item.title == "T" and item.date == "2011-01-02" and item.channel_ids() == {CID}
    assert ia.find_item(FakeClient({}, {}), VID) is None


def test_video_file_prefers_original_then_size():
    item = ia.ArchiveItem("x", files=[
        {"name": "a.mp4", "source": "derivative", "size": "999"},
        {"name": "b.webm", "source": "original", "size": "10"},
        {"name": "c.mkv", "source": "original", "size": "20"},
    ])
    assert item.video_file()["name"] == "c.mkv"
