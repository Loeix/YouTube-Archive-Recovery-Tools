"""Accès à la Wayback Machine : recherche de captures (API CDX), lecture des
pages archivées et extraction des identifiants de vidéos et de chaîne."""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from typing import Callable, Iterable
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from . import __version__

CDX_API = "https://web.archive.org/cdx/search/cdx"
USER_AGENT = (
    f"Mozilla/5.0 (compatible; YouTubeArchiveRecovery/{__version__}; "
    "+https://github.com/Loeix/YouTube-Archive-Recovery-Tools)"
)

Log = Callable[[str], None]


class Cancelled(Exception):
    """Levée quand l'utilisateur interrompt le traitement."""


# --------------------------------------------------------------------------
# Identification de la chaîne
# --------------------------------------------------------------------------

_CHANNEL_ID_RE = re.compile(r"^UC[A-Za-z0-9_-]{22}$")
_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_RESERVED_PATHS = {"watch", "results", "playlist", "feed", "shorts", "embed", "live", "hashtag"}


@dataclass(frozen=True)
class ChannelRef:
    """Une façon de désigner une chaîne : handle (@nom), ID (UC…),
    ancien nom d'utilisateur (/user/), URL personnalisée (/c/) ou URL courte (youtube.com/nom)."""

    kind: str  # "handle" | "channel" | "user" | "c" | "legacy"
    value: str

    @property
    def path(self) -> str:
        if self.kind == "handle":
            return f"@{self.value}"
        if self.kind == "legacy":
            return self.value
        return f"{self.kind}/{self.value}"

    @property
    def url(self) -> str:
        return f"https://www.youtube.com/{self.path}"

    @property
    def cdx_base(self) -> str:
        return f"www.youtube.com/{self.path}"


def parse_channel(text: str) -> ChannelRef:
    """Interprète ce que l'utilisateur a saisi (URL, @handle, ID de chaîne…)."""
    raw = text.strip()
    if not raw:
        raise ValueError("Aucune chaîne indiquée.")
    if _CHANNEL_ID_RE.match(raw):
        return ChannelRef("channel", raw)
    if raw.startswith("@") and _NAME_RE.match(raw[1:]):
        return ChannelRef("handle", raw[1:])

    candidate = raw if "://" in raw else "https://" + raw
    parsed = urlparse(candidate)
    host = (parsed.hostname or "").lower()
    if host.endswith("youtube.com"):
        parts = [p for p in parsed.path.split("/") if p]
        if parts:
            head = parts[0]
            if head.startswith("@") and len(head) > 1:
                return ChannelRef("handle", head[1:])
            if head in ("channel", "user", "c") and len(parts) > 1:
                return ChannelRef(head, parts[1])
            if head not in _RESERVED_PATHS and _NAME_RE.match(head):
                return ChannelRef("legacy", head)
        raise ValueError(f"Cette URL ne désigne pas une chaîne YouTube : {raw}")

    if "/" not in raw and _NAME_RE.match(raw):
        return ChannelRef("handle", raw)
    raise ValueError(f"Chaîne non reconnue : {raw}")


_PAGE_CHANNEL_ID_RES = [
    re.compile(r'<meta itemprop="(?:channelId|identifier)" content="(UC[A-Za-z0-9_-]{22})"'),
    re.compile(r'"externalId"\s*:\s*"(UC[A-Za-z0-9_-]{22})"'),
    re.compile(r'<link rel="canonical" href="https?://(?:www\.)?youtube\.com/channel/(UC[A-Za-z0-9_-]{22})'),
    re.compile(r'data-channel-external-id="(UC[A-Za-z0-9_-]{22})"'),
    re.compile(r'"channelId"\s*:\s*"(UC[A-Za-z0-9_-]{22})"'),
]


def extract_channel_id(html: str) -> str | None:
    """Trouve l'ID (UC…) de la chaîne dont c'est la page."""
    for regex in _PAGE_CHANNEL_ID_RES:
        match = regex.search(html)
        if match:
            return match.group(1)
    return None


# --------------------------------------------------------------------------
# Extraction des vidéos
# --------------------------------------------------------------------------

_ID = r"([A-Za-z0-9_-]{11})(?![A-Za-z0-9_-])"
_VIDEO_ID_RES = [
    re.compile(r'"videoId"\s*:\s*"' + _ID),
    re.compile(r"watch\?(?:[^\"'\s<>]*?&(?:amp;)?)?v=" + _ID),
    re.compile(r'data-(?:context-item-id|video-id)="' + _ID),
    re.compile(r"/vi(?:_webp)?/" + _ID),
    re.compile(r"<yt:videoId>" + _ID),
]


def extract_video_ids(html: str) -> set[str]:
    ids: set[str] = set()
    for regex in _VIDEO_ID_RES:
        ids.update(regex.findall(html))
    return ids


# --------------------------------------------------------------------------
# Client Wayback Machine
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Snapshot:
    timestamp: str
    original: str

    @property
    def raw_url(self) -> str:
        # « id_ » renvoie la page telle qu'elle a été capturée, sans la réécriture de la Wayback Machine
        return f"https://web.archive.org/web/{self.timestamp}id_/{self.original}"

    @property
    def key(self) -> str:
        return f"{self.timestamp} {self.original}"


# Pages de chaîne qui ne listent jamais de vidéos
_USELESS_SUBPAGES = ("/about", "/channels", "/community", "/discussion", "/store", "/membership", "/posts")


def make_session() -> requests.Session:
    session = requests.Session()
    retry = Retry(total=6, connect=6, read=6, backoff_factor=2,
                  status_forcelist=[429, 500, 502, 503, 504], respect_retry_after_header=True)
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "fr,en;q=0.8"})
    # Évite la page de consentement aux cookies de YouTube
    session.cookies.set("CONSENT", "YES+1", domain=".youtube.com")
    session.cookies.set("SOCS", "CAI", domain=".youtube.com")
    return session


