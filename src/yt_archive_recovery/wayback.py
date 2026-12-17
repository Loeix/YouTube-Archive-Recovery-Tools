"""Accès à la Wayback Machine : recherche de captures (API CDX), lecture des
pages archivées et extraction des identifiants de vidéos et de chaîne.

Toutes les requêtes vers Archive.org passent par un même `RateLimiter`, partagé
entre les threads : on peut paralléliser sans dépasser le débit toléré, et
quand Archive.org sature (erreur 429), tout le monde se met en pause."""

from __future__ import annotations

import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable, Iterable
from urllib.parse import parse_qsl, urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from . import __version__

CDX_API = "https://web.archive.org/cdx/search/cdx"
VIDEOINFO_API = "https://web.archive.org/__wb/videoinfo"
USER_AGENT = (
    f"Mozilla/5.0 (compatible; YouTubeArchiveRecovery/{__version__}; "
    "+https://github.com/Loeix/YouTube-Archive-Recovery-Tools)"
)

Log = Callable[[str], None]


class Cancelled(Exception):
    """Levée quand l'utilisateur interrompt le traitement."""


class RateLimiter:
    """Espace les requêtes (tous threads confondus) d'au moins `interval`
    secondes, et permet de tout suspendre quand Archive.org sature."""

    MAX_INTERVAL = 6.0

    def __init__(self, interval: float, cancel: threading.Event):
        self.base = self.interval = max(0.0, interval)
        self.cancel = cancel
        self._lock = threading.Lock()
        self._next = 0.0
        self._ok_streak = 0

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            slot = max(now, self._next)
            self._next = slot + self.interval
        if slot > now and self.cancel.wait(slot - now):
            raise Cancelled()
        if self.cancel.is_set():
            raise Cancelled()

    def cool_down(self, seconds: float) -> None:
        """Repousse toutes les prochaines requêtes d'au moins `seconds`."""
        with self._lock:
            self._next = max(self._next, time.monotonic() + seconds)

    def slow_down(self) -> None:
        """Archive.org a dit « trop de requêtes » : on ralentit durablement."""
        with self._lock:
            self.interval = min(self.MAX_INTERVAL, max(self.interval * 1.6, self.base + 0.5))
            self._ok_streak = 0

    def success(self) -> None:
        """Après une série de réponses normales, on réaccélère doucement."""
        with self._lock:
            self._ok_streak += 1
            if self._ok_streak >= 40 and self.interval > self.base:
                self.interval = max(self.base, self.interval * 0.85)
                self._ok_streak = 0


# --------------------------------------------------------------------------
# Identification de la chaîne
# --------------------------------------------------------------------------

_CHANNEL_ID_RE = re.compile(r"^UC[A-Za-z0-9_-]{22}$")
_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_RESERVED_PATHS = {"watch", "results", "playlist", "feed", "feeds", "shorts", "embed", "live", "hashtag",
                   "channel", "user", "c", "t", "redirect", "account", "premium", "music", "gaming", "kids",
                   "signin", "logout", "upload", "about", "index", "v", "attribution_link", "subscription_center"}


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
    re.compile(r"<yt:channelId>(UC[A-Za-z0-9_-]{22})</yt:channelId>"),
    re.compile(r'"channelId"\s*:\s*"(UC[A-Za-z0-9_-]{22})"'),
]


def extract_channel_id(html: str) -> str | None:
    """Trouve l'ID (UC…) de la chaîne dont c'est la page."""
    for regex in _PAGE_CHANNEL_ID_RES:
        match = regex.search(html)
        if match:
            return match.group(1)
    return None


# Adresses de la chaîne elle-même (et pas des chaînes recommandées sur sa page)
_OWN_URL_RES = [
    re.compile(r'"vanityChannelUrl"\s*:\s*"https?://(?:www\.)?youtube\.com/([^"?#]+)"'),
    re.compile(r'<link rel="canonical" href="https?://(?:www\.|m\.)?youtube\.com/([^"?#]+)"'),
    re.compile(r'<meta property="og:url" content="https?://(?:www\.|m\.)?youtube\.com/([^"?#]+)"'),
    re.compile(r'<link rel="alternate"[^>]*href="https?://(?:www\.)?youtube\.com/feeds/videos\.xml\?user=([^"&]+)"'),
]
_TITLE_RES = [
    re.compile(r'<meta property="og:title" content="([^"]+)"'),
    re.compile(r'<meta name="title" content="([^"]+)"'),
    re.compile(r"<title>\s*([^<]+?)\s*(?:-\s*YouTube)?\s*</title>", re.IGNORECASE),
]


