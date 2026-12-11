"""Interface graphique (Tkinter).

Le travail tourne dans un thread séparé et communique avec la fenêtre par une
file de messages : Tkinter n'est jamais appelé depuis ce thread."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
import webbrowser
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import APP_NAME, __version__, updater
from .pipeline import PENDING, RUNNING, Options, Recovery
from .report import FAILED, OK, OTHER_CHANNEL, REPORT_NAME, Report, VideoRecord
from .wayback import Cancelled, parse_channel

SETTINGS_PATH = Path.home() / ".yt-archive-recovery.json"
REPO_URL = "https://github.com/Loeix/YouTube-Archive-Recovery-Tools"

STATUS_DISPLAY = {
    PENDING: ("En attente", "pending"),
    RUNNING: ("Téléchargement…", "running"),
    OK: ("Récupérée", "ok"),
    FAILED: ("Introuvable", "failed"),
    OTHER_CHANNEL: ("Autre chaîne", "other"),
}

HELP_TEXT = """\
1. Indiquez la chaîne : son URL, son @handle ou son identifiant (UC…).
   Les anciennes adresses /user/… et /c/… fonctionnent aussi.

2. Choisissez un dossier de destination puis cliquez sur « Démarrer ».

L'appli cherche toutes les captures de la chaîne sur la Wayback Machine
(pages de la chaîne, onglet Vidéos, flux RSS…), en extrait les vidéos,
puis télécharge celles dont le fichier vidéo a été archivé.

Chaque vidéo récupérée est rangée dans son propre dossier avec sa
miniature, sa description (.txt) et ses informations (.info.json).

Vous pouvez arrêter à tout moment : en relançant avec le même dossier,
l'appli reprend là où elle s'était arrêtée. Le fichier rapport.csv
récapitule le résultat pour chaque vidéo.

Une vidéo n'est récupérable que si Archive.org a sauvegardé le fichier
vidéo lui-même, pas seulement sa page : c'est rarement le cas pour
toutes les vidéos d'une chaîne."""


def open_path(path: Path) -> None:
    if sys.platform.startswith("win"):
        os.startfile(path)  # noqa: S606 - ouverture volontaire dans l'explorateur
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