class WaybackClient:
    def __init__(self, delay: float = 1.5, cancel: threading.Event | None = None,
                 log: Log | None = None, session: requests.Session | None = None):
        self.delay = delay
        self.cancel = cancel or threading.Event()
        self.log = log or (lambda msg: None)
        self.session = session or make_session()

    def pause(self, seconds: float | None = None) -> None:
        """Attend (pour ménager les serveurs d'Archive.org) tout en restant interruptible."""
        if self.cancel.wait(self.delay if seconds is None else seconds):
            raise Cancelled()

    def check_cancel(self) -> None:
        if self.cancel.is_set():
            raise Cancelled()

    def cdx(self, url: str, match_type: str = "exact", html_only: bool = True,
            limit: int | None = None) -> list[Snapshot]:
        params: list[tuple[str, str]] = [
            ("url", url), ("output", "json"), ("matchType", match_type),
            ("fl", "timestamp,original"), ("filter", "statuscode:200"),
            ("collapse", "timestamp:8"),
        ]
        if html_only:
            params.append(("filter", "mimetype:text/html"))
        if limit is not None:
            params.append(("limit", str(limit)))
        self.pause()
        try:
            resp = self.session.get(CDX_API, params=params, timeout=60)
            resp.raise_for_status()
            rows = resp.json() if resp.text.strip() else []
        except (requests.RequestException, ValueError) as exc:
            self.log(f"Erreur de l'API Archive.org pour {url} : {exc}")
            return []
        return [Snapshot(row[0], row[1]) for row in rows[1:]]

    def fetch(self, snapshot: Snapshot) -> str | None:
        self.pause()
        try:
            resp = self.session.get(snapshot.raw_url, timeout=60)
            resp.raise_for_status()
        except requests.RequestException as exc:
            self.log(f"Capture illisible ({snapshot.timestamp}) : {exc}")
            return None
        resp.encoding = resp.encoding or "utf-8"
        return resp.text

    # ----------------------------------------------------------------------

    def resolve_channel_id(self, ref: ChannelRef) -> str | None:
        """Trouve l'ID UC… de la chaîne, sur YouTube si elle existe encore,
        sinon dans ses pages archivées."""
        if ref.kind == "channel":
            return ref.value
        self.check_cancel()
        try:
            resp = self.session.get(ref.url, timeout=20)
            if resp.ok:
                cid = extract_channel_id(resp.text)
                if cid:
                    self.log(f"Chaîne identifiée sur YouTube : {cid}")
                    return cid
        except requests.RequestException:
            pass
        self.log("Chaîne introuvable sur YouTube, recherche de son identifiant dans les archives…")
        snaps = self.cdx(ref.cdx_base, limit=-5)
        for snap in reversed(snaps):
            html = self.fetch(snap)
            cid = extract_channel_id(html) if html else None
            if cid:
                self.log(f"Chaîne identifiée grâce à la capture du {format_timestamp(snap.timestamp)} : {cid}")
                return cid
        return None

    def channel_bases(self, ref: ChannelRef, channel_id: str | None) -> list[ChannelRef]:
        refs = [ref]
        if channel_id and ref.kind != "channel":
            refs.append(ChannelRef("channel", channel_id))
        if ref.kind in ("handle", "legacy", "c"):
            # Les anciennes chaînes avaient souvent un /user/ du même nom
            refs.append(ChannelRef("user", ref.value))
        return refs

    def find_channel_snapshots(self, refs: Iterable[ChannelRef], channel_id: str | None,
                               thorough: bool = False) -> list[Snapshot]:
        """Liste les captures à explorer.

        Par défaut, une seule capture par page et par mois (toutes adresses de la
        chaîne confondues) : une chaîne populaire peut avoir des milliers de
        captures quasi identiques. `thorough` garde une capture par jour."""
        found: dict[object, Snapshot] = {}

        def add(label: str, snaps: list[Snapshot], page_of) -> None:
            kept = [s for s in snaps if not any(p in s.original for p in _USELESS_SUBPAGES)]
            before = len(found)
            for snap in kept:
                key = snap.key if thorough else (page_of(snap), snap.timestamp[:6])
                found.setdefault(key, snap)
            self.log(f"  {label} : {len(kept)} capture(s), {len(found) - before} à explorer")

        for ref in refs:
            self.log(f"Recherche des captures de youtube.com/{ref.path}")
            add("page d'accueil", self.cdx(ref.cdx_base), lambda s: "")
            add("sous-pages", self.cdx(ref.cdx_base + "/", match_type="prefix"),
                lambda s, ref=ref: subpage_of(s.original, ref))
            if ref.kind == "user":
                add("flux RSS", self.cdx(f"www.youtube.com/feeds/videos.xml?user={ref.value}", html_only=False),
                    lambda s: "rss")
        if channel_id:
            add("flux RSS de la chaîne",
                self.cdx(f"www.youtube.com/feeds/videos.xml?channel_id={channel_id}", html_only=False),
                lambda s: "rss")
        return sorted(found.values(), key=lambda s: s.timestamp)


def subpage_of(url: str, ref: ChannelRef) -> str:
    """« https://www.youtube.com/user/nom/videos?view=0 » → « videos »."""
    path = urlparse(url if "://" in url else "https://" + url).path.lower()
    prefix = "/" + ref.path.lower()
    if path.startswith(prefix):
        path = path[len(prefix):]
    return path.strip("/")


def format_timestamp(ts: str) -> str:
    if len(ts) >= 8:
        return f"{ts[6:8]}/{ts[4:6]}/{ts[0:4]}"
    return ts
