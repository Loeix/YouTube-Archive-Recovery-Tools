"""Double-cliquez sur ce fichier pour ouvrir l'appli sans rien installer
(il faut seulement Python et les dépendances : pip install -r requirements.txt)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from yt_archive_recovery.gui import main  # noqa: E402

main()
