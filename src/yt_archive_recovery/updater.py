"""Mise à jour automatique du .exe à partir des Releases GitHub.

Principe : on interroge la dernière release du dépôt ; si son tag (vX.Y.Z)
est plus récent que la version en cours, on télécharge le nouvel .exe à côté
de l'actuel, on vérifie son empreinte SHA-256 publiée par GitHub, puis on
échange les fichiers. Windows interdit d'écraser un .exe en cours
d'exécution mais permet de le renommer : l'ancien devient « .old » et sera
supprimé au prochain lancement."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import requests

from . import __version__

REPO = "Loeix/YouTube-Archive-Recovery-Tools"
LATEST_RELEASE_API = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_API = f"https://api.github.com/repos/{REPO}/releases"
ASSET_NAME = "YouTubeArchiveRecovery.exe"


@dataclass
class UpdateInfo:
    version: str
    download_url: str
    size: int
    sha256: str  # vide si GitHub ne l'a pas fourni
    notes: str
    page_url: str


def is_frozen() -> bool:
    """Vrai quand l'appli tourne depuis le .exe (et non depuis les sources)."""
    return bool(getattr(sys, "frozen", False))


def current_exe() -> Path:
    return Path(sys.executable).resolve()


def parse_version(text: str) -> tuple[int, ...]:
    numbers = re.findall(r"\d+", text.split("-")[0])
    return tuple(int(n) for n in numbers[:3]) or (0,)


def is_beta(version: str = __version__) -> bool:
    return "beta" in version.lower()


def version_key(text: str) -> tuple:
    """« 2.1.0-beta.5 » < « 2.1.0-beta.12 » < « 2.1.0 » < « 2.1.1-beta.1 »."""
    base = parse_version(text)
    base = base + (0,) * (3 - len(base))
    match = re.search(r"beta\.?(\d+)", text, re.IGNORECASE)
    return (*base, 0, int(match.group(1))) if match else (*base, 1, 0)


def is_newer(candidate: str, current: str = __version__) -> bool:
    return version_key(candidate) > version_key(current)


def check_for_update(timeout: float = 10, current: str = __version__) -> UpdateInfo | None:
    """Renvoie la mise à jour disponible, ou None (y compris en cas d'erreur réseau).

    Une version stable ne regarde que les releases stables. Une version bêta
    regarde aussi les préversions (et passe à la stable dès qu'elle sort)."""
    beta = is_beta(current)
    try:
        resp = requests.get(RELEASES_API if beta else LATEST_RELEASE_API, timeout=timeout,
                            params={"per_page": 30} if beta else None,
                            headers={"Accept": "application/vnd.github+json"})
        resp.raise_for_status()
        data = resp.json()
    except (requests.RequestException, ValueError):
        return None
    candidates = data if isinstance(data, list) else [data]
    candidates = [r for r in candidates if isinstance(r, dict) and not r.get("draft")
                  and (beta or not r.get("prerelease"))]
    if not candidates:
        return None
    release = max(candidates, key=lambda r: version_key(r.get("tag_name") or ""))
    tag = release.get("tag_name") or ""
    if not is_newer(tag, current):
        return None
    for asset in release.get("assets") or []:
        if asset.get("name") == ASSET_NAME:
            digest = asset.get("digest") or ""
            return UpdateInfo(
                version=tag.lstrip("v"),
                download_url=asset["browser_download_url"],
                size=int(asset.get("size") or 0),
                sha256=digest.split(":", 1)[1].lower() if digest.startswith("sha256:") else "",
                notes=(release.get("body") or "").strip(),
                page_url=release.get("html_url") or f"https://github.com/{REPO}/releases",
            )
    return None


def download_update(info: UpdateInfo, target_dir: Path,
                    progress: Callable[[float | None], None] | None = None) -> Path:
    """Télécharge le nouvel .exe dans target_dir et vérifie son intégrité."""
    tmp = target_dir / (ASSET_NAME + ".download")
    digest = hashlib.sha256()
    done = 0
    with requests.get(info.download_url, stream=True, timeout=60) as resp:
        resp.raise_for_status()
        total = int(resp.headers.get("Content-Length") or info.size or 0)
        with open(tmp, "wb") as fh:
            for chunk in resp.iter_content(chunk_size=256 * 1024):
                fh.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                if progress:
                    progress(done / total if total else None)
    if info.size and done != info.size:
        tmp.unlink(missing_ok=True)
        raise OSError(f"Téléchargement incomplet ({done} octets sur {info.size}).")
    if info.sha256 and digest.hexdigest() != info.sha256:
        tmp.unlink(missing_ok=True)
        raise OSError("Le fichier téléchargé est corrompu (empreinte SHA-256 différente).")
    return tmp


def install_update(new_exe: Path, exe: Path) -> None:
    """Remplace exe par new_exe. L'ancien est gardé en « .old » jusqu'au prochain lancement."""
    old = exe.with_name(exe.name + ".old")
    old.unlink(missing_ok=True)
    os.replace(exe, old)
    try:
        os.replace(new_exe, exe)
    except OSError:
        os.replace(old, exe)  # on remet l'ancien en place
        raise


def restart(exe: Path) -> None:
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    # PyInstaller : le nouveau processus doit décompresser son propre dossier temporaire
    env = {k: v for k, v in os.environ.items() if not k.startswith("_PYI") and k != "_MEIPASS2"}
    subprocess.Popen([str(exe)], creationflags=flags, close_fds=True, env=env)


def cleanup_previous_update() -> None:
    if not is_frozen():
        return
    try:
        current_exe().with_name(current_exe().name + ".old").unlink(missing_ok=True)
    except OSError:
        pass  # l'ancienne version se ferme encore : ce sera fait au prochain lancement