class QueueListener:
    """Transmet les événements du traitement à la fenêtre."""

    def __init__(self, q: queue.Queue):
        self.q = q

    def log(self, message: str) -> None:
        self.q.put(("log", message))

    def stage(self, title: str, done: int, total: int) -> None:
        self.q.put(("stage", title, done, total))

    def video(self, record: VideoRecord) -> None:
        self.q.put(("video", record))

    def download_progress(self, fraction: float | None, text: str) -> None:
        self.q.put(("dl", fraction, text))


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.queue: queue.Queue = queue.Queue()
        self.cancel = threading.Event()
        self.worker: threading.Thread | None = None
        self.records: dict[str, VideoRecord] = {}

        root.title(APP_NAME)
        scale = max(1.0, root.winfo_fpixels("1i") / 96)  # mise à l'échelle Windows (125 %, 150 %…)
        root.geometry(f"{int(1000 * scale)}x{int(700 * scale)}")
        root.minsize(int(760 * scale), int(520 * scale))
        root.protocol("WM_DELETE_WINDOW", self.on_close)

        self._setup_style()
        self._build_menu()
        self._build_form()
        self._build_progress()
        self._build_tabs()
        self._load_settings()
        self._set_running(False)
        self.root.after(100, self._poll_queue)

        updater.cleanup_previous_update()
        if updater.is_frozen():
            self.root.after(1500, lambda: self.check_updates(manual=False))

    # ------------------------------------------------------------------ UI

    def _setup_style(self) -> None:
        style = ttk.Style(self.root)
        if "vista" in style.theme_names():
            style.theme_use("vista")
        elif "clam" in style.theme_names():
            style.theme_use("clam")
        style.configure("Title.TLabel", font=("Segoe UI", 15, "bold"))
        style.configure("Sub.TLabel", foreground="#666")
        style.configure("Accent.TButton", font=("Segoe UI", 10, "bold"), padding=(14, 6))
        style.configure("Treeview", rowheight=int(24 * max(1.0, self.root.winfo_fpixels("1i") / 96)))

    def _build_menu(self) -> None:
        menubar = tk.Menu(self.root)
        file_menu = tk.Menu(menubar, tearoff=False)
        file_menu.add_command(label="Ouvrir le dossier de destination", command=self.open_output)
        file_menu.add_command(label="Ouvrir le rapport (CSV)", command=self.open_report)
        file_menu.add_separator()
        file_menu.add_command(label="Ranger un dossier de la version 1…", command=self.organize_legacy)
        file_menu.add_separator()
        file_menu.add_command(label="Quitter", command=self.on_close)
        menubar.add_cascade(label="Fichier", menu=file_menu)

        help_menu = tk.Menu(menubar, tearoff=False)
        help_menu.add_command(label="Comment ça marche ?", command=self.show_help)
        help_menu.add_command(label="Rechercher les mises à jour", command=lambda: self.check_updates(manual=True))
        help_menu.add_command(label="Page du projet", command=lambda: webbrowser.open(REPO_URL))
        help_menu.add_command(label="À propos", command=self.show_about)
        menubar.add_cascade(label="Aide", menu=help_menu)
        self.root.config(menu=menubar)

    def _build_form(self) -> None:
        top = ttk.Frame(self.root, padding=(16, 14, 16, 6))
        top.pack(fill=tk.X)
        ttk.Label(top, text=APP_NAME, style="Title.TLabel").pack(anchor=tk.W)
        ttk.Label(top, text="Retrouvez les vidéos d'une chaîne YouTube disparue grâce à la Wayback Machine.",
                  style="Sub.TLabel").pack(anchor=tk.W, pady=(0, 10))

        form = ttk.Frame(top)
        form.pack(fill=tk.X)
        form.columnconfigure(1, weight=1)

        ttk.Label(form, text="Chaîne :").grid(row=0, column=0, sticky=tk.W, padx=(0, 8), pady=4)
        self.channel_var = tk.StringVar()
        self.channel_entry = ttk.Entry(form, textvariable=self.channel_var)
        self.channel_entry.grid(row=0, column=1, columnspan=2, sticky=tk.EW, pady=4)
        self.channel_entry.bind("<Return>", lambda e: self.start())
        ttk.Label(form, text="ex. https://www.youtube.com/@nom, @nom, youtube.com/user/nom ou UC…",
                  style="Sub.TLabel").grid(row=1, column=1, sticky=tk.W)

        ttk.Label(form, text="Destination :").grid(row=2, column=0, sticky=tk.W, padx=(0, 8), pady=(8, 4))
        self.dir_var = tk.StringVar(value=str(Path.home() / "Videos" / "YouTube Archive"))
        self.dir_entry = ttk.Entry(form, textvariable=self.dir_var)
        self.dir_entry.grid(row=2, column=1, sticky=tk.EW, pady=(8, 4))
        self.browse_btn = ttk.Button(form, text="Parcourir…", command=self.browse_dir)
        self.browse_btn.grid(row=2, column=2, padx=(8, 0), pady=(8, 4))

        opts = ttk.Frame(top)
        opts.pack(fill=tk.X, pady=(8, 0))
        self.only_channel_var = tk.BooleanVar(value=True)
        self.metadata_var = tk.BooleanVar(value=True)
        self.retry_var = tk.BooleanVar(value=False)
        self.thorough_var = tk.BooleanVar(value=False)
        self.option_widgets = [
            ttk.Checkbutton(opts, text="Écarter les vidéos d'autres chaînes", variable=self.only_channel_var),
            ttk.Checkbutton(opts, text="Miniature et description", variable=self.metadata_var),
            ttk.Checkbutton(opts, text="Retenter les vidéos introuvables", variable=self.retry_var),
            ttk.Checkbutton(opts, text="Exploration approfondie (plus lent)", variable=self.thorough_var),
        ]
        for w in self.option_widgets:
            w.pack(side=tk.LEFT, padx=(0, 18))

        buttons = ttk.Frame(top)
        buttons.pack(fill=tk.X, pady=(12, 0))
        self.start_btn = ttk.Button(buttons, text="Démarrer", style="Accent.TButton", command=self.start)
        self.start_btn.pack(side=tk.LEFT)
        self.stop_btn = ttk.Button(buttons, text="Arrêter", command=self.stop)
        self.stop_btn.pack(side=tk.LEFT, padx=(8, 0))
        ttk.Button(buttons, text="Ouvrir le dossier", command=self.open_output).pack(side=tk.RIGHT)

    def _build_progress(self) -> None:
        box = ttk.Frame(self.root, padding=(16, 6))
        box.pack(fill=tk.X)
        box.columnconfigure(0, weight=1)
        self.stage_var = tk.StringVar(value="Prêt.")
        ttk.Label(box, textvariable=self.stage_var).grid(row=0, column=0, sticky=tk.W)
        self.counts_var = tk.StringVar()
        ttk.Label(box, textvariable=self.counts_var, style="Sub.TLabel").grid(row=0, column=1, sticky=tk.E)
        self.progress = ttk.Progressbar(box, mode="determinate")
        self.progress.grid(row=1, column=0, columnspan=2, sticky=tk.EW, pady=(4, 2))
        self.dl_var = tk.StringVar()
        ttk.Label(box, textvariable=self.dl_var, style="Sub.TLabel").grid(row=2, column=0, sticky=tk.W)
        self.dl_progress = ttk.Progressbar(box, mode="determinate", length=220)
        self.dl_progress.grid(row=2, column=1, sticky=tk.E)

    def _build_tabs(self) -> None:
        tabs = ttk.Notebook(self.root)
        tabs.pack(fill=tk.BOTH, expand=True, padx=16, pady=(6, 14))

        # Onglet vidéos
        frame = ttk.Frame(tabs)
        columns = ("statut", "date", "titre", "id")
        self.tree = ttk.Treeview(frame, columns=columns, show="headings", selectmode="browse")
        for col, text, width, stretch in (
            ("statut", "Statut", 130, False), ("date", "Publiée le", 100, False),
            ("titre", "Titre", 420, True), ("id", "ID", 120, False),
        ):
            self.tree.heading(col, text=text, command=lambda c=col: self._sort_by(c))
            self.tree.column(col, width=width, stretch=stretch, anchor=tk.W)
        colors = {"pending": "#777777", "running": "#1a5fb4", "ok": "#1b7f3b", "failed": "#b42318", "other": "#9a6700"}
        for tag, color in colors.items():
            self.tree.tag_configure(tag, foreground=color)
        scroll = ttk.Scrollbar(frame, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.bind("<Double-1>", lambda e: self.open_selected())
        self.tree.bind("<Button-3>", self._show_context_menu)
        tabs.add(frame, text="Vidéos")

        self.context_menu = tk.Menu(self.root, tearoff=False)
        self.context_menu.add_command(label="Ouvrir le dossier de la vidéo", command=self.open_selected)
        self.context_menu.add_command(label="Voir sur la Wayback Machine", command=self.open_selected_wayback)
        self.context_menu.add_command(label="Copier l'ID", command=self.copy_selected_id)

        # Onglet journal
        log_frame = ttk.Frame(tabs)
        self.log_text = tk.Text(log_frame, wrap=tk.WORD, state=tk.DISABLED, font=("Consolas", 9),
                                background="#1e1e1e", foreground="#d4d4d4", insertbackground="#d4d4d4",
                                borderwidth=0, padx=8, pady=6)
        log_scroll = ttk.Scrollbar(log_frame, orient=tk.VERTICAL, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.log_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        log_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        tabs.add(log_frame, text="Journal")

    # ------------------------------------------------------------- actions

    def browse_dir(self) -> None:
        folder = filedialog.askdirectory(title="Dossier de destination", initialdir=self.dir_var.get() or None)
        if folder:
            self.dir_var.set(folder)
            self._load_existing_report()

    def start(self) -> None:
        if self.worker and self.worker.is_alive():
            return
        channel = self.channel_var.get().strip()
        try:
            parse_channel(channel)
        except ValueError as exc:
            messagebox.showwarning(APP_NAME, str(exc), parent=self.root)
            self.channel_entry.focus_set()
            return
        out = self.dir_var.get().strip()
        if not out:
            messagebox.showwarning(APP_NAME, "Choisissez un dossier de destination.", parent=self.root)
            return

        options = Options(
            channel=channel,
            output_dir=Path(out),
            only_this_channel=self.only_channel_var.get(),
            retry_failed=self.retry_var.get(),
            write_metadata=self.metadata_var.get(),
            thorough=self.thorough_var.get(),
        )
        self._save_settings()
        self.tree.delete(*self.tree.get_children())
        self.records.clear()
        self._update_counts()
        self.cancel.clear()
        self._log(f"--- {datetime.now():%d/%m/%Y %H:%M} ---")
        self._set_running(True)

        def work() -> None:
            try:
                summary = Recovery(options, QueueListener(self.queue), self.cancel).run()
                self.queue.put(("done", summary))
            except Exception as exc:  # noqa: BLE001 - toute erreur doit remonter à l'écran
                self.queue.put(("error", exc))

        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    def stop(self) -> None:
        if self.worker and self.worker.is_alive():
            self.cancel.set()
            self.stage_var.set("Arrêt en cours…")
            self.stop_btn.state(["disabled"])

    def organize_legacy(self) -> None:
        if self.worker and self.worker.is_alive():
            return
        folder = filedialog.askdirectory(title="Dossier créé par la version 1 (vidéos « ID - Titre.mp4 »)")
        if not folder:
            return
        from .organizer import organize_folder

        self.cancel.clear()
        self._set_running(True)
        listener = QueueListener(self.queue)

        def work() -> None:
            try:
                count = organize_folder(Path(folder), log=listener.log, cancel=self.cancel, stage=listener.stage)
                self.queue.put(("organized", count))
            except Cancelled:
                self.queue.put(("organized", None))
            except Exception as exc:  # noqa: BLE001
                self.queue.put(("error", exc))

        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    def open_output(self) -> None:
        path = Path(self.dir_var.get().strip())
        if path.is_dir():
            open_path(path)
        else:
            messagebox.showinfo(APP_NAME, "Ce dossier n'existe pas encore.", parent=self.root)

    def open_report(self) -> None:
        path = Path(self.dir_var.get().strip()) / REPORT_NAME
        if path.exists():
            open_path(path)
        else:
            messagebox.showinfo(APP_NAME, "Aucun rapport dans ce dossier pour l'instant.", parent=self.root)

    def _selected_record(self) -> VideoRecord | None:
        sel = self.tree.selection()
        return self.records.get(sel[0]) if sel else None

    def open_selected(self) -> None:
        rec = self._selected_record()
        if not rec:
            return
        folder = Path(self.dir_var.get().strip()) / rec.dossier if rec.dossier else None
        if folder and folder.is_dir():
            open_path(folder)
        else:
            self.open_selected_wayback()

    def open_selected_wayback(self) -> None:
        rec = self._selected_record()
        if rec:
            webbrowser.open(f"https://web.archive.org/web/*/https://www.youtube.com/watch?v={rec.video_id}")

    def copy_selected_id(self) -> None:
        rec = self._selected_record()
        if rec:
            self.root.clipboard_clear()
            self.root.clipboard_append(rec.video_id)

    def _show_context_menu(self, event: tk.Event) -> None:
        row = self.tree.identify_row(event.y)
        if row:
            self.tree.selection_set(row)
            self.context_menu.tk_popup(event.x_root, event.y_root)

    def _sort_by(self, column: str) -> None:
        items = [(self.tree.set(iid, column).lower(), iid) for iid in self.tree.get_children()]
        reverse = getattr(self, "_sort_state", None) == (column, False)
        items.sort(reverse=reverse)
        for index, (_, iid) in enumerate(items):
            self.tree.move(iid, "", index)
        self._sort_state = (column, reverse)

    # ------------------------------------------------------- mises à jour

    def check_updates(self, manual: bool) -> None:
        if not updater.is_frozen():
            if manual:
                messagebox.showinfo(
                    APP_NAME, "La mise à jour automatique concerne la version .exe.\n"
                              "Depuis les sources, mettez à jour avec « git pull ».", parent=self.root)
            return
        threading.Thread(target=lambda: self.queue.put(("update", updater.check_for_update(), manual)),
                         daemon=True).start()

    def _offer_update(self, info: updater.UpdateInfo | None, manual: bool) -> None:
        if info is None:
            if manual:
                messagebox.showinfo(APP_NAME, f"Vous avez la dernière version ({__version__}).", parent=self.root)
            return
        if self.worker and self.worker.is_alive():
            if manual:
                messagebox.showinfo(APP_NAME, f"La version {info.version} est disponible. Elle pourra être "
                                              "installée une fois le traitement en cours terminé.", parent=self.root)
            else:
                self._log(f"La version {info.version} est disponible (Aide → Rechercher les mises à jour).")
            return
        notes = info.notes[:600] + ("…" if len(info.notes) > 600 else "")
        if not messagebox.askyesno(
            "Mise à jour disponible",
            f"La version {info.version} est disponible (vous avez la {__version__}).\n\n"
            f"{notes}\n\nL'installer maintenant ? L'appli redémarrera toute seule.",
            parent=self.root,
        ):
            return
        exe = updater.current_exe()
        self._set_running(True)
        self.stop_btn.state(["disabled"])
        self.stage_var.set(f"Téléchargement de la version {info.version}…")

        def work() -> None:
            try:
                new = updater.download_update(info, exe.parent,
                                              progress=lambda f: self.queue.put(("dl", f, "Mise à jour")))
                self.queue.put(("update_ready", new, exe))
            except Exception as exc:  # noqa: BLE001
                self.queue.put(("update_failed", exc, info.page_url))

        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    def _install_update(self, new: Path, exe: Path) -> None:
        try:
            updater.install_update(new, exe)
            updater.restart(exe)
        except OSError as exc:
            self._update_failed(exc, f"https://github.com/{updater.REPO}/releases")
            return
        self._save_settings()
        self.root.destroy()

    def _update_failed(self, exc: Exception, page_url: str) -> None:
        self._set_running(False)
        self.stage_var.set("Prêt.")
        if messagebox.askyesno(APP_NAME, f"La mise à jour a échoué :\n{exc}\n\n"
                                         "Ouvrir la page de téléchargement ?", parent=self.root):
            webbrowser.open(page_url)

    def show_help(self) -> None:
        messagebox.showinfo("Comment ça marche ?", HELP_TEXT, parent=self.root)

    def show_about(self) -> None:
        messagebox.showinfo(
            "À propos",
            f"{APP_NAME} {__version__}\n\nUtilise les archives d'Internet Archive (web.archive.org) "
            f"et yt-dlp.\n\n{REPO_URL}",
            parent=self.root,
        )

    def on_close(self) -> None:
        if self.worker and self.worker.is_alive():
            if not messagebox.askyesno(APP_NAME, "Un traitement est en cours. Arrêter et quitter ?\n"
                                                 "Vous pourrez reprendre plus tard avec le même dossier.",
                                       parent=self.root):
                return
            self.cancel.set()
        self._save_settings()
        self.root.destroy()

    # ------------------------------------------------------------ helpers

    def _set_running(self, running: bool) -> None:
        normal, disabled = ["!disabled"], ["disabled"]
        for w in (self.start_btn, self.browse_btn, self.channel_entry, self.dir_entry, *self.option_widgets):
            w.state(disabled if running else normal)
        self.stop_btn.state(normal if running else disabled)
        if not running:
            self.progress.stop()
            self.progress.configure(mode="determinate")
            self.dl_var.set("")
            self.dl_progress["value"] = 0

    def _log(self, message: str) -> None:
        self.log_text.configure(state=tk.NORMAL)
        self.log_text.insert(tk.END, message + "\n")
        self.log_text.see(tk.END)
        self.log_text.configure(state=tk.DISABLED)

    def _show_record(self, rec: VideoRecord) -> None:
        self.records[rec.video_id] = rec
        label, tag = STATUS_DISPLAY.get(rec.statut, (rec.statut or "En attente", "pending"))
        values = (label, rec.date_publication, rec.titre or "—", rec.video_id)
        if self.tree.exists(rec.video_id):
            self.tree.item(rec.video_id, values=values, tags=(tag,))
        else:
            self.tree.insert("", tk.END, iid=rec.video_id, values=values, tags=(tag,))
        if rec.statut == RUNNING:
            self.tree.see(rec.video_id)

    def _update_counts(self) -> None:
        statuses = [r.statut for r in self.records.values()]
        if not statuses:
            self.counts_var.set("")
            return
        self.counts_var.set(
            f"{len(statuses)} trouvée(s) · {statuses.count(OK)} récupérée(s) · "
            f"{statuses.count(FAILED)} introuvable(s) · {statuses.count(OTHER_CHANNEL)} d'autres chaînes"
        )

    def _load_existing_report(self) -> None:
        if self.worker and self.worker.is_alive():
            return
        folder = Path(self.dir_var.get().strip())
        self.tree.delete(*self.tree.get_children())
        self.records.clear()
        if (folder / REPORT_NAME).exists():
            for rec in Report(folder).records.values():
                self._show_record(rec)
        self._update_counts()

    def _poll_queue(self) -> None:
        try:
            for _ in range(500):
                msg = self.queue.get_nowait()
                self._handle(msg)
        except queue.Empty:
            pass
        self.root.after(100, self._poll_queue)

    def _handle(self, msg: tuple) -> None:
        kind = msg[0]
        if kind == "log":
            self._log(msg[1])
        elif kind == "stage":
            _, title, done, total = msg
            if total:
                self.progress.stop()
                self.progress.configure(mode="determinate", maximum=total, value=done)
                self.stage_var.set(f"{title} — {done}/{total}")
            else:
                self.progress.configure(mode="indeterminate")
                self.progress.start(12)
                self.stage_var.set(f"{title}…")
        elif kind == "video":
            self._show_record(msg[1])
            self._update_counts()
        elif kind == "dl":
            _, fraction, text = msg
            self.dl_var.set(text)
            self.dl_progress["value"] = (fraction or 0) * 100
        elif kind == "done":
            summary = msg[1]
            self._set_running(False)
            if summary.cancelled:
                self.stage_var.set("Arrêté — relancez pour reprendre.")
            else:
                self.stage_var.set("Terminé.")
                self._log(f"Terminé : {summary.ok} vidéo(s) récupérée(s) sur {summary.found}.")
                if summary.found:
                    messagebox.showinfo(
                        APP_NAME,
                        f"{summary.found} vidéo(s) trouvée(s) dans les archives.\n\n"
                        f"Récupérées : {summary.ok}\nIntrouvables : {summary.failed}\n"
                        f"D'autres chaînes (écartées) : {summary.other_channel}",
                        parent=self.root,
                    )
        elif kind == "organized":
            self._set_running(False)
            count = msg[1]
            self.stage_var.set("Rangement arrêté." if count is None else f"Rangement terminé : {count} vidéo(s).")
        elif kind == "update":
            self._offer_update(msg[1], msg[2])
        elif kind == "update_ready":
            self._install_update(msg[1], msg[2])
        elif kind == "update_failed":
            self._update_failed(msg[1], msg[2])
        elif kind == "error":
            self._set_running(False)
            self.stage_var.set("Erreur.")
            self._log(f"ERREUR : {msg[1]!r}")
            messagebox.showerror(APP_NAME, f"Une erreur est survenue :\n{msg[1]}", parent=self.root)

    def _load_settings(self) -> None:
        try:
            data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        self.channel_var.set(data.get("channel", ""))
        if data.get("output_dir"):
            self.dir_var.set(data["output_dir"])
        self.only_channel_var.set(data.get("only_this_channel", True))
        self.metadata_var.set(data.get("write_metadata", True))
        self._load_existing_report()

    def _save_settings(self) -> None:
        data = {
            "channel": self.channel_var.get().strip(),
            "output_dir": self.dir_var.get().strip(),
            "only_this_channel": self.only_channel_var.get(),
            "write_metadata": self.metadata_var.get(),
        }
        try:
            SETTINGS_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError:
            pass


def main() -> None:
    if sys.platform.startswith("win"):
        try:  # texte net sur les écrans à haute résolution
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