def extract_channel_aliases(html: str) -> set[ChannelRef]:
    """Autres adresses de la chaîne (/user/…, /c/…, @…) citées par sa propre page."""
    refs: set[ChannelRef] = set()
    for regex in _OWN_URL_RES:
        for path in regex.findall(html):
            if regex is _OWN_URL_RES[-1]:
                path = f"user/{path}"
            try:
                ref = parse_channel("https://www.youtube.com/" + path.strip("/"))
            except ValueError:
                continue
            refs.add(ref)
    return refs


def extract_channel_title(html: str) -> str:
    for regex in _TITLE_RES:
        match = regex.search(html)
        if match:
            title = re.sub(r"\s+", " ", match.group(1)).strip()
            title = re.sub(r"(?i)^(?:youtube\s*-\s*)?(?:cha[iî]ne de\s*)?", "", title)
            title = re.sub(r"(?i)['’]s channel$", "", title).strip()
            if title and title.lower() != "youtube":
                return title
    return ""


# --------------------------------------------------------------------------
# Extraction des vidéos
# --------------------------------------------------------------------------

_ID = r"([A-Za-z0-9_-]{11})(?![A-Za-z0-9_-])"
_VIDEO_ID_RES = [
    re.compile(r'"videoId"\s*:\s*"' + _ID),
    re.compile(r"watch(?:\.php)?\?(?:[^\"'\s<>]*?&(?:amp;)?)?v=" + _ID),
    re.compile(r'data-(?:context-item-id|video-id|video-ids)="' + _ID),
    re.compile(r"/vi(?:_webp)?/" + _ID),
    re.compile(r"<yt:videoId>" + _ID, re.IGNORECASE),
    re.compile(r"gdata\.youtube\.com/feeds/(?:api|base)/videos/" + _ID),
    re.compile(r"youtu\.be/" + _ID),
    re.compile(r"youtube(?:-nocookie)?\.com/(?:embed|v)/" + _ID),
    re.compile(r"video_id=" + _ID),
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
    digest: str = ""

    @property
    def raw_url(self) -> str:
        # « id_ » renvoie la page telle qu'elle a été capturée, sans la réécriture de la Wayback Machine
        return f"https://web.archive.org/web/{self.timestamp}id_/{self.original}"

    @property
    def key(self) -> str:
        return f"{self.timestamp} {self.original}"


# Pages de chaîne qui ne listent jamais de vidéos
_USELESS_SUBPAGES = ("/about", "/channels", "/community", "/discussion", "/store", "/membership", "/posts",
                     "/feed", "/search", "/featured_channels", "/subscribers", "/podcasts", "/releases")
# Paramètres d'URL qui changent la liste de vidéos affichée (les autres, comme
# « flow=grid » ou « hl=fr », ne changent que la présentation)
_KEY_PARAMS = {"page", "sort", "view", "list", "shelf_id", "live_view", "p", "start-index", "start",
               "max-results", "query", "dt", "playlist_id", "channel_id", "user", "type", "tab"}


def make_session(pool: int = 16) -> requests.Session:
    session = requests.Session()
    # Les 429 et les erreurs serveur sont gérés plus haut (pause commune à tous les threads)
    retry = Retry(total=3, connect=3, read=2, backoff_factor=1.5,
                  status_forcelist=[500, 502, 503, 504], respect_retry_after_header=True)
    adapter = HTTPAdapter(max_retries=retry, pool_connections=pool, pool_maxsize=pool)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "fr,en;q=0.8"})
    # Évite la page de consentement aux cookies de YouTube
    session.cookies.set("CONSENT", "YES+1", domain=".youtube.com")
    session.cookies.set("SOCS", "CAI", domain=".youtube.com")
    return session


class Busy(Exception):
    """Archive.org refuse temporairement (429, 503, coupure réseau…)."""


# Pauses successives quand Archive.org renvoie « trop de requêtes »
BUSY_WAITS = (20, 60, 180)


