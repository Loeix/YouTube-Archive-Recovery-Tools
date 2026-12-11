"""Ligne de commande. Sans argument, ouvre l'interface graphique."""

from __future__ import annotations

import argparse
import sys
import threading
from pathlib import Path

from . import APP_NAME, __version__
from .report import VideoRecord
from .wayback import Cancelled


class ConsoleListener:
    def __init__(self) -> None:
        self._last_stage = ""

    def log(self, message: str) -> None:
        print(message, flush=True)

    def stage(self, title: str, done: int, total: int) -> None:
        if title != self._last_stage:
            self._last_stage = title
            print(f"\n== {title} ==", flush=True)

    def video(self, record: VideoRecord) -> None:
        pass

    def download_progress(self, fraction: float | None, text: str) -> None:
        pass


def _recover(args: argparse.Namespace) -> int:
    from .pipeline import Options, Recovery

    options = Options(
        channel=args.chaine,
        output_dir=Path(args.dossier),
        only_this_channel=not args.toutes_chaines,
        retry_failed=args.reessayer,
        write_metadata=not args.sans_metadonnees,
        delay=args.delai,
        thorough=args.approfondie,
    )
    cancel = threading.Event()
    try:
        summary = Recovery(options, ConsoleListener(), cancel).run()
    except KeyboardInterrupt:
        cancel.set()
        print("\nInterrompu.")
        return 130
    except ValueError as exc:
        print(f"Erreur : {exc}", file=sys.stderr)
        return 2
    print(f"\n{summary.found} vidéo(s) trouvée(s) : {summary.ok} récupérée(s), "
          f"{summary.failed} introuvable(s), {summary.other_channel} d'autres chaînes (écartées).")
    print(f"Rapport : {Path(args.dossier) / 'rapport.csv'}")
    return 1 if summary.cancelled else 0


def _organize(args: argparse.Namespace) -> int:
    from .organizer import organize_folder

    try:
        count = organize_folder(Path(args.dossier), log=print)
    except (KeyboardInterrupt, Cancelled):
        print("\nInterrompu.")
        return 130
    print(f"\n{count} vidéo(s) rangée(s).")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="yt-archive-recovery",
        description=f"{APP_NAME} : récupère les vidéos d'une chaîne YouTube supprimée via la Wayback Machine.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="commande")

    rec = sub.add_parser("recuperer", help="trouver et télécharger les vidéos d'une chaîne")
    rec.add_argument("chaine", help="URL de la chaîne, @handle ou ID (UC…)")
    rec.add_argument("-o", "--dossier", default="videos_recuperees", help="dossier de destination")
    rec.add_argument("--toutes-chaines", action="store_true",
                     help="garder aussi les vidéos d'autres chaînes vues sur les pages archivées")
    rec.add_argument("--reessayer", action="store_true", help="retenter les vidéos introuvables la dernière fois")
    rec.add_argument("--sans-metadonnees", action="store_true",
                     help="ne pas enregistrer miniature, description et infos JSON")
    rec.add_argument("--approfondie", action="store_true",
                     help="explorer une capture par jour au lieu d'une par mois (beaucoup plus lent)")
    rec.add_argument("--delai", type=float, default=1.5,
                     help="pause en secondes entre deux requêtes à Archive.org (défaut : 1.5)")
    rec.set_defaults(func=_recover)

    org = sub.add_parser("ranger", help="ranger un dossier créé par la version 1 de l'outil")
    org.add_argument("dossier")
    org.set_defaults(func=_organize)

    sub.add_parser("gui", help="ouvrir l'interface graphique")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if getattr(args, "func", None) is None:
        from .gui import main as gui_main
        gui_main()
        return 0
    return args.func(args)
