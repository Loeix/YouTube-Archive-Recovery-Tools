# YouTube Archive Recovery 🎥🕰️

Retrouvez les vidéos d'une chaîne YouTube **supprimée** grâce aux captures de la
[Wayback Machine](https://web.archive.org) (Internet Archive).

Vous donnez la chaîne, l'appli fait le reste :

1. elle identifie la chaîne, même disparue, à partir de ses pages archivées, et
   repère ses autres adresses (ancien `/user/`, `/c/`, `@handle`) ;
2. elle explore toutes les captures de la chaîne pour lister ses vidéos : accueil,
   onglet Vidéos **et ses pages suivantes**, playlist « Mises en ligne » (`UU…`),
   flux RSS, ancienne API GData (2008-2015), version mobile `m.youtube.com`… ;
3. elle cherche aussi les **copies déposées sur archive.org** par des internautes
   (items `youtube-ID` créés avec tubeup), souvent présentes quand la Wayback Machine
   n'a rien ;
4. elle vérifie chaque vidéo en **une seule requête** avant de lancer le téléchargement,
   traite **plusieurs vidéos en parallèle** et range chacune dans son propre dossier,
   avec sa **miniature**, sa **description** (`.txt`) et ses infos (`.info.json`).

Les vidéos d'autres chaînes qui apparaissent sur les pages archivées (suggestions,
chaînes mises en avant…) sont détectées et écartées.

## Installation

### Le plus simple (Windows)

Téléchargez `YouTubeArchiveRecovery.exe` dans la page
[Releases](https://github.com/Loeix/YouTube-Archive-Recovery-Tools/releases) et lancez-le.
Rien d'autre à installer.

L'appli se met à jour toute seule : au lancement, elle vérifie s'il existe une version
plus récente et propose de l'installer (le fichier téléchargé est vérifié par son
empreinte SHA-256). Vous pouvez aussi passer par **Aide → Rechercher les mises à jour**.
C'est important, car YouTube et Archive.org changent régulièrement et l'outil de
téléchargement embarqué (yt-dlp) doit suivre.

### Avec Python (3.10 ou plus)

```bash
pip install git+https://github.com/Loeix/YouTube-Archive-Recovery-Tools
yt-archive-recovery          # ouvre l'interface graphique
```

Ou sans installer, depuis une copie du dépôt :

```bash
pip install -r requirements.txt
python Lancer.pyw            # ou double-clic sur Lancer.pyw
```

## Utilisation

### Interface graphique

Collez l'adresse de la chaîne (`https://www.youtube.com/@nom`, `@nom`,
`youtube.com/user/nom`, `youtube.com/c/nom` ou l'identifiant `UC…`), choisissez un
dossier et cliquez sur **Démarrer**.

- Les compteurs en haut résument la récupération (trouvées, récupérées,
  introuvables, autres chaînes, à traiter), avec le temps restant estimé.
- L'onglet **Vidéos** montre l'avancement vidéo par vidéo ; on peut y chercher un
  titre et filtrer par statut. Un double-clic ouvre le dossier de la vidéo, un clic
  droit permet de la voir sur la Wayback Machine ou de la chercher sur archive.org.
- **Vidéos en parallèle** (3 par défaut) : plus c'est haut, plus c'est rapide, tant
  qu'Archive.org suit. L'appli ralentit d'elle-même s'il sature.
- Thème clair ou sombre : bouton en haut à droite (ou menu **Affichage**).
- **Arrêter** à tout moment : en relançant avec le même dossier, l'appli reprend
  exactement là où elle s'était arrêtée, sans refaire l'exploration.
- **Fichier → Ranger un dossier de la version 1…** range les dossiers créés par
  l'ancienne version de l'outil (vidéos à plat nommées `ID - Titre.mp4`).

### Ligne de commande

```bash
yt-archive-recovery recuperer "https://www.youtube.com/@nom" -o "D:\Archives\nom"
yt-archive-recovery recuperer @nom --reessayer          # retente les vidéos introuvables
yt-archive-recovery recuperer @nom --toutes-chaines     # garde aussi les vidéos d'autres chaînes
yt-archive-recovery recuperer @nom --approfondie       # explore toutes les captures (plus lent)
yt-archive-recovery recuperer @nom -j 5                # 5 vidéos en parallèle
yt-archive-recovery recuperer @nom --sans-archive-org  # Wayback Machine seulement
yt-archive-recovery ranger "D:\ancien_dossier"          # range un dossier de la version 1
yt-archive-recovery --help
```

