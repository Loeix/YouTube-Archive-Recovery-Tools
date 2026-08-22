#!/usr/bin/env python3
"""
Interface Graphique (GUI) pour la récupération de vidéos YouTube via Wayback Machine.
"""

import tkinter as tk
from tkinter import ttk, filedialog, scrolledtext
import threading
import sys
import argparse
import csv
import re
import subprocess
import time
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# --- LOGIQUE MÉTIER (Identique à la V2) ---

CDX_API = "http://web.archive.org/cdx/search/cdx"
USER_AGENT = "Mozilla/5.0 (compatible; ArchiveRecoveryScript/GUI)"

VIDEO_ID_RE = re.compile(r'"videoId":"([a-zA-Z0-9_-]{11})"')
WATCH_URL_RE = re.compile(r'watch\?v=([a-zA-Z0-9_-]{11})')
OLD_HTML_RE = re.compile(r'data-context-item-id="([a-zA-Z0-9_-]{11})"')
THUMB_RE = re.compile(r'vi(?:_webp)?/([a-zA-Z0-9_-]{11})/')

REQUEST_DELAY = 1.5

def make_session():
    session = requests.Session()
    retry = Retry(total=6, connect=6, read=6, backoff_factor=2, status_forcelist=[429, 500, 502, 503, 504])
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update({"User-Agent": USER_AGENT})
    return session

SESSION = make_session()

def resolve_channel_url(url):
    if "/@" in url:
        print(f"[!] Handle détecté. Tentative de résolution en ID canonique (UC...)...")
        try:
            resp = requests.get(url, timeout=15)
            match = re.search(r'(?:"channelId":"|<meta itemprop="identifier" content=")(UC[a-zA-Z0-9_-]{22})', resp.text)
            if match:
                real_url = f"https://www.youtube.com/channel/{match.group(1)}"
                print(f"-> Résolu avec succès : {real_url}")
                return real_url
        except Exception as e:
            print(f"-> Impossible de résoudre le handle ({e}). Utilisation de l'URL d'origine.")
    return url

def cdx_query(url_pattern, match_type="prefix", filter_status="200"):
    params = {"url": url_pattern, "output": "json", "matchType": match_type, "collapse": "timestamp:8", "fl": "timestamp,original,statuscode"}
    if filter_status: params["filter"] = f"statuscode:{filter_status}"
    
    time.sleep(REQUEST_DELAY)
    try:
        resp = SESSION.get(CDX_API, params=params, timeout=45)
        resp.raise_for_status()
    except Exception as e:
        print(f"[!] Erreur CDX API pour {url_pattern} : {e}")
        return []

    data = resp.json()
    if not data or len(data) < 2: return []
    return [(row[0], row[1]) for row in data[1:]]

def find_channel_snapshots(channel_url):
    channel_url = channel_url.rstrip("/")
    patterns = [channel_url, channel_url + "/videos", channel_url + "/playlists", channel_url + "/featured"]
    all_snapshots = []
    for pattern in patterns:
        print(f"Recherche de captures pour : {pattern}")
        snaps = cdx_query(pattern, match_type="exact")
        print(f"  -> {len(snaps)} capture(s) trouvée(s)")
        all_snapshots.extend(snaps)
        time.sleep(0.5)
    return all_snapshots

def extract_video_ids_from_snapshot(timestamp, original_url):
    archive_url = f"https://web.archive.org/web/{timestamp}/{original_url}"
    time.sleep(REQUEST_DELAY)
    try:
        resp = SESSION.get(archive_url, timeout=45)
        resp.raise_for_status()
    except:
        return set()

    ids = set(VIDEO_ID_RE.findall(resp.text)) | set(WATCH_URL_RE.findall(resp.text)) | set(OLD_HTML_RE.findall(resp.text)) | set(THUMB_RE.findall(resp.text))
    return ids

def find_video_snapshots(video_id):
    watch_url = f"https://www.youtube.com/watch?v={video_id}"
    snaps = cdx_query(watch_url, match_type="exact", filter_status=None)
    snaps.sort(key=lambda x: x[0])
    return snaps

def try_download(video_id, snapshots, output_dir):
    if not snapshots: return False, None
    for timestamp, original_url in snapshots:
        archive_watch_url = f"https://web.archive.org/web/{timestamp}if_/{original_url}"
        print(f"  Tentative via capture {timestamp} ...")
        outtmpl = str(output_dir / f"%(id)s - %(title)s.%(ext)s")
        cmd = ["yt-dlp", "--ignore-config", "--no-warnings", "--quiet", "--no-progress", "--retries", "4", "--socket-timeout", "30", "-o", outtmpl, archive_watch_url]
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        except subprocess.TimeoutExpired:
            print("    -> Timeout, passage à la suivante")
            continue
        except FileNotFoundError:
            print("    -> [!] yt-dlp introuvable.")
            return False, None
            
        if result.returncode == 0:
            print(f"    -> Succès ! (Capture {timestamp})")
            return True, timestamp
        else:
            err = result.stderr.strip().splitlines()[-1] if result.stderr.strip() else "erreur inconnue"
            print(f"    -> Échec ({err[:80]}...)")
        time.sleep(REQUEST_DELAY)
    return False, None

# --- CLASSE DE REDIRECTION POUR LA GUI ---

class PrintLogger:
    def __init__(self, textbox):
        self.textbox = textbox

    def write(self, text):
        self.textbox.insert(tk.END, text)
        self.textbox.see(tk.END) # Scroll automatique vers le bas
    
    def flush(self):
        pass

# --- INTERFACE GRAPHIQUE ---

