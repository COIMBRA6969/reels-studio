"""Janela "Separar os melhores pedaços": acha os trechos de um vídeo longo, deixa conferir e salva um Reel de cada."""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
from queue import Empty, Full, Queue
import subprocess
import tempfile
from threading import Event, Thread
import tkinter as tk
from tkinter import filedialog, ttk
import traceback

from PIL import Image, ImageTk

import reels_clips as clips
import reels_cut
import reels_cut_extra as extra
import reels_places
import reels_sheet
import reels_theme as theme

SIDE = 210  # tamanho da telinha de prévia


def show(studio, video=None, cutter=None):
    found = getattr(studio, "clips_window", None)
    if found is not None and found.alive():
        found.window.deiconify()
        found.window.lift()
        if video is not None and found.video != Path(video) and not found.busy:
            found.set_video(video)
        return found
    studio.clips_window = ClipsWindow(studio, video, cutter)
    return studio.clips_window


def post_caption(studio, path, message) -> None:
    """Botão "Legenda do post": o módulo dele é carregado só no clique."""
    try:
        from reels_post_window import show as show_post
    except ImportError:
        message("A legenda do post ainda não está disponível nesta versão.")
        return
    show_post(studio, path)


def moment(text: str) -> float | None:
    """"1:05", "65" ou "1:02:03" em segundos."""
    try:
        value = 0.0
        for part in text.strip().replace(",", ".").split(":"):
            value = value * 60 + float(part)
        return value if value >= 0 else None
    except ValueError:
        return None


