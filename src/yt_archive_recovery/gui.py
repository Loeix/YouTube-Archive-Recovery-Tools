"""Interface graphique (Tkinter + thème « Sun Valley » façon Windows 11).

Le travail tourne dans des threads séparés et communique avec la fenêtre par
une file de messages : Tkinter n'est jamais appelé depuis ces threads."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
import webbrowser
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import APP_NAME, __version__, updater
from .pipeline import PENDING, RUNNING, Options, Recovery
from .report import FAILED, OK, OTHER_CHANNEL, REPORT_NAME, Report, VideoRecord
from .wayback import Cancelled, parse_channel

try:
    import sv_ttk
except ImportError:  # l'appli reste utilisable avec le thème de base
    sv_ttk = None

SETTINGS_PATH = Path.home() / ".yt-archive-recovery.json"
REPO_URL = "https://github.com/Loeix/YouTube-Archive-Recovery-Tools"

# statut → (libellé, tag de couleur)
STATUS_DISPLAY = {
    PENDING: ("•  En attente", "pending"),
    RUNNING: ("⟳  En cours…", "running"),
    OK: ("✔  Récupérée", "ok"),
    FAILED: ("✖  Introuvable", "failed"),
    OTHER_CHANNEL: ("↷  Autre chaîne", "other"),
}
FILTERS = {
    "Toutes les vidéos": None,
    "Récupérées": {OK},
    "Introuvables": {FAILED},
    "En attente / en cours": {PENDING, RUNNING, ""},
    "Autres chaînes": {OTHER_CHANNEL},
}
PALETTE = {
    "light": {"ok": "#1a7f37", "failed": "#c62828", "other": "#9a6700", "running": "#0b63c5",
              "pending": "#6e7781", "muted": "#5f6b76", "log_bg": "#f6f8fa", "log_fg": "#1f2328"},
    "dark": {"ok": "#3fb950", "failed": "#f85149", "other": "#d29922", "running": "#58a6ff",
             "pending": "#8b949e", "muted": "#9aa4ae", "log_bg": "#161b22", "log_fg": "#d0d7de"},
}

HELP_TEXT = """\
1. Indiquez la chaîne : son URL, son @handle ou son identifiant (UC…).
   Les anciennes adresses /user/… et /c/… fonctionnent aussi.

2. Choisissez un dossier de destination puis cliquez sur « Démarrer ».

L'appli cherche toutes les captures de la chaîne sur la Wayback Machine
(pages de la chaîne, onglet Vidéos, playlist des mises en ligne, flux RSS,
ancienne API, version mobile…) et en extrait les vidéos. Elle cherche aussi
les copies déposées par des internautes sur archive.org.

Chaque vidéo est d'abord vérifiée en une seule requête : seules celles dont
le fichier a été archivé sont téléchargées. Plusieurs vidéos sont traitées
en même temps, et l'appli ralentit d'elle-même si Archive.org sature.

Chaque vidéo récupérée est rangée dans son propre dossier avec sa
miniature, sa description (.txt) et ses informations (.info.json).