class ArchiveApp:
    def __init__(self, root):
        self.root = root
        self.root.title("YouTube Archive Downloader")
        self.root.geometry("700x550")
        
        # Style
        style = ttk.Style()
        style.theme_use('clam')
        
        # Frame principale
        main_frame = ttk.Frame(root, padding="15")
        main_frame.pack(fill=tk.BOTH, expand=True)
        
        # URL Entrée
        ttk.Label(main_frame, text="URL de la chaîne YouTube :", font=("Arial", 10, "bold")).pack(anchor=tk.W, pady=(0, 5))
        self.url_var = tk.StringVar()
        self.url_entry = ttk.Entry(main_frame, textvariable=self.url_var, width=70)
        self.url_entry.pack(fill=tk.X, pady=(0, 15))
        
        # Dossier de sortie
        ttk.Label(main_frame, text="Dossier de sauvegarde :", font=("Arial", 10, "bold")).pack(anchor=tk.W, pady=(0, 5))
        dir_frame = ttk.Frame(main_frame)
        dir_frame.pack(fill=tk.X, pady=(0, 15))
        
        self.dir_var = tk.StringVar(value="./videos_recuperees")
        self.dir_entry = ttk.Entry(dir_frame, textvariable=self.dir_var)
        self.dir_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 10))
        
        self.browse_btn = ttk.Button(dir_frame, text="Parcourir...", command=self.browse_dir)
        self.browse_btn.pack(side=tk.RIGHT)
        
        # Bouton Lancer
        self.start_btn = ttk.Button(main_frame, text="Démarrer la récupération", command=self.start_process)
        self.start_btn.pack(pady=(0, 15), ipady=5, ipadx=10)
        
        # Zone de logs (Console)
        ttk.Label(main_frame, text="Journal d'activité :", font=("Arial", 10, "bold")).pack(anchor=tk.W, pady=(0, 5))
        self.log_area = scrolledtext.ScrolledText(main_frame, wrap=tk.WORD, bg="black", fg="lightgreen", font=("Consolas", 9))
        self.log_area.pack(fill=tk.BOTH, expand=True)
        
        # Rediriger print() vers la zone de texte
        sys.stdout = PrintLogger(self.log_area)
        
    def browse_dir(self):
        folder = filedialog.askdirectory(title="Choisir le dossier de sauvegarde")
        if folder:
            self.dir_var.set(folder)
            
    def start_process(self):
        url = self.url_var.get().strip()
        if not url:
            print("[!] Veuillez entrer une URL.")
            return
            
        # Désactiver les boutons pendant que ça tourne
        self.start_btn.config(state=tk.DISABLED)
        self.browse_btn.config(state=tk.DISABLED)
        
        # Lancer le script métier dans un Thread séparé
        thread = threading.Thread(target=self.run_logic, args=(url, self.dir_var.get()), daemon=True)
        thread.start()
        
    def run_logic(self, channel_url, output_path):
        try:
            print("="*50)
            print("DÉMARRAGE DE LA RÉCUPÉRATION")
            print("="*50)
            
            output_dir = Path(output_path)
            output_dir.mkdir(parents=True, exist_ok=True)
            
            resolved_url = resolve_channel_url(channel_url)
            channel_snapshots = find_channel_snapshots(resolved_url)
            
            if not channel_snapshots:
                print("Aucune capture trouvée sur Archive.org.")
                return

            print(f"\n--- Extraction des IDs ({len(channel_snapshots)} captures) ---")
            all_video_ids = set()
            for i, (ts, orig) in enumerate(channel_snapshots, 1):
                ids = extract_video_ids_from_snapshot(ts, orig)
                all_video_ids |= ids
                if i % 10 == 0: print(f"  Progression: {i}/{len(channel_snapshots)}...")

            print(f"\n=> {len(all_video_ids)} vidéo(s) unique(s) trouvée(s).")
            if not all_video_ids: return

            video_list = sorted(all_video_ids)
            report_path = output_dir / "rapport.csv"
            already_done = set()
            
            if report_path.exists():
                with open(report_path, "r", encoding="utf-8") as f:
                    for row in csv.DictReader(f):
                        already_done.add(row["video_id"])
                print(f"Reprise : {len(already_done)} vidéo(s) déjà traitée(s) sautées.")

            write_header = not report_path.exists()
            with open(report_path, "a", newline="", encoding="utf-8") as report_file:
                writer = csv.DictWriter(report_file, fieldnames=["video_id", "status", "capture_utilisee", "nb_captures"])
                if write_header: writer.writeheader()

                to_process = [v for v in video_list if v not in already_done]
                print(f"\n--- Téléchargement de {len(to_process)} vidéo(s) ---")

                for i, video_id in enumerate(to_process, 1):
                    print(f"\n[{i}/{len(to_process)}] Vidéo : {video_id}")
                    snapshots = find_video_snapshots(video_id)
                    success, used_ts = try_download(video_id, snapshots, output_dir)
                    
                    writer.writerow({
                        "video_id": video_id, "status": "OK" if success else "ECHEC",
                        "capture_utilisee": used_ts or "", "nb_captures": len(snapshots)
                    })
                    report_file.flush()

            print("\n" + "="*50)
            print("TERMINÉ AVEC SUCCÈS")
            print("="*50)
            
        except Exception as e:
            print(f"\n[!] UNE ERREUR CRITIQUE EST SURVENUE : {e}")
        finally:
            # Réactiver les boutons à la fin
            self.root.after(0, lambda: self.start_btn.config(state=tk.NORMAL))
            self.root.after(0, lambda: self.browse_btn.config(state=tk.NORMAL))

if __name__ == "__main__":
    root = tk.Tk()
    app = ArchiveApp(root)
    root.mainloop()