# YouTube Archive Recovery Tools 🎥🕰️

Une suite d'outils en Python avec interface graphique (GUI) permettant de retrouver, télécharger et organiser les vidéos de chaînes YouTube supprimées en s'appuyant sur la Wayback Machine (Internet Archive).

## 🛠️ Prérequis et Installation

1. Assurez-vous d'avoir installé **Python 3**.
2. Clonez ou téléchargez ce repository.
3. Installez les dépendances requises en lançant cette commande dans votre terminal :

    ```bash
    pip install -r requirements.txt
    ```

## 🚀 Utilisation en 2 étapes
Étape 1 : Le Téléchargement (recuperer_chaine_gui.py)
Ce script prend l'URL d'une chaîne YouTube (même un @handle), fouille dans l'historique d'Archive.org pour retrouver tous les identifiants de vidéos, et télécharge les flux vidéos fonctionnels.

Génère un fichier rapport.csv pour reprendre le téléchargement en cas de coupure.
Gère automatiquement le rate-limiting pour éviter les bannissements.

Étape 2 : L'Organisation (organiser_archives_manuel.py)
Ce script lit le rapport.csv et nettoie le dossier de téléchargement :

Crée un sous-dossier individuel pour chaque vidéo.
Y déplace le fichier vidéo.
Récupère automatiquement la miniature et la description d'origine (.txt) via la Wayback Machine (sans retélécharger la vidéo).

## ⚠️ Avertissements
Ces scripts dépendent entièrement des captures réalisées par Internet Archive dans le passé. Si une vidéo n'a jamais été archivée (ou si seul le HTML a été sauvegardé sans le flux média), elle ne pourra pas être récupérée.
