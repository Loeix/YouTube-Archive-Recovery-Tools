import pytest

import threading
import time

from yt_archive_recovery.wayback import (
    ChannelRef, RateLimiter, Snapshot, WaybackClient, extract_channel_aliases, extract_channel_id,
    extract_channel_title, extract_video_ids, page_key, parse_channel, subpage_of,
)

CID = "UC" + "a" * 22


@pytest.mark.parametrize("text, kind, value", [
    ("https://www.youtube.com/@MaChaine", "handle", "MaChaine"),
    ("https://www.youtube.com/@MaChaine/videos", "handle", "MaChaine"),
    ("@MaChaine", "handle", "MaChaine"),
    ("youtube.com/@ma.chaine", "handle", "ma.chaine"),
    ("MaChaine", "handle", "MaChaine"),
    (f"https://youtube.com/channel/{CID}", "channel", CID),
    (CID, "channel", CID),
    ("http://www.youtube.com/user/vieuxnom?feature=watch", "user", "vieuxnom"),
    ("https://m.youtube.com/c/Perso", "c", "Perso"),
    ("https://www.youtube.com/Perso", "legacy", "Perso"),
    ("  https://www.youtube.com/@MaChaine  ", "handle", "MaChaine"),
])
def test_parse_channel(text, kind, value):
    assert parse_channel(text) == ChannelRef(kind, value)


@pytest.mark.parametrize("text", ["", "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                                  "https://example.com/@x", "https://www.youtube.com/"])
def test_parse_channel_rejects(text):
    with pytest.raises(ValueError):
        parse_channel(text)


def test_channel_ref_urls():
    ref = ChannelRef("user", "nom")
    assert ref.url == "https://www.youtube.com/user/nom"
    assert ref.cdx_base == "www.youtube.com/user/nom"
    assert ChannelRef("handle", "x").path == "@x"


def test_extract_video_ids_all_formats():
    html = """
    {"videoId":"AAAAAAAAAAA","title":"x"}
    <a href="/watch?v=BBBBBBBBBBB">lien</a>
    <a href="/watch?feature=x&amp;v=CCCCCCCCCCC">lien</a>
    <li data-context-item-id="DDDDDDDDDDD">
    <img src="https://i.ytimg.com/vi/EEEEEEEEEEE/hqdefault.jpg">
    <img src="https://i.ytimg.com/vi_webp/FFFFFFFFFFF/mqdefault.webp">
    <yt:videoId>GGGGGGGGGGG</yt:videoId>
    <a href="/watch?v=HHHHHHHHHHHHHH">trop long, ignoré</a>
    <id>http://gdata.youtube.com/feeds/api/videos/IIIIIIIIIII</id>
    <yt:videoid>JJJJJJJJJJJ</yt:videoid>
    <embed src="http://www.youtube.com/v/KKKKKKKKKKK&hl=fr">
    <a href="https://youtu.be/LLLLLLLLLLL">
    """
    assert extract_video_ids(html) == {c * 11 for c in "ABCDEFGIJKL"}


def test_subpage_of():
    ref = ChannelRef("user", "Nom")
    assert subpage_of("http://www.youtube.com/user/nom/videos?view=0", ref) == "videos"
    assert subpage_of("https://www.youtube.com/user/Nom/", ref) == ""


def test_snapshot_sampling_one_per_page_per_month():
    class FakeClient(WaybackClient):
        def cdx(self, url, match_type="exact", html_only=True, limit=None):
            if url == "www.youtube.com/user/nom/":
                return [Snapshot("20100105000000", "http://www.youtube.com/user/nom/videos"),
                        Snapshot("20100120000000", "http://www.youtube.com/user/nom/videos?flow=grid"),
                        Snapshot("20100220000000", "http://www.youtube.com/user/nom/videos"),
                        Snapshot("20100221000000", "http://www.youtube.com/user/nom/about")]
            if url == f"www.youtube.com/channel/{CID}/":
                return [Snapshot("20100110000000", f"http://www.youtube.com/channel/{CID}/videos")]
            return []

    refs = [ChannelRef("user", "nom"), ChannelRef("channel", CID)]
    quick = FakeClient(delay=0).find_channel_snapshots(refs, None)
    assert [s.timestamp for s in quick] == ["20100105000000", "20100220000000"]
    full = FakeClient(delay=0).find_channel_snapshots(refs, None, thorough=True)
    assert len(full) == 4  # « about » est toujours écartée


def test_sampling_keeps_pagination_and_drops_duplicates():
    class FakeClient(WaybackClient):
        def cdx(self, url, match_type="exact", html_only=True, limit=None):
            if url == "www.youtube.com/user/nom/":
                return [Snapshot("20100105000000", "http://www.youtube.com/user/nom/videos", "d1"),
                        Snapshot("20100106000000", "http://www.youtube.com/user/nom/videos?page=2", "d2"),
                        Snapshot("20100301000000", "http://www.youtube.com/user/nom/videos", "d1")]  # identique
            return []

    snaps = FakeClient(delay=0).find_channel_snapshots([ChannelRef("user", "nom")], None)
    assert [s.digest for s in snaps] == ["d1", "d2"]


def test_extra_sources_are_queried():
    asked = []

    class FakeClient(WaybackClient):
        def cdx(self, url, match_type="exact", html_only=True, limit=None):
            asked.append(url)
            return []

    FakeClient(delay=0).find_channel_snapshots([ChannelRef("user", "nom")], CID)
    assert f"www.youtube.com/playlist?list=UU{CID[2:]}" in asked
    assert "gdata.youtube.com/feeds/api/users/nom/uploads" in asked
    assert "m.youtube.com/user/nom/" in asked


def test_channel_bases_add_aliases_and_legacy():
    client = WaybackClient(delay=0)
    paths = [r.path for r in client.channel_bases(ChannelRef("handle", "nom"), CID, [ChannelRef("user", "Ancien")])]
    assert paths == ["@nom", f"channel/{CID}", "user/Ancien", "user/nom", "nom"]


def test_page_key():
    ref = ChannelRef("user", "Nom")
    assert page_key("http://www.youtube.com/user/nom/videos?flow=grid&view=0&page=2", ref) == "videos?page=2&view=0"


def test_extract_aliases_and_title():
    html = ('<link rel="canonical" href="http://www.youtube.com/user/AncienNom">'
            '"vanityChannelUrl":"http://www.youtube.com/@nouveau"'
            '<meta property="og:title" content="Ma Chaîne">')
    assert extract_channel_aliases(html) == {ChannelRef("user", "AncienNom"), ChannelRef("handle", "nouveau")}
    assert extract_channel_title(html) == "Ma Chaîne"
    assert extract_channel_title("<title>YouTube - Chaîne de Bob </title>") == "Bob"


def test_rate_limiter_spaces_requests_across_threads():
    limiter = RateLimiter(0.05, threading.Event())
    start = time.monotonic()
    threads = [threading.Thread(target=limiter.wait) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert time.monotonic() - start >= 0.19
    limiter.slow_down()
    assert limiter.interval > 0.05


def test_extract_channel_id_prefers_page_owner():
    html = ('{"channelId":"UCbbbbbbbbbbbbbbbbbbbbbb"} '
            f'<meta itemprop="identifier" content="{CID}">')
    assert extract_channel_id(html) == CID
    assert extract_channel_id('{"externalId":"' + CID + '"}') == CID
    assert extract_channel_id("rien") is None