class ClipsWindow:
    def __init__(self, studio, video=None, cutter=None):
        self.studio, self.cutter = studio, cutter
        px = self.px = studio.px
        window = self.window = reels_sheet.Sheet(studio.window)
        theme.window(window, "Separar os melhores pedaços")
        wide, tall = min(px(1040), window.winfo_screenwidth() - 40), min(px(700), window.winfo_screenheight() - 90)
        window.geometry(f"{wide}x{tall}")
        window.protocol("WM_DELETE_WINDOW", self.close)
        window.take = lambda _photos, videos, _sounds: bool(videos) and (self.set_video(videos[0]) or True)
        self.video, self.seconds, self.found, self.words, self.rows = None, 0.0, [], [], []
        self.busy, self.cancel, self.events = False, Event(), Queue()
        self.playing, self.frames, self.picture = None, Queue(maxsize=3), None
        self.sound_folder = tempfile.TemporaryDirectory(prefix="previa_")

        top = tk.Frame(window, bg=theme.BG)
        top.pack(side="top", fill="x", padx=px(16), pady=(px(12), px(6)))
        self.pick_button = studio.button(top, "Escolher vídeo", self.pick, style="Bg.TButton")
        self.pick_button.pack(side="right")
        self.name = tk.StringVar(master=window, value="Escolha um vídeo longo com alguém falando.")
        studio.flow(top, variable=self.name, color=theme.TEXT, bg=theme.BG, bold=True).pack(side="left", fill="x",
                                                                                           expand=True)
        line = tk.Frame(window, bg=theme.BG)
        line.pack(side="top", fill="x", padx=px(16))
        studio.label(line, "Cada pedaço com:", bg=theme.BG).pack(side="left")
        self.kind = tk.StringVar(master=window, value="60")
        for key, (label, _low, _high) in clips.LENGTHS.items():
            ttk.Radiobutton(line, text=label, value=key, variable=self.kind).pack(side="left", padx=px(6))
        self.find_button = studio.button(line, "Achar os melhores pedaços", self.analyze, style="Bg.Primary.TButton")
        self.find_button.pack(side="left", padx=px(12))
        line.bind("<Configure>", lambda event: self.fit_line(event.width))

        foot = tk.Frame(window, bg=theme.BG)
        foot.pack(side="bottom", fill="x", padx=px(16), pady=(px(4), px(12)))
        self.status = tk.StringVar(master=window, value="Tudo é feito no seu computador.")
        studio.flow(foot, variable=self.status, color=theme.TEXT, bg=theme.BG, bold=True).pack(fill="x")
        self.progress = ttk.Progressbar(foot, mode="determinate", style="Horizontal.TProgressbar", maximum=100)
        actions = self.actions = tk.Frame(foot, bg=theme.BG)
        actions.pack(fill="x", pady=(px(6), 0))
        self.save_button = studio.button(actions, "Salvar os escolhidos", self.save, style="Bg.Primary.TButton")
        self.save_button.pack(side="right")
        self.cancel_button = studio.button(actions, "Cancelar", self.stop_job, style="Bg.TButton")
        self.folder_button = studio.button(actions, "Abrir pasta", self.open_folder, style="Bg.TButton")

        body = tk.Frame(window, bg=theme.BG)
        body.pack(fill="both", expand=True, padx=px(16), pady=(px(8), 0))
        # A coluna da direita: a prévia encolhe primeiro; se ainda não couber, a coluna rola.
        holder = self.side_holder = tk.Frame(body, bg=theme.BG)
        holder.pack(side="right", fill="y", padx=(px(12), 0))
        view = self.side_view = tk.Canvas(holder, bg=theme.BG, highlightthickness=0, width=px(SIDE), height=1)
        self.side_bar = ttk.Scrollbar(holder, orient="vertical", command=view.yview)
        view.configure(yscrollcommand=self.side_bar.set)
        view.pack(side="left", fill="y")
        side = self.side = tk.Frame(view, bg=theme.BG)
        view.create_window(0, 0, window=side, anchor="nw")
        view.bind("<Configure>", lambda _event: self.fit_side())
        side.bind("<Configure>", lambda _event: self.fit_side())
        self.screen = tk.Canvas(side, width=px(SIDE), height=px(SIDE), bg="black", highlightthickness=0)
        self.screen.pack()
        studio.button(side, "Parar de tocar", self.stop_play, style="Bg.TButton").pack(fill="x", pady=(px(4), px(8)))
        self.shape = tk.StringVar(master=window, value="pessoa")
        studio.label(side, "Formato do Reel (em pé, 9:16)", bg=theme.BG, bold=True).pack(fill="x")
        for text, value in (("Aproximar na pessoa", "pessoa"), ("Vídeo inteiro, fundo borrado", "inteiro")):
            ttk.Radiobutton(side, text=text, value=value, variable=self.shape).pack(anchor="w")
        self.subtitles = tk.BooleanVar(master=window, value=True)
        ttk.Checkbutton(side, text="Com legenda da fala", variable=self.subtitles).pack(anchor="w", pady=(px(6), 0))
        quality = tk.Frame(side, bg=theme.BG)
        quality.pack(fill="x", pady=(px(6), 0))
        studio.label(quality, "Qualidade:", bg=theme.BG).pack(side="left")
        self.quality = tk.StringVar(master=window, value="Alta")
        ttk.Combobox(quality, textvariable=self.quality, values=("Alta", "Média", "Leve"), state="readonly",
                     width=8).pack(side="left", padx=px(6))
        add = tk.Frame(side, bg=theme.BG)
        add.pack(fill="x", pady=(px(10), 0))
        studio.label(add, "De", bg=theme.BG).pack(side="left")
        self.from_text = tk.StringVar(master=window)
        ttk.Entry(add, textvariable=self.from_text, width=7).pack(side="left", padx=px(4))
        studio.label(add, "até", bg=theme.BG).pack(side="left")
        self.to_text = tk.StringVar(master=window)
        ttk.Entry(add, textvariable=self.to_text, width=7).pack(side="left", padx=px(4))
        studio.button(side, "Adicionar trecho (ex.: 1:05 até 1:40)", self.add, style="Bg.TButton").pack(fill="x",
                                                                                                  pady=(px(4), 0))

        self.list = tk.Canvas(body, bg=theme.BG, highlightthickness=0)
        bar = ttk.Scrollbar(body, orient="vertical", command=self.list.yview)
        self.list.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.list.pack(side="left", fill="both", expand=True)
        self.inner = tk.Frame(self.list, bg=theme.BG)
        item = self.list.create_window(0, 0, window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", lambda _e: self.list.configure(scrollregion=self.list.bbox("all")))
        self.list.bind("<Configure>", lambda event: self.list.itemconfigure(item, width=event.width))
        window.bind("<MouseWheel>", self.wheel)
        theme.dark_title(window, True)
        self.sync()
        self.poll()
        if video is not None:
            self.set_video(video)

    def fit_line(self, width: int) -> None:
        """Janela estreita ou letra grande: o botão de achar desce para a linha de baixo."""
        parts = self.find_button.master.pack_slaves()
        narrow = sum(part.winfo_reqwidth() + self.px(12) for part in parts) > width
        if narrow != (self.find_button.pack_info()["side"] == "bottom"):
            self.find_button.pack_forget()
            if narrow:
                self.find_button.pack(side="bottom", anchor="w", pady=(self.px(4), 0), before=parts[0])
            else:
                self.find_button.pack(side="left", padx=self.px(12))

    def fit_side(self) -> None:
        view, side, screen = self.side_view, self.side, self.screen
        room = view.winfo_height()
        if room < 2:
            return
        others = side.winfo_reqheight() - screen.winfo_reqheight()
        size = max(self.px(90), min(self.px(SIDE), room - others))
        if int(screen.cget("height")) != size:
            screen.configure(width=size, height=size)
        tall = others + size
        view.configure(width=side.winfo_reqwidth(), scrollregion=(0, 0, side.winfo_reqwidth(), max(room, tall)))
        if tall > room + 2:
            self.side_bar.pack(side="right", fill="y")
        else:
            self.side_bar.pack_forget()
            view.yview_moveto(0)

    def wheel(self, event) -> None:
        over = str(event.widget).startswith(str(self.side_holder))
        target = self.side_view if over else self.list
        if not over or self.side_bar.winfo_ismapped():
            target.yview_scroll(-1 if event.delta > 0 else 1, "units")

    def alive(self) -> bool:
        return bool(self.window.winfo_exists())

    def close(self) -> None:
        self.cancel.set()
        self.stop_play()
        self.window.destroy()
        try:
            self.sound_folder.cleanup()
        except OSError:
            pass

    # -- trabalhos ---------------------------------------------------------
    def run(self, work, done, message: str) -> None:
        """``work(report, progress, cancel)`` roda à parte; ``done(resultado)`` roda na tela."""
        self.busy, self.cancel = True, Event()
        cancel, events = self.cancel, self.events
        self.status.set(message)
        self.progress.configure(value=0)
        self.progress.pack(fill="x", pady=(self.px(6), 0), before=self.actions)
        self.sync()

        def job() -> None:
            try:
                result = work(lambda text: events.put(("report", text)), lambda part: events.put(("progress", part)), cancel)
            except reels_cut.CutError as error:
                events.put(("failed", str(error)))
            except Exception:
                self.studio.history.append(traceback.format_exc())
                events.put(("failed", "Não consegui concluir. Veja os Detalhes na tela principal."))
            else:
                events.put(("done", (done, result)))

        Thread(target=job, daemon=False).start()

    def poll(self) -> None:
        if not self.alive():
            return
        try:
            while True:
                kind, value = self.events.get_nowait()
                if kind == "report":
                    self.status.set(value)
                elif kind == "progress":
                    self.progress.configure(value=value * 100)
                elif kind == "picture":
                    self.put_picture(*value)
                else:
                    self.busy = False
                    self.progress.pack_forget()
                    if kind == "failed":
                        self.status.set(value)
                        self.draw()
                    else:
                        value[0](value[1])
                    self.sync()
        except Empty:
            pass
        frame = None
        try:
            frame = self.frames.get_nowait()
        except Empty:
            pass
        if frame is not None and frame[0] is self.playing:
            self.picture = ImageTk.PhotoImage(frame[1], master=self.window)
            self.screen.delete("all")
            self.screen.create_image(self.screen.winfo_width() // 2, self.screen.winfo_height() // 2, image=self.picture)
        self.window.after(40 if self.playing else 120, self.poll)

    def stop_job(self) -> None:
        self.cancel.set()
        self.status.set("Parando…")

    def sync(self) -> None:
        state = "disabled" if self.busy else "normal"
        for button in (self.pick_button, self.find_button):
            button.configure(state=state)
        if self.video is None:
            self.find_button.configure(state="disabled")
        chosen = sum(1 for clip in self.found if clip.chosen)
        self.save_button.configure(state=state if chosen else "disabled",
                                   text=f"Salvar os escolhidos ({chosen})" if chosen else "Salvar os escolhidos")
        for button, wanted in ((self.cancel_button, self.busy),
                               (self.folder_button, not self.busy and any(c.saved for c in self.found))):
            if wanted:
                button.pack(side="right", padx=(0, self.px(8)))
            else:
                button.pack_forget()

    # -- vídeo e busca -----------------------------------------------------
    def pick(self) -> None:
        path = filedialog.askopenfilename(parent=self.window, title="Escolha o vídeo",
                                          filetypes=[("Vídeos", "*.mp4 *.mov *.mkv *.webm *.avi *.m4v"), ("Todos", "*.*")])
        if path:
            self.set_video(path)

    def set_video(self, path) -> None:
        if self.busy:
            return
        path = Path(path)
        try:
            facts = reels_cut._facts(self.studio.root, path)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, KeyError):
            self.status.set("Não consegui abrir esse vídeo.")
            return
        if facts["seconds"] <= 0:
            self.status.set("Abra essa gravação no Cortar, salve e use o arquivo salvo aqui.")
            return
        self.stop_play()
        self.video, self.seconds = path, facts["seconds"]
        self.found, self.words = [], []
        self.name.set(f"{path.name[:60]}  ({clips.clock(self.seconds)})")
        self.status.set("Clique em Achar os melhores pedaços, ou adicione os trechos à mão.")
        self.draw()
        self.sync()

    def analyze(self) -> None:
        if self.video is None or self.busy:
            return
        self.stop_play()
        root, video, kind = self.studio.root, self.video, self.kind.get()
        self.run(lambda report, progress, cancel: clips.analyze(root, video, kind, report, progress, cancel),
                 self.analyzed, "Começando… Um vídeo longo leva vários minutos.")

    def analyzed(self, result: dict) -> None:
        self.found, self.words = result["clips"], result["words"]
        count = len(self.found)
        self.status.set((result["note"] + " " if result["note"] else "") +
                        (f"Achei {count} {'pedaço' if count == 1 else 'pedaços'}. Confira, ajuste e salve." if count else
                         "Não achei pedaços desse tamanho. Tente outra duração ou adicione à mão."))
        self.draw()

    def add(self) -> None:
        if self.video is None or self.busy:
            return
        start, end = moment(self.from_text.get()), moment(self.to_text.get())
        if start is None or end is None or min(end, self.seconds) - start < 1:
            self.status.set("Escreva onde começa e onde termina, como 1:05 e 1:40.")
            return
        self.read_titles()
        end = min(end, self.seconds)
        said = " ".join(w for a, b, w in self.words if start <= a < end)
        self.found.append(clips.Clip(start, end, 0.0, clips.short_title(said) if said else
                                     f"Trecho {clips.clock(start).replace(':', 'm')}", said[:160]))
        self.found.sort(key=lambda clip: clip.start)
        self.status.set("Trecho adicionado.")
        self.draw()
        self.sync()

    # -- lista -------------------------------------------------------------
    def read_titles(self) -> None:
        for clip, chosen, title, _label in self.rows:
            clip.chosen, clip.title = bool(chosen.get()), title.get().strip() or clip.title

    def draw(self) -> None:
        self.read_titles()
        for child in self.inner.winfo_children():
            child.destroy()
        px, self.rows, self.thumbs = self.px, [], {}
        for index, clip in enumerate(self.found):
            row = tk.Frame(self.inner, bg=theme.CARD)
            row.pack(fill="x", pady=(0, px(6)))
            chosen = tk.BooleanVar(master=self.window, value=clip.chosen)
            ttk.Checkbutton(row, variable=chosen, command=self.picked).pack(side="left", padx=px(6))
            thumb = tk.Label(row, bg="black", width=px(96), height=px(96), image=self.blank())
            thumb.pack(side="left", padx=(0, px(8)), pady=px(6))
            self.thumbs[index] = thumb
            text = tk.Frame(row, bg=theme.CARD)
            text.pack(side="left", fill="x", expand=True, pady=px(6), padx=(0, px(8)))
            title = tk.StringVar(master=self.window, value=clip.title)
            ttk.Entry(text, textvariable=title, font=theme.BODY).pack(fill="x")
            label = tk.StringVar(master=self.window)
            self.studio.label(text, variable=label, color=theme.TEXT, bg=theme.CARD).pack(fill="x")
            if clip.opening:
                self.studio.flow(text, f"“{clip.opening[:150]}”", bg=theme.CARD).pack(fill="x")
            buttons = tk.Frame(text, bg=theme.CARD)
            buttons.pack(fill="x", pady=(px(2), 0))
            for name, action in (("▶ Tocar", lambda c=clip: self.play(c)),
                                 ("Começo −1s", lambda c=clip: self.nudge(c, -1, 0)),
                                 ("Começo +1s", lambda c=clip: self.nudge(c, 1, 0)),
                                 ("Fim −1s", lambda c=clip: self.nudge(c, 0, -1)),
                                 ("Fim +1s", lambda c=clip: self.nudge(c, 0, 1))):
                ttk.Button(buttons, text=name, command=action).pack(side="left", padx=(0, px(3)))
            more = tk.Frame(text, bg=theme.CARD)
            more.pack(fill="x", pady=(px(3), 0))
            if self.cutter is not None:
                ttk.Button(more, text="Abrir este no Cortar", command=lambda c=clip: self.open_in_cut(c)).pack(side="left")
            if clip.saved:
                ttk.Button(more, text="Legenda do post", command=lambda c=clip: post_caption(
                    self.studio, c.saved, self.status.set)).pack(side="left", padx=px(6))
                self.studio.label(more, "✓ salvo", color=theme.MUTED, bg=theme.CARD).pack(side="left", padx=px(6))
            self.rows.append((clip, chosen, title, label))
            self.describe(index)
        self.load_pictures()

    def blank(self):
        if not hasattr(self, "empty"):
            self.empty = tk.PhotoImage(master=self.window, width=1, height=1)
        return self.empty

    def describe(self, index: int) -> None:
        clip, _chosen, _title, label = self.rows[index]
        label.set(f"{clips.clock(clip.start)} – {clips.clock(clip.end)}  ({round(clip.end - clip.start)} s)")

    def picked(self) -> None:
        self.read_titles()
        self.sync()

    def nudge(self, clip, start: int, end: int) -> None:
        if self.busy:
            return
        first = min(max(0.0, clip.start + start), clip.end - 1)
        clip.end = max(min(self.seconds, clip.end + end), first + 1)
        clip.start, clip.saved = first, None
        index = self.found.index(clip)
        self.describe(index)
        if start:
            self.load_pictures([index])

    def load_pictures(self, which=None) -> None:
        video, events = self.video, self.events
        wanted = [(i, self.found[i].start + 1) for i in (range(len(self.found)) if which is None else which)]
        encoder = self.studio.tools / "ffmpeg.exe"
        side = self.px(96)
        rows = self.rows

        def work() -> None:
            for index, at in wanted:
                if rows is not self.rows:
                    return
                try:
                    data = extra.start([encoder, "-v", "error", "-nostdin", "-ss", f"{at:.2f}", "-i", video, "-map", "0:V:0",
                                        "-frames:v", "1", "-vf", f"scale={side}:{side}:force_original_aspect_ratio=decrease",
                                        "-f", "image2pipe", "-c:v", "png", "-"], stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL).communicate(timeout=30)[0]
                    events.put(("picture", (rows, index, data)))
                except (OSError, subprocess.SubprocessError):
                    continue

        Thread(target=work, daemon=True).start()

    def put_picture(self, rows, index: int, data: bytes) -> None:
        if rows is not self.rows or not data:
            return
        picture = ImageTk.PhotoImage(Image.open(BytesIO(data)), master=self.window)
        self.thumbs[index].configure(image=picture)
        self.thumbs[index].picture = picture

    # -- tocar -------------------------------------------------------------
    def play(self, clip) -> None:
        self.stop_play()
        token = self.playing = Event()
        video, frames, side = self.video, self.frames, max(64, int(self.screen.cget("height")) // 2 * 2)
        encoder = self.studio.tools / "ffmpeg.exe"
        sound = Path(self.sound_folder.name) / f"trecho{abs(hash((clip.start, clip.end, str(video))))}.wav"
        start, length = clip.start, clip.end - clip.start

        def work() -> None:
            made = subprocess.run([str(encoder), "-v", "error", "-nostdin", "-y", "-ss", f"{start:.3f}", "-t",
                                   f"{length:.3f}", "-i", str(video), "-map", "0:a:0?", "-ac", "2", "-ar", "44100", str(sound)],
                                  capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW).returncode == 0
            if token.is_set():
                return
            process = extra.start([encoder, "-v", "error", "-nostdin", "-re", "-ss", f"{start:.3f}", "-t", f"{length:.3f}",
                                   "-i", video, "-map", "0:V:0", "-vf",
                                   f"fps=12,scale={side}:{side}:force_original_aspect_ratio=decrease,"
                                   f"pad={side}:{side}:(ow-iw)/2:(oh-ih)/2", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            size, first = side * side * 3, True
            try:
                while not token.is_set():
                    data = process.stdout.read(size)
                    if len(data) < size:
                        break
                    if first and made and sound.is_file():
                        _sound(sound)
                    first = False
                    try:
                        frames.put((token, Image.frombytes("RGB", (side, side), data)), timeout=.5)
                    except Full:
                        pass
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait()
                process.stdout.close()

        Thread(target=work, daemon=True).start()

    def stop_play(self) -> None:
        if self.playing is not None:
            self.playing.set()
            self.playing = None
            _sound(None)

    # -- salvar e abrir ----------------------------------------------------
    def options(self) -> dict:
        return {"formato": self.shape.get(), "legenda": self.subtitles.get(),
                "qualidade": {"Alta": 18, "Média": 23, "Leve": 28}[self.quality.get()]}

    def save(self) -> None:
        self.read_titles()
        chosen = [clip for clip in self.found if clip.chosen]
        if not chosen or self.busy:
            return
        self.stop_play()
        root, video, options = self.studio.root, self.video, self.options()

        def work(report, progress, cancel):
            words = self.words
            if options["legenda"]:  # trechos sem fala ouvida (vídeo não analisado): ouve só eles
                words = heard(root, video, chosen, words, report, cancel)
            return words, clips.save(root, video, chosen, words, options, report, progress, cancel)

        self.run(work, self.saved_all, "Salvando…")

    def saved_all(self, result) -> None:
        self.words, made = result
        self.status.set(f"Pronto: {len(made)} {'vídeo salvo' if len(made) == 1 else 'vídeos salvos'} em {reels_places.said(self.studio.root, made[0]) if made else 'Cortados'}.")
        self.draw()

    def open_folder(self) -> None:
        import os

        folder = reels_places.videos(self.studio.root, "Cortados")
        folder.mkdir(exist_ok=True)
        os.startfile(folder)

    def open_in_cut(self, clip) -> None:
        cutter = self.cutter
        if self.busy or cutter is None:
            return
        if cutter.job is not None:
            self.status.set("O Cortar está ocupado. Espere terminar.")
            return
        self.read_titles()
        self.stop_play()
        root, video, options, words = self.studio.root, self.video, self.options(), self.words

        def work(report, progress, cancel):
            report("Preparando o trecho…")
            said = words
            if options["legenda"]:
                said = heard(root, video, [clip], words, report, cancel)
            return said, clips.look_for(root, video, clip, said, options)

        def done(result) -> None:
            self.words, look = result
            if getattr(cutter, "originals", None) != [video]:
                if cutter.pieces:
                    cutter.flush_draft()
                cutter.load_videos([video])
            self.hand_over(cutter, video, clip, look)

        self.run(work, done, "Preparando o trecho…")

    def hand_over(self, cutter, video, clip, look, tries: int = 0) -> None:
        if not (cutter.originals == [video] and cutter.ready()):
            if tries < 600:
                cutter.window.after(100, lambda: self.hand_over(cutter, video, clip, look, tries + 1))
            return
        cutter.use_clip(clip.start, clip.end, look)
        self.studio.show_page("cut")
        self.close()


def heard(root, video, chosen, words, report, cancel):
    """Completa a legenda dos trechos que ainda não foram ouvidos (por exemplo, os marcados à mão sem análise)."""
    missing = [(c.start, c.end) for c in chosen if not any(c.start <= w[0] < c.end for w in words)]
    if not missing:
        return words
    import reels_cut_speech as speech

    report("Ouvindo os trechos para a legenda…")
    try:
        found = speech.phrases(root, video, missing, progress=lambda done: None, cancel=cancel)
    except speech.Cancelled:
        raise
    except reels_cut.CutError:
        return words  # sem som ou sem o reconhecedor: salva sem legenda
    return sorted([*words, *(w for p in found for w in p.words)])


def _sound(path) -> None:
    try:
        import winsound

        winsound.PlaySound(str(path) if path else None, winsound.SND_ASYNC | winsound.SND_NODEFAULT if path else 0)
    except (ImportError, RuntimeError):
        pass


class FromClips:
    """O que os cortes automáticos põem na página "Cortar vídeo"."""

    def draw_clips_button(self, top) -> None:
        self.clips_button = self.studio.button(top, "Separar os melhores pedaços", self.open_clips, style="Bg.TButton")
        self.clips_button.pack(side="right", padx=(0, self.studio.px(8)))

    def open_clips(self) -> None:
        video = self.originals[0] if self.originals and len(self.originals) == 1 else None
        show(self.studio, video, self)

    def use_clip(self, start: float, end: float, look) -> None:
        """"Abrir este no Cortar": deixa só o trecho, com o formato e a legenda escolhidos. Dá para desfazer."""
        self.remember()
        self.pieces = [[a, b, keep] for a, b, keep in ((0.0, start, False), (start, end, True), (end, self.duration, False))
                       if b - a >= reels_cut.SHORTEST]
        self.chosen = next(i for i, piece in enumerate(self.pieces) if piece[2])
        self.ratio_var.set("9:16")
        self.frame_size, self.frame_pan = (1.0, (0.5, 0.5)) if look.fit == "blur" else (0.0, look.pan)
        self.frame_bg.set("blur")
        if look.captions:
            self.phrases, self.heard = list(look.captions), ((start, end),)
        self.change()
        self.show_captions()
        self.sync()
        self.player._pause()
        self.player._seek(start)
        self.status.set("Pronto para ajustar o trecho. Quando terminar, clique em Salvar.")

    def sync_extras(self) -> None:
        super().sync_extras()
        if not hasattr(self, "actions"):
            return
        if not hasattr(self, "post_button"):
            self.post_button = self.studio.button(self.actions, "Legenda do post", lambda: post_caption(
                self.studio, self.saved, self.status.set), style="Bg.TButton")
        if self.saved and self.job is None:
            self.post_button.pack(side="right", padx=(0, self.studio.px(8)))
        else:
            self.post_button.pack_forget()