Vous pouvez arrêter à tout moment : en relançant avec le même dossier,
l'appli reprend là où elle s'était arrêtée. Le fichier rapport.csv
récapitule le résultat pour chaque vidéo."""


def open_path(path: Path) -> None:
    if sys.platform.startswith("win"):
        os.startfile(path)  # noqa: S606 - ouverture volontaire dans l'explorateur
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def _font_family() -> str:
    return "Segoe UI" if sys.platform.startswith("win") else "TkDefaultFont"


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

    def download_progress(self, video_id: str, fraction: float | None, text: str) -> None:
        self.q.put(("dl", video_id, fraction, text))


class StatCard(ttk.Frame):
    """Petit encadré « nombre + libellé »."""

    def __init__(self, master, label: str, tag: str):
        super().__init__(master, style="Card.TFrame", padding=(14, 8))
        self.tag = tag
        self.value = ttk.Label(self, text="0", style=f"Stat.{tag}.TLabel")
        self.value.pack(anchor=tk.W)
        self.caption = ttk.Label(self, text=label, style="StatCaption.TLabel")
        self.caption.pack(anchor=tk.W)

    def recolor(self, colors: dict) -> None:
        # Le thème Sun Valley ignore la couleur des styles dérivés : on la donne au widget
        self.value.configure(foreground=colors.get(self.tag, ""))
        self.caption.configure(foreground=colors["muted"])

    def set(self, n: int) -> None:
        self.value.configure(text=f"{n:,}".replace(",", " "))


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.queue: queue.Queue = queue.Queue()
        self.cancel = threading.Event()
        self.worker: threading.Thread | None = None
        self.records: dict[str, VideoRecord] = {}
        self.downloads: dict[str, tuple[float | None, str]] = {}
        self.theme = "light"
        self._counts_dirty = False
        self._stage = ("", 0, 0)
        self._stage_started = (None, 0.0, 0)
        self._sort_state: tuple[str, bool] | None = None
        self.muted_labels: list[ttk.Label] = []

        root.title(APP_NAME)
        self.scale = max(1.0, root.winfo_fpixels("1i") / 96)  # mise à l'échelle Windows (125 %, 150 %…)
        width = min(int(1080 * self.scale), root.winfo_screenwidth() - 40)
        height = min(int(800 * self.scale), root.winfo_screenheight() - 80)
        root.geometry(f"{width}x{height}")
        root.minsize(int(860 * self.scale), int(600 * self.scale))
        root.protocol("WM_DELETE_WINDOW", self.on_close)

        settings = self._read_settings()
        self._apply_theme(settings.get("theme", "light"), initial=True)
        self._build_menu()
        self._build_header()
        self._build_form()
        self._build_stats()
        self._build_progress()
        self._build_tabs()
        self._load_settings(settings)
        self._set_running(False)
        self.root.after(100, self._poll_queue)

        updater.cleanup_previous_update()
        if updater.is_frozen():
            self.root.after(1500, lambda: self.check_updates(manual=False))

    # ------------------------------------------------------------------ thème

    def _apply_theme(self, theme: str, initial: bool = False) -> None:
        self.theme = theme if theme in PALETTE else "light"
        style = ttk.Style(self.root)
        if sv_ttk is not None:
            sv_ttk.set_theme(self.theme)
        elif initial:
            for name in ("vista", "clam"):
                if name in style.theme_names():
                    style.theme_use(name)
                    break
        colors = PALETTE[self.theme]
        family = _font_family()
        style.configure("Title.TLabel", font=(family, 20, "bold"))
        style.configure("Sub.TLabel", foreground=colors["muted"])
        style.configure("Hint.TLabel", foreground=colors["muted"], font=(family, 9))
        style.configure("Stage.TLabel", font=(family, 10, "bold"))
        style.configure("StatCaption.TLabel", foreground=colors["muted"], font=(family, 9))
        for tag in ("ok", "failed", "other", "running", "pending"):
            style.configure(f"Stat.{tag}.TLabel", foreground=colors[tag], font=(family, 20, "bold"))
        style.configure("Stat.total.TLabel", font=(family, 20, "bold"))
        style.configure("Treeview", rowheight=int(28 * self.scale))
        if sv_ttk is None:
            style.configure("Card.TFrame", relief="groove", borderwidth=1)
            style.configure("Accent.TButton", font=(family, 10, "bold"), padding=(16, 6))
        if hasattr(self, "log_text"):
            self._color_widgets()
        self._dark_title_bar()

    def _color_widgets(self) -> None:
        colors = PALETTE[self.theme]
        for card in getattr(self, "cards", {}).values():
            card.recolor(colors)
        for label in self.muted_labels:
            label.configure(foreground=colors["muted"])
        for tag in ("ok", "failed", "other", "running", "pending"):
            self.tree.tag_configure(tag, foreground=colors[tag])
        self.log_text.configure(background=colors["log_bg"], foreground=colors["log_fg"],
                                insertbackground=colors["log_fg"])
        for tag in ("ok", "failed", "other"):
            self.log_text.tag_configure(tag, foreground=colors[tag])
        self.log_text.tag_configure("muted", foreground=colors["muted"])

    def _dark_title_bar(self) -> None:
        """Barre de titre sombre sous Windows 10/11 quand le thème est sombre."""
        if not sys.platform.startswith("win"):
            return
        try:
            import ctypes
            self.root.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id())
            value = ctypes.c_int(1 if self.theme == "dark" else 0)
            for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (selon la version de Windows)
                if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(value),
                                                              ctypes.sizeof(value)) == 0:
                    break
        except (AttributeError, OSError):
            pass

    def toggle_theme(self) -> None:
        self._apply_theme("dark" if self.theme == "light" else "light")
        self.theme_btn.configure(text=self._theme_icon())

    def _theme_icon(self) -> str:
        return "☀  Clair" if self.theme == "dark" else "☾  Sombre"

    # ------------------------------------------------------------------ construction

    def _muted(self, label: ttk.Label) -> ttk.Label:
        self.muted_labels.append(label)
        return label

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

        view_menu = tk.Menu(menubar, tearoff=False)
        view_menu.add_command(label="Thème clair / sombre", command=self.toggle_theme)
        menubar.add_cascade(label="Affichage", menu=view_menu)

        help_menu = tk.Menu(menubar, tearoff=False)
        help_menu.add_command(label="Comment ça marche ?", command=self.show_help)
        help_menu.add_command(label="Rechercher les mises à jour", command=lambda: self.check_updates(manual=True))
        help_menu.add_command(label="Page du projet", command=lambda: webbrowser.open(REPO_URL))
        help_menu.add_command(label="À propos", command=self.show_about)
        menubar.add_cascade(label="Aide", menu=help_menu)
        self.root.config(menu=menubar)

    def _build_header(self) -> None:
        head = ttk.Frame(self.root, padding=(20, 16, 20, 4))
        head.pack(fill=tk.X)
        text = ttk.Frame(head)
        text.pack(side=tk.LEFT)
        ttk.Label(text, text="YouTube Archive Recovery", style="Title.TLabel").pack(anchor=tk.W)
        subtitle = "Retrouvez les vidéos d'une chaîne YouTube disparue grâce à Internet Archive."
        self._muted(ttk.Label(text, text=subtitle, style="Sub.TLabel")).pack(anchor=tk.W)
        self.theme_btn = ttk.Button(head, text=self._theme_icon(), command=self.toggle_theme)
        self.theme_btn.pack(side=tk.RIGHT, anchor=tk.N)

    def _build_form(self) -> None:
        card = ttk.Frame(self.root, style="Card.TFrame", padding=(16, 12))
        card.pack(fill=tk.X, padx=20, pady=(10, 6))
        card.columnconfigure(1, weight=1)

        ttk.Label(card, text="Chaîne").grid(row=0, column=0, sticky=tk.W, padx=(0, 12), pady=(0, 2))
        self.channel_var = tk.StringVar()
        self.channel_entry = ttk.Entry(card, textvariable=self.channel_var)
        self.channel_entry.grid(row=0, column=1, columnspan=2, sticky=tk.EW, pady=(0, 2))
        self.channel_entry.bind("<Return>", lambda e: self.start())
        self._muted(ttk.Label(card, text="https://www.youtube.com/@nom  ·  @nom  ·  youtube.com/user/nom  ·  UC…",
                              style="Hint.TLabel")).grid(row=1, column=1, sticky=tk.W, pady=(0, 8))

        ttk.Label(card, text="Destination").grid(row=2, column=0, sticky=tk.W, padx=(0, 12))
        self.dir_var = tk.StringVar(value=str(Path.home() / "Videos" / "YouTube Archive"))
        self.dir_entry = ttk.Entry(card, textvariable=self.dir_var)
        self.dir_entry.grid(row=2, column=1, sticky=tk.EW)
        self.browse_btn = ttk.Button(card, text="Parcourir…", command=self.browse_dir)
        self.browse_btn.grid(row=2, column=2, padx=(8, 0))

        opts = ttk.Frame(card)
        opts.grid(row=3, column=0, columnspan=3, sticky=tk.EW, pady=(12, 0))
        self.only_channel_var = tk.BooleanVar(value=True)
        self.metadata_var = tk.BooleanVar(value=True)
        self.archive_org_var = tk.BooleanVar(value=True)
        self.retry_var = tk.BooleanVar(value=False)
        self.thorough_var = tk.BooleanVar(value=False)
        self.workers_var = tk.IntVar(value=3)
        checks = [
            ("Écarter les vidéos d'autres chaînes", self.only_channel_var),
            ("Miniature et description", self.metadata_var),
            ("Chercher aussi les copies archive.org", self.archive_org_var),
            ("Retenter les introuvables", self.retry_var),
            ("Exploration approfondie (plus lent)", self.thorough_var),
        ]
        self.option_widgets: list[ttk.Widget] = []
        for i, (text, var) in enumerate(checks):
            w = ttk.Checkbutton(opts, text=text, variable=var)
            w.grid(row=i // 3, column=i % 3, sticky=tk.W, padx=(0, 22), pady=2)
            self.option_widgets.append(w)
        par = ttk.Frame(opts)
        par.grid(row=1, column=2, sticky=tk.W, pady=2)
        ttk.Label(par, text="Vidéos en parallèle").pack(side=tk.LEFT, padx=(0, 8))
        spin = ttk.Spinbox(par, from_=1, to=8, width=4, textvariable=self.workers_var, state="readonly")
        spin.pack(side=tk.LEFT)
        self.option_widgets.append(spin)

        buttons = ttk.Frame(card)
        buttons.grid(row=4, column=0, columnspan=3, sticky=tk.EW, pady=(14, 0))
        self.start_btn = ttk.Button(buttons, text="▶  Démarrer", style="Accent.TButton", command=self.start, width=16)
        self.start_btn.pack(side=tk.LEFT)
        self.stop_btn = ttk.Button(buttons, text="■  Arrêter", command=self.stop, width=12)
        self.stop_btn.pack(side=tk.LEFT, padx=(8, 0))
        ttk.Button(buttons, text="Ouvrir le rapport", command=self.open_report).pack(side=tk.RIGHT)
        ttk.Button(buttons, text="Ouvrir le dossier", command=self.open_output).pack(side=tk.RIGHT, padx=(0, 8))

    def _build_stats(self) -> None:
        row = ttk.Frame(self.root)
        row.pack(fill=tk.X, padx=20, pady=(6, 0))
        self.cards = {
            "total": StatCard(row, "vidéos trouvées", "total"),
            "ok": StatCard(row, "récupérées", "ok"),
            "failed": StatCard(row, "introuvables", "failed"),
            "other": StatCard(row, "d'autres chaînes", "other"),
            "pending": StatCard(row, "à traiter", "running"),
        }
        for i, card in enumerate(self.cards.values()):
            row.columnconfigure(i, weight=1, uniform="cards")
            card.grid(row=0, column=i, sticky=tk.NSEW, padx=(0 if i == 0 else 8, 0))

    def _build_progress(self) -> None:
        box = ttk.Frame(self.root, padding=(20, 12, 20, 0))
        box.pack(fill=tk.X)
        box.columnconfigure(0, weight=1)
        self.stage_var = tk.StringVar(value="Prêt.")
        ttk.Label(box, textvariable=self.stage_var, style="Stage.TLabel").grid(row=0, column=0, sticky=tk.W)
        self.eta_var = tk.StringVar()
        self._muted(ttk.Label(box, textvariable=self.eta_var, style="Sub.TLabel")).grid(row=0, column=1, sticky=tk.E)
        self.progress = ttk.Progressbar(box, mode="determinate")
        self.progress.grid(row=1, column=0, columnspan=2, sticky=tk.EW, pady=(6, 4))
        self.dl_var = tk.StringVar()
        dl_label = self._muted(ttk.Label(box, textvariable=self.dl_var, style="Hint.TLabel"))
        dl_label.grid(row=2, column=0, columnspan=2, sticky=tk.W)

    def _build_tabs(self) -> None:
        tabs = ttk.Notebook(self.root)
        tabs.pack(fill=tk.BOTH, expand=True, padx=20, pady=(8, 16))

        # Onglet vidéos : barre de filtre + liste
        frame = ttk.Frame(tabs, padding=(0, 8, 0, 0))
        bar = ttk.Frame(frame)
        bar.pack(fill=tk.X, pady=(0, 8))
        ttk.Label(bar, text="Rechercher").pack(side=tk.LEFT, padx=(0, 8))
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *a: self._refill_tree())
        ttk.Entry(bar, textvariable=self.search_var, width=34).pack(side=tk.LEFT)
        self.filter_var = tk.StringVar(value=next(iter(FILTERS)))
        combo = ttk.Combobox(bar, textvariable=self.filter_var, values=list(FILTERS), state="readonly", width=24)
        combo.pack(side=tk.LEFT, padx=(8, 0))
        combo.bind("<<ComboboxSelected>>", lambda e: self._refill_tree())
        self.shown_var = tk.StringVar()
        self._muted(ttk.Label(bar, textvariable=self.shown_var, style="Hint.TLabel")).pack(side=tk.RIGHT)

        table = ttk.Frame(frame)
        table.pack(fill=tk.BOTH, expand=True)
        columns = ("statut", "date", "titre", "source", "id")
        self.tree = ttk.Treeview(table, columns=columns, show="headings", selectmode="browse")
        for col, text, width, stretch in (
            ("statut", "Statut", 150, False), ("date", "Publiée le", 100, False),
            ("titre", "Titre", 420, True), ("source", "Source", 100, False), ("id", "ID", 120, False),
        ):
            self.tree.heading(col, text=text, anchor=tk.W, command=lambda c=col: self._sort_by(c))
            self.tree.column(col, width=int(width * self.scale), stretch=stretch, anchor=tk.W)
        scroll = ttk.Scrollbar(table, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.bind("<Double-1>", lambda e: self.open_selected())
        self.tree.bind("<Button-3>", self._show_context_menu)
        tabs.add(frame, text="  Vidéos  ")

        self.context_menu = tk.Menu(self.root, tearoff=False)
        self.context_menu.add_command(label="Ouvrir le dossier de la vidéo", command=self.open_selected)
        self.context_menu.add_command(label="Voir sur la Wayback Machine", command=self.open_selected_wayback)
        self.context_menu.add_command(label="Chercher sur archive.org", command=self.open_selected_archive_org)
        self.context_menu.add_command(label="Copier l'ID", command=self.copy_selected_id)

        # Onglet journal
        log_frame = ttk.Frame(tabs, padding=(0, 8, 0, 0))
        mono = ("Cascadia Mono", 9) if sys.platform.startswith("win") else ("TkFixedFont", 9)
        self.log_text = tk.Text(log_frame, wrap=tk.WORD, state=tk.DISABLED, font=mono,
                                borderwidth=0, highlightthickness=0, padx=10, pady=8)
        log_scroll = ttk.Scrollbar(log_frame, orient=tk.VERTICAL, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.log_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        log_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        tabs.add(log_frame, text="  Journal  ")
        self._color_widgets()

    # ------------------------------------------------------------- actions

    def browse_dir(self) -> None:
        folder = filedialog.askdirectory(title="Dossier de destination", initialdir=self.dir_var.get() or None)
        if folder:
            self.dir_var.set(folder)
            self._load_existing_report()

    def _options(self) -> Options | None:
        channel = self.channel_var.get().strip()
        try:
            parse_channel(channel)
        except ValueError as exc:
            messagebox.showwarning(APP_NAME, str(exc), parent=self.root)
            self.channel_entry.focus_set()
            return None
        out = self.dir_var.get().strip()
        if not out:
            messagebox.showwarning(APP_NAME, "Choisissez un dossier de destination.", parent=self.root)
            return None
        return Options(
            channel=channel,
            output_dir=Path(out),
            only_this_channel=self.only_channel_var.get(),
            retry_failed=self.retry_var.get(),
            write_metadata=self.metadata_var.get(),
            thorough=self.thorough_var.get(),
            workers=self.workers_var.get(),
            use_archive_org=self.archive_org_var.get(),
        )

    def start(self) -> None:
        if self.worker and self.worker.is_alive():
            return
        options = self._options()
        if options is None:
            return
        self._save_settings()
        self.records.clear()
        self.downloads.clear()
        self.tree.delete(*self.tree.get_children())
        self._update_counts()
        self.cancel.clear()
        self._log(f"─── {datetime.now():%d/%m/%Y %H:%M} ───", "muted")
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
            self.stage_var.set("Arrêt en cours… (fin des téléchargements en cours)")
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

    def open_selected_archive_org(self) -> None:
        rec = self._selected_record()
        if rec:
            webbrowser.open(f"https://archive.org/search?query={rec.video_id}")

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
        reverse = self._sort_state == (column, False)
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
                                              progress=lambda f: self.queue.put(("update_dl", f)))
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
            f"{APP_NAME} {__version__}\n\nUtilise les archives d'Internet Archive (web.archive.org, "
            f"archive.org) et yt-dlp.\n\n{REPO_URL}",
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
            if isinstance(w, ttk.Spinbox) and not running:
                w.state(["readonly"])
        self.stop_btn.state(normal if running else disabled)
        if not running:
            self.progress.stop()
            self.progress.configure(mode="determinate")
            self.dl_var.set("")
            self.eta_var.set("")
            self.downloads.clear()

    def _log(self, message: str, tag: str | None = None) -> None:
        if tag is None:
            tag = {"✔": "ok", "✖": "failed", "↷": "other"}.get(message[:1])
        at_end = self.log_text.yview()[1] > 0.98
        self.log_text.configure(state=tk.NORMAL)
        self.log_text.insert(tk.END, message + "\n", (tag,) if tag else ())
        if int(self.log_text.index("end-1c").split(".")[0]) > 20000:
            self.log_text.delete("1.0", "2000.0")
        if at_end:
            self.log_text.see(tk.END)
        self.log_text.configure(state=tk.DISABLED)

    def _matches(self, rec: VideoRecord) -> bool:
        wanted = FILTERS.get(self.filter_var.get())
        if wanted is not None and rec.statut not in wanted:
            return False
        needle = self.search_var.get().strip().casefold()
        return not needle or needle in rec.titre.casefold() or needle in rec.video_id.casefold()

    def _row(self, rec: VideoRecord) -> tuple[tuple, str]:
        label, tag = STATUS_DISPLAY.get(rec.statut, STATUS_DISPLAY[PENDING])
        if rec.statut == RUNNING and rec.video_id in self.downloads:
            fraction, _ = self.downloads[rec.video_id]
            label = f"⬇  {fraction * 100:.0f} %" if fraction is not None else "⬇  Téléchargement"
        elif rec.statut == PENDING and rec.detail == "reportée":
            label = "⏸  Reportée"
        source = {"wayback": "Wayback", "archive.org": "archive.org"}.get(rec.source, "")
        return (label, rec.date_publication, rec.titre or "—", source, rec.video_id), tag

    def _show_record(self, rec: VideoRecord) -> None:
        self.records[rec.video_id] = rec
        exists = self.tree.exists(rec.video_id)
        if not self._matches(rec):
            if exists:
                self.tree.delete(rec.video_id)
            return
        values, tag = self._row(rec)
        if exists:
            self.tree.item(rec.video_id, values=values, tags=(tag,))
        else:
            self.tree.insert("", tk.END, iid=rec.video_id, values=values, tags=(tag,))

    def _refill_tree(self) -> None:
        self.tree.delete(*self.tree.get_children())
        for rec in self.records.values():
            if self._matches(rec):
                values, tag = self._row(rec)
                self.tree.insert("", tk.END, iid=rec.video_id, values=values, tags=(tag,))
        self._update_counts()

    def _update_counts(self) -> None:
        self._counts_dirty = False
        statuses = [r.statut for r in self.records.values()]
        ok, failed, other = statuses.count(OK), statuses.count(FAILED), statuses.count(OTHER_CHANNEL)
        self.cards["total"].set(len(statuses))
        self.cards["ok"].set(ok)
        self.cards["failed"].set(failed)
        self.cards["other"].set(other)
        self.cards["pending"].set(len(statuses) - ok - failed - other)
        shown = len(self.tree.get_children())
        self.shown_var.set(f"{shown} affichée(s)" if shown != len(statuses) else "")

    def _update_downloads(self) -> None:
        active = [(vid, f, t) for vid, (f, t) in self.downloads.items() if t]
        if not active:
            self.dl_var.set("")
            return
        parts = [f"{vid} : {t}" for vid, _, t in active[:3]]
        more = f"  (+{len(active) - 3})" if len(active) > 3 else ""
        self.dl_var.set("⬇  " + "   ·   ".join(parts) + more)

    def _set_stage(self, title: str, done: int, total: int) -> None:
        if total:
            self.progress.stop()
            self.progress.configure(mode="determinate", maximum=total, value=done)
            self.stage_var.set(f"{title}  —  {done:,} / {total:,}".replace(",", " "))
            started_title, started_at, started_done = self._stage_started
            if started_title != title:
                self._stage_started = (title, time.monotonic(), done)
                self.eta_var.set("")
            elif done > started_done:
                elapsed = time.monotonic() - started_at
                remaining = elapsed / (done - started_done) * (total - done)
                self.eta_var.set(f"{done * 100 // total} %  ·  reste ≈ {_duration(remaining)}" if done < total else "")
        else:
            self._stage_started = (None, 0.0, 0)
            self.eta_var.set("")
            if str(self.progress.cget("mode")) != "indeterminate":
                self.progress.configure(mode="indeterminate")
                self.progress.start(12)
            self.stage_var.set(f"{title}…")

    def _load_existing_report(self) -> None:
        if self.worker and self.worker.is_alive():
            return
        folder = Path(self.dir_var.get().strip())
        self.records.clear()
        if (folder / REPORT_NAME).exists():
            for rec in Report(folder).records.values():
                self.records[rec.video_id] = rec
        self._refill_tree()

    def _poll_queue(self) -> None:
        downloads_changed = False
        last_stage = None
        try:
            for _ in range(2000):
                msg = self.queue.get_nowait()
                if msg[0] == "dl":
                    _, vid, fraction, text = msg
                    if text:
                        self.downloads[vid] = (fraction, text)
                    else:
                        self.downloads.pop(vid, None)
                    rec = self.records.get(vid)
                    if rec and rec.statut == RUNNING:
                        self._show_record(rec)
                    downloads_changed = True
                elif msg[0] == "stage":
                    last_stage = msg[1:]  # seul le dernier état compte
                else:
                    if msg[0] in ("done", "error", "organized") and last_stage is not None:
                        self._set_stage(*last_stage)
                        last_stage = None
                    self._handle(msg)
        except queue.Empty:
            pass
        if last_stage is not None:
            self._set_stage(*last_stage)
        if downloads_changed:
            self._update_downloads()
        if self._counts_dirty:
            self._update_counts()
        self.root.after(120, self._poll_queue)

    def _handle(self, msg: tuple) -> None:
        kind = msg[0]
        if kind == "log":
            self._log(msg[1])
        elif kind == "video":
            self._show_record(msg[1])
            self._counts_dirty = True
        elif kind == "done":
            summary = msg[1]
            self._set_running(False)
            self._update_counts()
            if summary.cancelled:
                self.stage_var.set("Arrêté — relancez avec le même dossier pour reprendre.")
                return
            self.stage_var.set("Terminé ✔")
            self.progress.configure(value=self.progress.cget("maximum"))
            self._log(f"Terminé : {summary.ok} vidéo(s) récupérée(s) sur {summary.found}.", "ok")
            if summary.found:
                extra = (f"\n\n{summary.postponed} vidéo(s) reportée(s) car Archive.org saturait : "
                         "relancez plus tard pour les retenter.") if summary.postponed else ""
                messagebox.showinfo(
                    APP_NAME,
                    f"{summary.found} vidéo(s) trouvée(s) dans les archives.\n\n"
                    f"Récupérées : {summary.ok}  (dont {summary.from_archive_org} via archive.org)\n"
                    f"Introuvables : {summary.failed}\n"
                    f"D'autres chaînes (écartées) : {summary.other_channel}{extra}",
                    parent=self.root,
                )
        elif kind == "organized":
            self._set_running(False)
            count = msg[1]
            self.stage_var.set("Rangement arrêté." if count is None else f"Rangement terminé : {count} vidéo(s).")
        elif kind == "update":
            self._offer_update(msg[1], msg[2])
        elif kind == "update_dl":
            self.progress.configure(mode="determinate", maximum=1, value=msg[1] or 0)
        elif kind == "update_ready":
            self._install_update(msg[1], msg[2])
        elif kind == "update_failed":
            self._update_failed(msg[1], msg[2])
        elif kind == "error":
            self._set_running(False)
            self.stage_var.set("Erreur.")
            self._log(f"ERREUR : {msg[1]!r}", "failed")
            messagebox.showerror(APP_NAME, f"Une erreur est survenue :\n{msg[1]}", parent=self.root)

    # ------------------------------------------------------------ réglages

    @staticmethod
    def _read_settings() -> dict:
        try:
            data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _load_settings(self, data: dict) -> None:
        self.channel_var.set(data.get("channel", ""))
        if data.get("output_dir"):
            self.dir_var.set(data["output_dir"])
        self.only_channel_var.set(data.get("only_this_channel", True))
        self.metadata_var.set(data.get("write_metadata", True))
        self.archive_org_var.set(data.get("use_archive_org", True))
        try:
            self.workers_var.set(max(1, min(8, int(data.get("workers", 3)))))
        except (TypeError, ValueError):
            pass
        self._load_existing_report()

    def _save_settings(self) -> None:
        data = {
            "channel": self.channel_var.get().strip(),
            "output_dir": self.dir_var.get().strip(),
            "only_this_channel": self.only_channel_var.get(),
            "write_metadata": self.metadata_var.get(),
            "use_archive_org": self.archive_org_var.get(),
            "workers": self.workers_var.get(),
            "theme": self.theme,
        }
        try:
            SETTINGS_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError:
            pass


def _duration(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds} s"
    if seconds < 3600:
        return f"{seconds // 60} min"
    return f"{seconds // 3600} h {seconds % 3600 // 60:02d}"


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
