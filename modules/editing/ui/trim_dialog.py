"""
UltraCam Studio - Ventana «Recortar clip».

Arriba, el cuadro donde está la marca que se movió (inicio o fin). Debajo, la línea de
tiempo con las dos marcas: el tramo resaltado es lo que queda. El inicio salta de cuadro
clave en cuadro clave (las rayitas) porque así el video se copia sin volver a codificarlo;
el fin cae en cualquier punto. «Ver recorte» lo reproduce en ffplay; «Guardar» escribe
«<nombre>_recorte.mp4» al lado del original, que no se toca.
"""

import io
import os
import subprocess
import threading
from typing import List, Optional

import customtkinter as ctk

from modules.editing import trim
from presentation.strings import t
from presentation.theme import C

NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
PREVIEW_W, PREVIEW_H = 640, 360
BAR_H, PAD, HANDLE_R = 46, 14, 9


class TrimDialog(ctk.CTkToplevel):
    def __init__(self, app, path: str, on_saved=None):
        super().__init__(app, fg_color=C["rail"])
        self.app, self.path, self.on_saved = app, path, on_saved
        self.ffmpeg = app.engine.ffmpeg_path
        self.ffplay = app.engine.ffplay_path
        self.duration = 0.0
        self.keyframes: List[float] = []
        self.start = 0.0
        self.end = 0.0
        self.active = "start"                 # la marca que se mueve con las flechas y se ve arriba
        self._drag = None
        self._frame_gen = 0
        self._frame_after = None
        self._photo = None
        self._player: Optional[subprocess.Popen] = None
        self._saving = False
        self._n_audio = 0
        self._titles: List[Optional[str]] = []

        self.title(t("edit.trim.title"))
        self.resizable(False, False)
        self.transient(app)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Escape>", lambda _e: self.close())
        self.bind("<Left>", lambda _e: self._nudge(-1))
        self.bind("<Right>", lambda _e: self._nudge(+1))
        self._build()
        self.update_idletasks()
        x = app.winfo_rootx() + (app.winfo_width() - self.winfo_width()) // 2
        y = app.winfo_rooty() + max((app.winfo_height() - self.winfo_height()) // 3, 0)
        self.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        self.after(10, lambda: (self.lift(), self.focus_force()))
        self.grab_set()
        threading.Thread(target=self._load, daemon=True).start()

    # ------------------------------------------------------------------ armado
    def _build(self):
        F = self.app.F
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=24, pady=(20, 18))
        body.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(body, text=t("edit.trim.title"), font=F(17, "bold"), text_color=C["text"],
                     anchor="w").grid(row=0, column=0, sticky="ew")
        ctk.CTkLabel(body, text=os.path.basename(self.path), font=F(12), text_color=C["muted"], anchor="w",
                     wraplength=PREVIEW_W).grid(row=1, column=0, sticky="ew", pady=(2, 10))

        self.preview = ctk.CTkLabel(body, text=t("edit.trim.loading"), width=PREVIEW_W, height=PREVIEW_H,
                                    fg_color="#000000", corner_radius=10, text_color=C["faint"], font=F(13))
        self.preview.grid(row=2, column=0, sticky="ew")
        self.lbl_showing = ctk.CTkLabel(body, text="", font=F(12), text_color=C["muted"], anchor="w")
        self.lbl_showing.grid(row=3, column=0, sticky="ew", pady=(6, 0))

        self.bar = ctk.CTkCanvas(body, width=PREVIEW_W, height=BAR_H, bg=C["rail"], highlightthickness=0,
                                 cursor="hand2")
        self.bar.grid(row=4, column=0, sticky="ew", pady=(4, 6))
        self.bar.bind("<ButtonPress-1>", self._on_press)
        self.bar.bind("<B1-Motion>", self._on_drag)
        self.bar.bind("<ButtonRelease-1>", self._on_release)
        self.bar.bind("<Configure>", lambda _e: self.duration and self._draw_bar())

        marks = ctk.CTkFrame(body, fg_color="transparent")
        marks.grid(row=5, column=0, sticky="ew")
        marks.grid_columnconfigure((0, 1), weight=1, uniform="m")
        self.lbl_start = self._mark_box(marks, 0, t("edit.trim.start"), "start",
                                        [(t("edit.trim.prev"), lambda: self._step_start(-1)), (t("edit.trim.next"), lambda: self._step_start(+1))])
        self.lbl_end = self._mark_box(marks, 1, t("edit.trim.end"), "end",
                                      [("−1 s", lambda: self._move_end(-1.0)), ("−0,1", lambda: self._move_end(-0.1)),
                                       ("+0,1", lambda: self._move_end(0.1)), ("+1 s", lambda: self._move_end(1.0))])

        self.lbl_length = ctk.CTkLabel(body, text="", font=F(14, "bold"), text_color=C["text"], anchor="w")
        self.lbl_length.grid(row=6, column=0, sticky="ew", pady=(12, 0))
        self.lbl_note = ctk.CTkLabel(body, text=t("edit.trim.note"), font=F(12), text_color=C["faint"], anchor="w",
                                     justify="left", wraplength=PREVIEW_W)
        self.lbl_note.grid(row=7, column=0, sticky="ew", pady=(2, 14))

        self.progress = ctk.CTkProgressBar(body, height=8, corner_radius=4, fg_color=C["line"],
                                           progress_color=C["accent"])
        self.progress.set(0)

        row = ctk.CTkFrame(body, fg_color="transparent")
        row.grid(row=9, column=0, sticky="ew")
        self.btn_play = ctk.CTkButton(row, text=t("edit.trim.play"), height=38, corner_radius=9, font=F(13),
                                      fg_color="transparent", border_width=1, border_color=C["line2"],
                                      hover_color=C["raised"], text_color=C["text"], state="disabled",
                                      command=self._play)
        self.btn_play.pack(side="left")
        self.btn_save = ctk.CTkButton(row, text=t("edit.trim.save"), height=38, corner_radius=9, font=F(13, "bold"),
                                      fg_color=C["text"], hover_color="#FFFFFF", text_color="#141413",
                                      state="disabled", command=self._save)
        self.btn_save.pack(side="right")
        self.btn_cancel = ctk.CTkButton(row, text=t("edit.trim.cancel"), height=38, corner_radius=9, font=F(13),
                                        fg_color="transparent", hover_color=C["raised"], text_color=C["text2"],
                                        command=self.close)
        self.btn_cancel.pack(side="right", padx=(0, 8))

    def _mark_box(self, master, col, title, which, buttons):
        F = self.app.F
        box = ctk.CTkFrame(master, fg_color=C["panel"], corner_radius=10, border_width=1, border_color=C["line"])
        box.grid(row=0, column=col, sticky="ew", padx=(0, 6) if col == 0 else (6, 0))
        head = ctk.CTkFrame(box, fg_color="transparent")
        head.pack(fill="x", padx=12, pady=(8, 0))
        ctk.CTkLabel(head, text=title.upper(), font=F(11, "bold"), text_color=C["muted"]).pack(side="left")
        lbl = ctk.CTkLabel(head, text="0:00.0", font=F(15, "bold", mono=True), text_color=C["text"])
        lbl.pack(side="right")
        lbl.bind("<Button-1>", lambda _e: self._activate(which))
        btns = ctk.CTkFrame(box, fg_color="transparent")
        btns.pack(fill="x", padx=8, pady=(4, 8))
        for i, (txt, fn) in enumerate(buttons):
            btns.grid_columnconfigure(i, weight=1)
            ctk.CTkButton(btns, text=txt, height=28, width=10, corner_radius=7, font=F(12), fg_color="transparent",
                          border_width=1, border_color=C["line2"], hover_color=C["raised"], text_color=C["text"],
                          command=lambda f=fn, w=which: (self._activate(w, refresh=False), f())).grid(
                row=0, column=i, sticky="ew", padx=3)
        return lbl

    # ------------------------------------------------------------------ carga
    def _load(self):
        """(Hilo) Duración, pistas y cuadros clave. Sin cuadros clave legibles se recorta desde
        cualquier punto que ffmpeg acepte (empieza en el clave anterior igual)."""
        info = self.app.engine.probe_media(self.path)
        kfs: List[float] = []
        try:
            head = subprocess.run([self.ffmpeg, "-hide_banner", "-i", self.path], capture_output=True, text=True,
                                  errors="replace", timeout=20, creationflags=NO_WINDOW)
            self._titles = trim.audio_titles(head.stderr or "")
            res = subprocess.run(trim.keyframes_command(self.ffmpeg, self.path), capture_output=True, text=True,
                                 errors="replace", timeout=180, creationflags=NO_WINDOW)
            kfs = trim.parse_keyframes(res.stdout or "")
        except Exception as e:
            self.app._on_engine_log(f"No se pudieron leer los cuadros clave de {os.path.basename(self.path)}: {e}",
                                    "WARN")
        self.app._ui(self._loaded, info, kfs)

    def _loaded(self, info, kfs):
        if not self.winfo_exists():
            return
        dur = float(info.get("duration") or 0.0)
        if dur < trim.MIN_CLIP_S or not info.get("codec"):
            self.preview.configure(text=t("edit.trim.unreadable"))
            return
        self.duration, self.keyframes = dur, kfs or [0.0]
        self._n_audio = int(info.get("audio_streams") or 0)
        self.start, self.end = self.keyframes[0], dur
        gap = trim.typical_gap(kfs)
        if gap:
            self.lbl_note.configure(text=t("edit.trim.note_gap", gap=f"{gap:.1f}".replace(".", ",")))
        self.btn_play.configure(state="normal" if self.ffplay else "disabled")
        self.btn_save.configure(state="normal")
        self._activate("start")

    # ------------------------------------------------------------------ marcas
    def _bar_w(self) -> int:
        w = self.bar.winfo_width()
        return w if w > 50 else PREVIEW_W        # aún sin dibujar: Tk dice 1

    def _x(self, sec: float) -> float:
        w = self._bar_w()
        return PAD + (w - 2 * PAD) * (sec / self.duration if self.duration else 0.0)

    def _sec(self, x: float) -> float:
        w = self._bar_w()
        return min(max((x - PAD) / max(w - 2 * PAD, 1), 0.0), 1.0) * self.duration

    def _set_start(self, sec: float):
        latest = max(self.end - trim.MIN_CLIP_S, 0.0)
        self.start = trim.snap_start(self.keyframes, min(sec, latest))

    def _set_end(self, sec: float):
        self.end = min(max(sec, self.start + trim.MIN_CLIP_S), self.duration)

    def _activate(self, which, refresh=True):
        self.active = which
        if refresh:
            self._refresh()

    def _step_start(self, direction):
        nxt = trim.step_keyframe(self.keyframes, self.start, direction)
        if nxt <= self.end - trim.MIN_CLIP_S:
            self.start = nxt
        self._refresh()

    def _move_end(self, delta):
        self._set_end(self.end + delta)
        self._refresh()

    def _nudge(self, direction):
        if not self.duration or self._saving:
            return
        if self.active == "start":
            self._step_start(direction)
        else:
            self._move_end(0.1 * direction)

    def _on_press(self, e):
        if not self.duration or self._saving:
            return
        xs, xe = self._x(self.start), self._x(self.end)
        # La marca más cercana al clic (si están juntas, la que deja mover hacia ese lado)
        self._drag = "start" if abs(e.x - xs) < abs(e.x - xe) or (xs == xe and e.x < xs) else "end"
        self.active = self._drag
        self._on_drag(e)

    def _on_drag(self, e):
        if not self._drag:
            return
        sec = self._sec(e.x)
        if self._drag == "start":
            self._set_start(sec)
        else:
            self._set_end(sec)
        self._refresh(frame_delay=120)

    def _on_release(self, _e):
        self._drag = None

    def _refresh(self, frame_delay=0):
        if not self.duration:
            return
        self.lbl_start.configure(text=trim.fmt_time(self.start),
                                 text_color=C["accent_text"] if self.active == "start" else C["text"])
        self.lbl_end.configure(text=trim.fmt_time(self.end),
                               text_color=C["accent_text"] if self.active == "end" else C["text"])
        self.lbl_length.configure(text=t("edit.trim.length", length=trim.fmt_time(self.end - self.start),
                                         total=trim.fmt_time(self.duration)))
        self._draw_bar()
        if self._frame_after:
            self.after_cancel(self._frame_after)
        self._frame_after = self.after(frame_delay, self._request_frame)

    def _draw_bar(self):
        c = self.bar
        c.delete("all")
        w = self._bar_w()
        mid = BAR_H // 2
        c.create_rectangle(PAD, mid - 5, w - PAD, mid + 5, fill=C["line"], outline="")
        if len(self.keyframes) <= 600:            # los puntos donde puede empezar el recorte
            for k in self.keyframes:
                x = self._x(k)
                c.create_line(x, mid + 9, x, mid + 14, fill=C["line2"])
        xs, xe = self._x(self.start), self._x(self.end)
        c.create_rectangle(xs, mid - 5, xe, mid + 5, fill=C["accent"], outline="")
        for which, x in (("start", xs), ("end", xe)):
            on = which == self.active
            c.create_rectangle(x - 3, mid - 15, x + 3, mid + 15, fill=C["text"] if on else C["text2"],
                               outline=C["accent"] if on else "", width=2 if on else 0)

    # ------------------------------------------------------------------ vista previa
    def _request_frame(self):
        self._frame_after = None
        self._frame_gen += 1
        gen = self._frame_gen
        # El fin muestra el último cuadro que queda (un poco antes del corte)
        sec = self.start if self.active == "start" else max(self.end - 0.04, self.start)
        label = t("edit.trim.showing_start" if self.active == "start" else "edit.trim.showing_end",
                  time=trim.fmt_time(sec))
        self.lbl_showing.configure(text=label)
        threading.Thread(target=self._grab_frame, args=(gen, sec), daemon=True).start()

    def _grab_frame(self, gen, sec):
        try:
            res = subprocess.run(trim.frame_command(self.ffmpeg, self.path, sec, PREVIEW_H), capture_output=True,
                                 timeout=20, creationflags=NO_WINDOW)
            data = res.stdout if res.returncode == 0 else b""
        except Exception:
            data = b""
        if gen == self._frame_gen and data:
            self.app._ui(self._show_frame, gen, data)

    def _show_frame(self, gen, data):
        if gen != self._frame_gen or not self.winfo_exists():
            return
        try:
            from PIL import Image
            img = Image.open(io.BytesIO(data))
            img.load()
        except Exception:
            return
        scale = min(PREVIEW_W / img.width, PREVIEW_H / img.height)
        size = (max(int(img.width * scale), 1), max(int(img.height * scale), 1))
        self._photo = ctk.CTkImage(light_image=img, dark_image=img, size=size)
        self.preview.configure(image=self._photo, text="")

    # ------------------------------------------------------------------ ver y guardar
    def _stop_player(self):
        p, self._player = self._player, None
        if p is not None and p.poll() is None:
            try:
                p.kill()
            except OSError:
                pass

    def _play(self):
        """Reproduce solo el tramo elegido, en una ventana de ffplay que cabe en la pantalla."""
        if not self.ffplay:
            return
        self._stop_player()
        cmd = [self.ffplay, "-hide_banner", "-loglevel", "error", "-autoexit",
               "-window_title", t("edit.trim.player_title"), "-ss", f"{self.start:.3f}",
               "-t", f"{self.end - self.start:.3f}", "-y", "640", self.path]
        try:
            self._player = subprocess.Popen(cmd, creationflags=NO_WINDOW)
        except OSError as e:
            self.app._on_engine_log(f"No se pudo abrir la vista previa del recorte: {e}", "WARN")

    def _save(self):
        if self._saving or not self.duration:
            return
        if self.app.rec_state != "idle":
            self.app.notify.toast(t("edit.trim.busy"), "warn")
            return
        self._stop_player()
        self._saving = True
        dst = trim.output_path(self.path)
        for b in (self.btn_save, self.btn_play):
            b.configure(state="disabled")
        self.btn_save.configure(text=t("edit.trim.saving"))
        self.progress.grid(row=8, column=0, sticky="ew", pady=(0, 12))
        self.progress.set(0)
        start, end = self.start, self.end
        threading.Thread(target=self._save_work, args=(start, end, dst), daemon=True).start()

    def _save_work(self, start, end, dst):
        """(Hilo) Copia a «.part», verifica que esté completo y recién ahí le pone el nombre."""
        eng = self.app.engine
        part = dst + ".part"
        cmd = trim.trim_command(self.ffmpeg, self.path, start, end, part, self._titles)
        res = eng._run_export(cmd, lambda frac, _s, _e: self.app._ui(self._on_progress, frac), end - start, None)
        ok, why = res["returncode"] == 0, (res.get("stderr") or "")[-400:]
        if ok:
            ok, why = eng._verify_export(part, self._n_audio, res.get("frames"))
        if ok:
            try:
                os.replace(part, dst)
            except OSError as e:
                ok, why = False, str(e)
        if not ok:
            try:
                if os.path.exists(part):
                    os.remove(part)
            except OSError:
                pass
            self.app._on_engine_log(f"No se pudo guardar el recorte: {why}", "ERROR")
        else:
            self.app._on_engine_log(f"Recorte guardado sin recomprimir ({trim.fmt_time(start)} → "
                                    f"{trim.fmt_time(end)}): {dst}", "REC")
        self.app._ui(self._saved, ok, dst)

    def _on_progress(self, frac):
        if frac is not None and self.winfo_exists():
            self.progress.set(frac)

    def _saved(self, ok, dst):
        self._saving = False
        if not ok:
            if self.winfo_exists():
                self.progress.grid_remove()
                self.btn_save.configure(text=t("edit.trim.save"), state="normal")
                self.btn_play.configure(state="normal" if self.ffplay else "disabled")
            self.app.notify.banner("edit", t("edit.trim.failed"), "error",
                                   actions=[(t("action.details"), self.app._open_log)])
            return
        self.close(force=True)
        if self.on_saved:
            self.on_saved(dst)

    def close(self, force=False):
        if self._saving and not force:
            return                             # copiar tarda segundos: no se deja un archivo a medias
        self._stop_player()
        self._frame_gen += 1
        try:
            self.grab_release()
        except Exception:
            pass
        self.destroy()
