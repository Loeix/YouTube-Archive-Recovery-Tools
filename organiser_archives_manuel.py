import tkinter as tk
from tkinter import ttk, filedialog, scrolledtext
import threading
import sys
import csv
import subprocess
import time
import shutil
from pathlib import Path

class PrintLogger:
    def __init__(self, textbox):
        self.textbox = textbox

    def write(self, text):
        self.textbox.insert(tk.END, text)
        self.textbox.see(tk.END)
    
    def flush(self):
        pass

class OrganizerApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Organisateur d'Archives YouTube")
        self.root.geometry("700x550")
        
        style = ttk.Style()
        style.theme_use('clam')
        
        main_frame = ttk.Frame(root, padding="15")
        main_frame.pack(fill=tk.BOTH, expand=True)
        
        ttk.Label(main_frame, text="Où se trouve le dossier contenant les vidéos et rapport.csv ?", font=("Arial", 10, "bold")).pack(anchor=tk.W, pady=(0, 5))
        
        dir_frame = ttk.Frame(main_frame)
        dir_frame.pack(fill=tk.X, pady=(0, 15))
        
        self.dir_var = tk.StringVar(value="")
        self.dir_entry = ttk.Entry(dir_frame, textvariable=self.dir_var)
        self.dir_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 10))
        
        self.browse_btn = ttk.Button(dir_frame, text="Parcourir...", command=self.browse_dir)
        self.browse_btn.pack(side=tk.RIGHT)
        
        self.start_btn = ttk.Button(main_frame, text="Démarrer l'organisation", command=self.start_process)
        self.start_btn.pack(pady=(0, 15), ipady=5, ipadx=10)
        
        ttk.Label(main_frame, text="Journal d'activité :", font=("Arial", 10, "bold")).pack(anchor=tk.W, pady=(0, 5))
        self.log_area = scrolledtext.ScrolledText(main_frame, wrap=tk.WORD, bg="black", fg="cyan", font=("Consolas", 9))
        self.log_area.pack(fill=tk.BOTH, expand=True)
        
        sys.stdout = PrintLogger(self.log_area)
        
    def browse_dir(self):
        folder = filedialog.askdirectory(title="Choisir le dossier des vidéos")
        if folder:
            self.dir_var.set(folder)
            
    def start_process(self):
        target_dir = self.dir_var.get().strip()
        
        if not target_dir:
            print("[!] Erreur : Veuillez d'abord sélectionner un dossier via le bouton 'Parcourir...'.")
            return
            
        self.start_btn.config(state=tk.DISABLED)
        self.browse_btn.config(state=tk.DISABLED)
        
        thread = threading.Thread(target=self.run_logic, args=(Path(target_dir),), daemon=True)
        thread.start()
        
    def run_logic(self, target_dir):
        try:
            print("="*50)
            print(f"DÉBUT DE L'ORGANISATION")
            print(f"Dossier cible : {target_dir}")
            print("="*50)
            
            rapport_path = target_dir / "rapport.csv"
            
            if not rapport_path.exists():
                print(f"\n[!] Le fichier 'rapport.csv' est introuvable dans ce dossier.")
                print("Es-tu sûr d'avoir sélectionné le bon emplacement ?")
                return

            with open(rapport_path, "r", encoding="utf-8") as f:
                lignes = list(csv.DictReader(f))

            for row in lignes:
                video_id = row.get("video_id")
                status = row.get("status")
                timestamp = row.get("capture_utilisee")

                if status != "OK" or not timestamp:
                    continue

                fichiers_correspondants = list(target_dir.glob(f"{video_id} - *"))
                fichiers_video = [f for f in fichiers_correspondants if f.is_file() and f.suffix.lower() in ('.mp4', '.mkv', '.webm', '.m4a')]

                if not fichiers_video:
                    continue

                fichier_source = fichiers_video[0]
                nom_base = fichier_source.stem
                
                # NOUVEAU : Nettoie les points et espaces à la fin pour Windows
                nom_base = nom_base.rstrip('. ')
                
                print(f"\n[+] Traitement de : {nom_base}")

                sous_dossier = target_dir / nom_base
                sous_dossier.mkdir(exist_ok=True)

                destination_video = sous_dossier / fichier_source.name
                shutil.move(str(fichier_source), str(destination_video))
                print("  -> Vidéo déplacée dans son dossier.")

                archive_url = f"https://web.archive.org/web/{timestamp}/https://www.youtube.com/watch?v={video_id}"
                outtmpl = str(sous_dossier / f"{nom_base}.%(ext)s")

                cmd = [
                    "yt-dlp", "--ignore-config", "--quiet", "--no-warnings", 
                    "--skip-download", "--write-description", "--write-thumbnail", 
                    "-o", outtmpl, archive_url
                ]

                print("  -> Téléchargement de la description et miniature...")
                result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
                
                if result.returncode == 0:
                    print("  -> Métadonnées récupérées avec succès !")
                    
                    # --- NOUVEAUTÉ : RENOMMAGE EN .TXT ---
                    fichier_desc = sous_dossier / f"{nom_base}.description"
                    if fichier_desc.exists():
                        fichier_txt = sous_dossier / f"{nom_base}.txt"
                        fichier_desc.rename(fichier_txt)
                        print("  -> Fichier description converti en .txt")
                    # -------------------------------------
                else:
                    erreur = result.stderr.strip().splitlines()[-1] if result.stderr.strip() else "Erreur inconnue"
                    print(f"  -> [!] Erreur mineure : {erreur[:60]}")

                time.sleep(1.5)

            print("\n" + "="*50)
            print("TERMINE ! Le dossier est maintenant organisé.")
            print("="*50)
            
        except Exception as e:
            print(f"\n[!] ERREUR : {e}")
        finally:
            self.root.after(0, lambda: self.start_btn.config(state=tk.NORMAL))
            self.root.after(0, lambda: self.browse_btn.config(state=tk.NORMAL))

if __name__ == "__main__":
    root = tk.Tk()
    app = OrganizerApp(root)
    root.mainloop()