## Ce que vous obtenez

```
Mon dossier/
├── rapport.csv                       ← une ligne par vidéo : statut, titre, date, dossier…
├── etat_recuperation.json            ← sert à reprendre une récupération interrompue
├── 2014-05-03 - Titre de la vidéo [dQw4w9WgXcQ]/
│   ├── 2014-05-03 - Titre de la vidéo [dQw4w9WgXcQ].mp4
│   ├── 2014-05-03 - Titre de la vidéo [dQw4w9WgXcQ].jpg
│   ├── 2014-05-03 - Titre de la vidéo [dQw4w9WgXcQ].txt
│   └── 2014-05-03 - Titre de la vidéo [dQw4w9WgXcQ].info.json
└── …
```

Statuts du rapport : `OK` (récupérée), `ECHEC` (fichier vidéo non archivé),
`AUTRE_CHAINE` (vidéo d'une autre chaîne, écartée). La colonne `source` indique
d'où vient la vidéo : `wayback` ou `archive.org`.

## ⚠️ Limites

- Une vidéo n'est récupérable que si Internet Archive a sauvegardé **le fichier vidéo
  lui-même** (ou si quelqu'un l'a déposée sur archive.org), pas seulement sa page.
  C'est souvent le cas pour les vidéos populaires, rarement pour toutes les vidéos
  d'une petite chaîne.
- Toutes les requêtes passent par un limiteur de débit commun (0,6 s entre deux
  requêtes par défaut, `--delai`) qui ralentit automatiquement après une erreur 429.
  Les captures au contenu identique ne sont lues qu'une fois, et par défaut une seule
  capture par page et par mois l'est ; cochez **Exploration approfondie** pour toutes
  les lire.
- Quand Archive.org sature, l'appli patiente puis retente. Si ça ne passe toujours
  pas, la vidéo n'est **pas** marquée introuvable : elle sera retentée à la prochaine
  reprise.
- Une vidéo trouvée seulement sur archive.org et dont l'item ne dit pas de quelle
  chaîne elle vient est gardée par défaut.

## Développement

```bash
pip install -e ".[dev]"
pytest
```

Le code est dans `src/yt_archive_recovery/` :

| Module | Rôle |
|---|---|
| `wayback.py` | API CDX, limiteur de débit, vérification express, extraction des ID |
| `archive_items.py` | copies de vidéos déposées sur archive.org (items `youtube-ID`) |
| `downloader.py` | téléchargement depuis la Wayback Machine (yt-dlp) ou archive.org |
| `pipeline.py` | enchaînement complet en parallèle, reprise, tri des autres chaînes |
| `report.py` | `rapport.csv` et état de reprise |
| `organizer.py` | rangement des dossiers de la version 1 |
| `gui.py` / `cli.py` | interface graphique et ligne de commande |

### Publier une nouvelle version

1. Augmentez `__version__` dans `src/yt_archive_recovery/__init__.py` (ex. `2.1.1`).
2. Committez, puis poussez le tag correspondant :
   `git tag v2.1.1 && git push && git push --tags`.

GitHub Actions compile le `.exe` et l'attache à la release ; tous les utilisateurs
se voient proposer la mise à jour au lancement suivant. Le workflow refuse un tag qui
ne correspond pas à `__version__`. Pensez à publier une version de temps en temps,
même sans changement, pour embarquer un yt-dlp à jour.

### Versions bêta

Chaque push sur la branche `beta` publie automatiquement une **préversion**
(`v2.1.0-beta.<n>`) avec son `.exe`, dans la page
[Releases](https://github.com/Loeix/YouTube-Archive-Recovery-Tools/releases)
(workflow `prerelease.yml`). Seules les 5 dernières bêtas sont gardées.

- Les utilisateurs de la version stable ne se voient **jamais** proposer une bêta.
- Un `.exe` bêta se met à jour vers la bêta suivante, puis vers la stable dès
  qu'elle sort.
- Pour publier la stable : fusionnez `beta` dans `main`, puis poussez le tag
  `vX.Y.Z` (voir ci-dessus).

## Licence

GPL-3.0, voir [LICENSE](LICENSE).
