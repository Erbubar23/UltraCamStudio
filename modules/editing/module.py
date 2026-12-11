"""
UltraCam Studio - Módulo Edición: recortar el inicio y el final de un clip sin perder calidad.

En el cajón, las tomas recientes de la carpeta de grabaciones (cada una con «Recortar») y
«Abrir otro video…» para cualquier archivo. El recorte se hace en modules/editing/ui/trim_dialog.py
y se guarda al lado del original como «<nombre>_recorte.mp4».
"""

import datetime
import os

import customtkinter as ctk
from tkinter import filedialog

from app.module import Module, ModuleSpec
from modules.editing.ui.trim_dialog import TrimDialog
from presentation.strings import t
from presentation.theme import C, ICON

RECENT_MAX = 10
VIDEO_TYPES = (("Video", "*.mp4 *.m4v *.mov *.mkv"), ("*", "*.*"))


class EditingModule(Module):
    scrollable = False          # la lista ya se desplaza sola

    def __init__(self, app):
        super().__init__(app, ModuleSpec("editing", t("mod.editing"), ICON["cut"], order=25))
        self.list_box = None
        self.dialog = None

    def build_panel(self, parent):
        app = self.app
        parent.grid_columnconfigure(0, weight=1)
        parent.grid_rowconfigure(2, weight=1)
        head = ctk.CTkFrame(parent, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew")
        app._section_label(head, t("edit.title")).pack(side="left")
        app._ghost_button(head, t("edit.open_other"), self.pick_file, height=28).pack(side="right")
        ctk.CTkLabel(parent, text=t("edit.intro"), font=app.F(12), text_color=C["faint"], anchor="w",
                     justify="left", wraplength=330).grid(row=1, column=0, sticky="new", pady=(4, 8))
        self.list_box = ctk.CTkScrollableFrame(parent, fg_color="transparent", scrollbar_button_color=C["raised"])
        self.list_box.grid(row=2, column=0, sticky="nsew")
        self.list_box.grid_columnconfigure(0, weight=1)
        self.refresh()

    def on_show(self):
        self.refresh()

    def _recent(self):
        d = self.app.record_dir_var.get()
        found = []
        try:
            for fn in os.listdir(d):
                if fn.lower().endswith(".mp4") and not fn.startswith("temp_"):
                    p = os.path.join(d, fn)
                    found.append((os.path.getmtime(p), p))
        except OSError:
            pass
        found.sort(reverse=True)
        return found[:RECENT_MAX]

    def refresh(self):
        box = self.list_box
        if box is None or not self.app._alive(box):
            return
        for w in box.winfo_children():
            w.destroy()
        files = self._recent()
        if not files:
            ctk.CTkLabel(box, text=t("edit.empty"), font=self.app.F(12), text_color=C["faint"], anchor="w",
                         justify="left", wraplength=320).grid(row=0, column=0, sticky="ew", padx=4, pady=6)
            return
        F, today = self.app.F, datetime.date.today()
        for i, (mt, p) in enumerate(files):
            row = ctk.CTkFrame(box, fg_color=C["rail"], corner_radius=9, border_width=1, border_color="#25252A")
            row.grid(row=i, column=0, sticky="ew", pady=3)
            row.grid_columnconfigure(0, weight=1)
            ctk.CTkLabel(row, text=os.path.basename(p), font=F(12), text_color=C["text"], anchor="w", justify="left",
                         wraplength=250).grid(row=0, column=0, sticky="ew", padx=(12, 6), pady=(8, 0))
            dt = datetime.datetime.fromtimestamp(mt)
            when = (t("ui.main.hoy") if dt.date() == today else dt.strftime("%d/%m ")) + dt.strftime("%H:%M")
            try:
                size = os.path.getsize(p) / (1024 * 1024)
                size_txt = f"{size / 1024:.1f} GB".replace(".", ",") if size >= 1024 else f"{size:.0f} MB"
            except OSError:
                size_txt = ""
            ctk.CTkLabel(row, text=f"{when} · {size_txt}", font=F(11), text_color=C["faint"],
                         anchor="w").grid(row=1, column=0, sticky="w", padx=(12, 6), pady=(0, 8))
            ctk.CTkButton(row, text=t("edit.trim"), command=lambda f=p: self.open(f), height=30, width=90,
                          corner_radius=7, fg_color="transparent", border_width=1, border_color=C["line2"],
                          hover_color=C["raised"], text_color=C["text"], font=F(12)).grid(
                row=0, column=1, rowspan=2, padx=(0, 10))

    def pick_file(self):
        p = filedialog.askopenfilename(parent=self.app, title=t("edit.open_other"),
                                       initialdir=self.app.record_dir_var.get(), filetypes=VIDEO_TYPES)
        if p:
            self.open(os.path.normpath(p))

    def open(self, path):
        app = self.app
        if not app.engine.ffmpeg_path:
            app.notify.toast(t("edit.no_ffmpeg"), "warn")
            return
        if self.dialog is not None and app._alive(self.dialog):
            self.dialog.lift()
            return
        self.dialog = TrimDialog(app, path, on_saved=self._saved)

    def _saved(self, dst):
        app = self.app
        self.refresh()
        app._refresh_takes()
        app.notify.banner("edit", t("edit.saved", file=os.path.basename(dst)), "success",
                          actions=[(t("action.play"), lambda: app._play(dst)),
                                   (t("action.reveal"), lambda: app._reveal(dst))])