class WaybackClient:
    def __init__(self, delay: float = 0.5, cancel: threading.Event | None = None,
                 log: Log | None = None, session: requests.Session | None = None,
                 limiter: RateLimiter | None = None):
        self.delay = delay
        self.cancel = cancel or threading.Event()
        self.log = log or (lambda msg: None)
        self.session = session or make_session()
        self.limiter = limiter or RateLimiter(delay, self.cancel)

    def pause(self, seconds: float | None = None) -> None:
        """Attend tout en restant interruptible."""
        if self.cancel.wait(self.delay if seconds is None else seconds):
            raise Cancelled()

    def check_cancel(self) -> None:
        if self.cancel.is_set():
            raise Cancelled()

    def get(self, url: str, *, params=None, timeout: float = 60, **kwargs) -> requests.Response:
        """GET poli : respecte le débit commun et patiente quand Archive.org sature.
        Lève `Busy` si Archive.org reste saturé malgré plusieurs pauses."""
        for attempt, wait in enumerate((*BUSY_WAITS, None)):
            self.limiter.wait()
            try:
                resp = self.session.get(url, params=params, timeout=timeout, **kwargs)
            except (requests.ConnectionError, requests.Timeout) as exc:
                reason = f"connexion impossible ({type(exc).__name__})"
            else:
                if resp.status_code not in (429, 503):
                    self.limiter.success()
                    return resp
                reason = f"HTTP {resp.status_code}"
                self.limiter.slow_down()
                retry_after = resp.headers.get("Retry-After", "")
                if wait is not None and retry_after.isdigit():
                    wait = max(wait, min(int(retry_after), 600))
            if wait is None:
                raise Busy(reason)
            if attempt == 0 or wait >= 60:
                self.log(f"Archive.org sature ({reason}) : pause de {wait} s…")
            self.limiter.cool_down(wait)
        raise Busy("saturé")  # pragma: no cover

    def cdx(self, url: str, match_type: str = "exact", html_only: bool = True,
            limit: int | None = None) -> list[Snapshot]:
        params: list[tuple[str, str]] = [
            ("url", url), ("output", "json"), ("matchType", match_type),
            ("fl", "timestamp,original,digest"), ("filter", "statuscode:200"),
            ("collapse", "digest"),
        ]
        if html_only:
            params.append(("filter", "mimetype:text/html"))
        if limit is not None:
            params.append(("limit", str(limit)))
        try:
            resp = self.get(CDX_API, params=params, timeout=90)
            resp.raise_for_status()
            rows = resp.json() if resp.text.strip() else []
        except (requests.RequestException, ValueError, Busy) as exc:
            self.log(f"Erreur de l'API Archive.org pour {url} : {exc}")
            return []
        return [Snapshot(row[0], row[1], row[2] if len(row) > 2 else "") for row in rows[1:] if len(row) >= 2]

    def fetch(self, snapshot: Snapshot) -> str | None:
        try:
            resp = self.get(snapshot.raw_url, timeout=60)
            resp.raise_for_status()
        except (requests.RequestException, Busy) as exc:
            self.log(f"Capture illisible ({snapshot.timestamp}) : {exc}")
            return None
        if "charset" not in resp.headers.get("content-type", "").lower():
            resp.encoding = "utf-8"  # YouTube sert toujours de l'UTF-8
        return resp.text

    def video_archived(self, video_id: str) -> bool | None:
        """Vérification express : le fichier vidéo est-il archivé ? (une seule requête)

        Renvoie None si Archive.org n'a pas pu répondre."""
        try:
            resp = self.get(VIDEOINFO_API, params={"vtype": "youtube", "vid": video_id}, timeout=45)
        except Busy:
            return None
        if resp.status_code == 404:
            return False
        if not resp.ok:
            return None
        try:
            data = resp.json()
        except ValueError:
            return False
        return bool(isinstance(data, dict) and data.get("formats"))

    # ----------------------------------------------------------------------

    def resolve_channel(self, ref: ChannelRef) -> tuple[str | None, set[ChannelRef], str]:
        """Trouve l'ID UC… de la chaîne, ses autres adresses et son nom, sur
        YouTube si elle existe encore, sinon dans ses pages archivées."""
        cid = ref.value if ref.kind == "channel" else None
        aliases: set[ChannelRef] = set()
        title = ""
        self.check_cancel()
        try:
            resp = self.session.get(ref.url, timeout=20)
            if resp.ok:
                found = extract_channel_id(resp.text)
                if found:
                    self.log(f"La chaîne existe encore sur YouTube : {found}")
                    return found, extract_channel_aliases(resp.text), extract_channel_title(resp.text)
        except requests.RequestException:
            pass
        self.log("Chaîne introuvable sur YouTube, recherche de son identité dans les archives…")
        snaps = self.cdx(ref.cdx_base, limit=-8)
        for snap in reversed(snaps):
            html = self.fetch(snap)
            if not html:
                continue
            found = extract_channel_id(html)
            aliases |= extract_channel_aliases(html)
            title = title or extract_channel_title(html)
            if found and not cid:
                cid = found
                self.log(f"Chaîne identifiée grâce à la capture du {format_timestamp(snap.timestamp)} : {cid}")
            if cid and title:
                break
        return cid, aliases, title

    def resolve_channel_id(self, ref: ChannelRef) -> str | None:
        return self.resolve_channel(ref)[0]

    def channel_bases(self, ref: ChannelRef, channel_id: str | None,
                      aliases: Iterable[ChannelRef] = ()) -> list[ChannelRef]:
        refs = [ref]
        if channel_id:
            refs.append(ChannelRef("channel", channel_id))
        refs.extend(aliases)
        if ref.kind in ("handle", "legacy", "c"):
            # Les anciennes chaînes avaient souvent un /user/ du même nom
            refs.append(ChannelRef("user", ref.value))
        if ref.kind in ("handle", "user", "c") and ref.value.lower() not in _RESERVED_PATHS:
            refs.append(ChannelRef("legacy", ref.value))  # youtube.com/nom
        unique: dict[str, ChannelRef] = {}
        for r in refs:
            unique.setdefault(r.path.lower(), r)
        return list(unique.values())

    def find_channel_snapshots(self, refs: Iterable[ChannelRef], channel_id: str | None,
                               thorough: bool = False, workers: int = 4) -> list[Snapshot]:
        """Liste les captures à explorer.

        Les captures au contenu identique (même empreinte) ne sont gardées
        qu'une fois. Par défaut, une seule capture par page et par mois (toutes
        adresses de la chaîne confondues) ; `thorough` les garde toutes."""
        refs = list(refs)
        queries: list[tuple[str, str, str, bool, Callable[[Snapshot], str]]] = []
        for ref in refs:
            page = lambda s, ref=ref: page_key(s.original, ref)  # noqa: E731
            queries.append((f"youtube.com/{ref.path}", ref.cdx_base, "exact", True, lambda s: ""))
            queries.append((f"youtube.com/{ref.path}/…", ref.cdx_base + "/", "prefix", True, page))
            if ref.kind != "legacy":
                mobile = f"m.youtube.com/{ref.path}"
                queries.append(("version mobile", mobile, "exact", True, lambda s: "m:"))
                queries.append(("version mobile/…", mobile + "/", "prefix", True, lambda s, page=page: "m:" + page(s)))
            if ref.kind == "user":
                name = ref.value
                queries.append(("flux RSS", f"www.youtube.com/feeds/videos.xml?user={name}", "exact", False,
                                lambda s: "rss-user"))
                for api in ("api", "base"):
                    queries.append((f"ancienne API ({api})", f"gdata.youtube.com/feeds/{api}/users/{name}/uploads",
                                    "prefix", False, lambda s: query_key(s.original)))
        if channel_id:
            uploads = "UU" + channel_id[2:]
            queries.append(("flux RSS de la chaîne", f"www.youtube.com/feeds/videos.xml?channel_id={channel_id}",
                            "exact", False, lambda s: "rss"))
            queries.append(("playlist « Mises en ligne »", f"www.youtube.com/playlist?list={uploads}", "prefix", True,
                            lambda s: "uploads:" + query_key(s.original)))
            queries.append(("flux RSS des mises en ligne", f"www.youtube.com/feeds/videos.xml?playlist_id={uploads}",
                            "exact", False, lambda s: "rss-uu"))
            for api in ("api", "base"):
                queries.append((f"ancienne API ({api})", f"gdata.youtube.com/feeds/{api}/users/{channel_id}/uploads",
                                "prefix", False, lambda s: query_key(s.original)))

        def run(q):
            label, url, match, html_only, _ = q
            return self.cdx(url, match_type=match, html_only=html_only)

        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            results = list(pool.map(run, queries))

        found: dict[object, Snapshot] = {}
        digests: set[str] = set()
        for (label, _, _, _, page_of), snaps in zip(queries, results):
            kept = [s for s in snaps if not any(p in urlparse(s.original).path.lower() for p in _USELESS_SUBPAGES)]
            before = len(found)
            for snap in sorted(kept, key=lambda s: s.timestamp):
                if snap.digest:
                    if snap.digest in digests:
                        continue
                    digests.add(snap.digest)
                key = snap.key if thorough else (page_of(snap), snap.timestamp[:6])
                found.setdefault(key, snap)
            if kept:
                self.log(f"  {label} : {len(kept)} capture(s), {len(found) - before} à explorer")
        return sorted(found.values(), key=lambda s: s.timestamp)


def query_key(url: str) -> str:
    """Chemin + paramètres qui comptent, pour regrouper les captures d'une même page."""
    parsed = urlparse(url if "://" in url else "https://" + url)
    params = sorted((k.lower(), v) for k, v in parse_qsl(parsed.query) if k.lower() in _KEY_PARAMS)
    query = "&".join(f"{k}={v}" for k, v in params)
    return parsed.path.lower().rstrip("/") + (f"?{query}" if query else "")


def page_key(url: str, ref: ChannelRef) -> str:
    """« https://www.youtube.com/user/nom/videos?view=0&flow=grid » → « videos?view=0 »."""
    key = query_key(url)
    prefix = "/" + ref.path.lower()
    if key.startswith(prefix):
        key = key[len(prefix):]
    return key.lstrip("/")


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
