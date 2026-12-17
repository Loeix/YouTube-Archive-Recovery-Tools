import hashlib

import pytest

from yt_archive_recovery import updater
from yt_archive_recovery.updater import UpdateInfo, install_update, is_newer, parse_version


def test_versions():
    assert parse_version("v2.10.1") == (2, 10, 1)
    assert is_newer("v2.0.1", "2.0.0")
    assert is_newer("v2.10.0", "2.9.9")
    assert not is_newer("v2.0.0", "2.0.0")
    assert not is_newer("v1.9.0", "2.0.0")
    assert is_newer("v2.1.0-beta.12", "2.1.0-beta.5")
    assert is_newer("v2.1.0", "2.1.0-beta.12")
    assert not is_newer("v2.1.0-beta.3", "2.1.0")
    assert is_newer("v2.1.1-beta.1", "2.1.0")


class FakeResponse:
    def __init__(self, payload=None, content=b""):
        self.payload, self.content = payload, content
        self.headers = {"Content-Length": str(len(content))}

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload

    def iter_content(self, chunk_size):
        yield self.content

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


def release(tag, digest="sha256:abc", prerelease=False):
    return {"tag_name": tag, "draft": False, "prerelease": prerelease, "body": "Nouveautés",
            "html_url": "https://github.com/x/releases/tag/" + tag,
            "assets": [{"name": "YouTubeArchiveRecovery.exe", "size": 3, "digest": digest,
                        "browser_download_url": "https://example.invalid/app.exe"}]}


def test_check_for_update(monkeypatch):
    monkeypatch.setattr(updater.requests, "get", lambda *a, **k: FakeResponse(release("v99.0.0")))
    info = updater.check_for_update()
    assert info.version == "99.0.0" and info.sha256 == "abc"

    monkeypatch.setattr(updater.requests, "get", lambda *a, **k: FakeResponse(release("v" + updater.__version__)))
    assert updater.check_for_update() is None


def test_beta_channel(monkeypatch):
    releases = [release("v2.1.0-beta.7", prerelease=True), release("v2.1.0-beta.9", prerelease=True),
                release("v2.0.0")]
    monkeypatch.setattr(updater.requests, "get", lambda *a, **k: FakeResponse(releases))
    assert updater.check_for_update(current="2.1.0-beta.7").version == "2.1.0-beta.9"
    assert updater.check_for_update(current="2.1.0-beta.9") is None
    releases.append(release("v2.1.0"))  # la stable sort : les bêta-testeurs y passent
    assert updater.check_for_update(current="2.1.0-beta.9").version == "2.1.0"


def test_download_checks_sha256(tmp_path, monkeypatch):
    data = b"exe"
    monkeypatch.setattr(updater.requests, "get", lambda *a, **k: FakeResponse(content=data))
    good = UpdateInfo("2.1.0", "u", 3, hashlib.sha256(data).hexdigest(), "", "")
    assert updater.download_update(good, tmp_path).read_bytes() == data

    bad = UpdateInfo("2.1.0", "u", 3, "0" * 64, "", "")
    with pytest.raises(OSError):
        updater.download_update(bad, tmp_path)
    assert not list(tmp_path.glob("*.download"))


def test_install_update_swaps_files(tmp_path):
    exe = tmp_path / "app.exe"
    exe.write_bytes(b"old")
    new = tmp_path / "app.exe.download"
    new.write_bytes(b"new")
    install_update(new, exe)
    assert exe.read_bytes() == b"new"
    assert (tmp_path / "app.exe.old").read_bytes() == b"old"
    assert not new.exists()
