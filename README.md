# YouTube Archive Recovery 🎥🕰️

Retrouvez les vidéos d'une chaîne YouTube **supprimée** grâce aux captures de la
[Wayback Machine](https://web.archive.org) (Internet Archive).

Vous donnez la chaîne, l'appli fait le reste :

1. elle identifie la chaîne, même disparue, à partir de ses pages archivées ;
2. elle explore toutes les captures de la chaîne (accueil, onglet Vidéos, playlists,
   flux RSS, anciennes adresses `/user/`…) pour lister ses vidéos ;
3. elle télécharge chaque vidéo dont le fichier a été archivé et la range dans son
   propre dossier, avec sa **miniature**, sa **description** (`.txt`) et ses infos (`.info.json`).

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

- L'onglet **Vidéos** montre l'avancement vidéo par vidéo. Un double-clic ouvre le
  dossier de la vidéo, un clic droit permet de la voir sur la Wayback Machine.
- **Arrêter** à tout moment : en relançant avec le même dossier, l'appli reprend
  exactement là où elle s'était arrêtée, sans refaire l'exploration.
- **Fichier → Ranger un dossier de la version 1…** range les dossiers créés par
  l'ancienne version de l'outil (vidéos à plat nommées `ID - Titre.mp4`).

### Ligne de commande

```bash
yt-archive-recovery recuperer "https://www.youtube.com/@nom" -o "D:\Archives\nom"
yt-archive-recovery recuperer @nom --reessayer          # retente les vidéos introuvables
yt-archive-recovery recuperer @nom --toutes-chaines     # garde aussi les vidéos d'autres chaînes
yt-archive-recovery recuperer @nom --approfondie       # explore une capture par jour (plus lent)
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
`AUTRE_CHAINE` (vidéo d'une autre chaîne, écartée).

## ⚠️ Limites

- Une vidéo n'est récupérable que si Internet Archive a sauvegardé **le fichier vidéo
  lui-même**, pas seulement sa page. C'est souvent le cas pour les vidéos populaires,
  rarement pour toutes les vidéos d'une petite chaîne.
- L'appli fait une pause entre chaque requête pour ne pas surcharger Archive.org.
  Par défaut, elle n'explore qu'une capture par page et par mois (une chaîne connue
  peut en avoir des milliers, presque identiques) ; cochez **Exploration approfondie**
  pour toutes les lire.
- Quand Archive.org sature (erreur 429), l'appli patiente puis retente. Si ça ne passe
  toujours pas, la vidéo n'est **pas** marquée introuvable : elle sera retentée à la
  prochaine reprise.

## Développement

```bash
pip install -e ".[dev]"
pytest
```

Le code est dans `src/yt_archive_recovery/` :

| Module | Rôle |
|---|---|
| `wayback.py` | API CDX d'Archive.org, lecture des captures, extraction des ID |
| `downloader.py` | téléchargement d'une vidéo archivée avec yt-dlp |
| `pipeline.py` | enchaînement complet, reprise, tri des autres chaînes |
| `report.py` | `rapport.csv` et état de reprise |
| `organizer.py` | rangement des dossiers de la version 1 |
| `gui.py` / `cli.py` | interface graphique et ligne de commande |

### Publier une nouvelle version

1. Augmentez `__version__` dans `src/yt_archive_recovery/__init__.py` (ex. `2.0.1`).
2. Committez, puis poussez le tag correspondant :
   `git tag v2.0.1 && git push && git push --tags`.

GitHub Actions compile le `.exe` et l'attache à la release ; tous les utilisateurs
se voient proposer la mise à jour au lancement suivant. Le workflow refuse un tag qui
ne correspond pas à `__version__`. Pensez à publier une version de temps en temps,
même sans changement, pour embarquer un yt-dlp à jour.

## Licence

GPL-3.0, voir [LICENSE](LICENSE).
