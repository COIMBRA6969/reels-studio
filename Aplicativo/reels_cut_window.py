"""Aba "Cortar vídeo" e lista das gravações da extensão Foco.

O corte em si é feito por ``reels_cut``; o vídeo original nunca é alterado.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from io import BytesIO
import json
import math
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
from threading import Event, Lock, Thread
import tempfile
import wave
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import traceback

from PIL import Image, ImageFilter, ImageOps

import reels_cut
import reels_cut_draft as draft
import reels_cut_extra as extra
import reels_cut_join as join
import reels_cut_layers as layers
import reels_cut_time as timing
from reels_cut_more import More
from reels_clips_window import FromClips
from reels_cut_art import Art
from reels_cut_censor import Censor
from reels_cut_overlay import Overlays
from reels_cut_studio import Extras
from reels_cut_tools import NO_POST, Tools
from reels_photo_send import SendError
from reels_strip import Flip, HIGH, Strip
import reels_formats
import reels_keys
import reels_photo_edit
import reels_places
import reels_preview
import reels_stickers as stickers
import reels_sheet
import reels_theme as theme

PREPARE_SUFFIXES = {".webm", ".mkv"}
VIDEO_TYPES = [("Vídeos", ("*.mp4", "*.mov", "*.mkv", "*.webm")), ("Todos os arquivos", "*.*")]
EMPTY_FOCO = "Os vídeos gravados com o Foco aparecem aqui."
STEP = 1 / 30  # um quadro de um vídeo a 30 quadros por segundo


def _clock(seconds: float) -> str:
    minutes, rest = divmod(max(0.0, seconds), 60)
    return f"{int(minutes)}:{rest:04.1f}".replace(".", ",")


def _message(error: Exception, fallback: str) -> str:
    return str(error) if isinstance(error, (reels_cut.CompareError, SendError)) else fallback


def _settings_path(root: Path) -> Path:
    folder = Path(root) / "Aplicativo"
    return (folder if folder.is_dir() else Path(root)) / "reels_corte.json"


def extra_folder(root: Path) -> Path | None:
    try:
        value = json.loads(_settings_path(root).read_text(encoding="utf-8"))["pasta"]
        return Path(value) if isinstance(value, str) and value else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def recorder(root: Path) -> Path:
    """O programa Foco, o gravador de tela. A caixa do instalador só controla os atalhos dele."""
    return Path(root) / "Aplicativo" / "foco_app.pyw"


def save_folder(root: Path, folder: Path) -> None:
    target = _settings_path(root)
    try:
        partial = target.with_suffix(".tmp")
        partial.write_text(json.dumps({"pasta": str(folder)}, ensure_ascii=False), encoding="utf-8")
        os.replace(partial, target)
    except OSError:
        pass


class RecordingList(tk.Frame):
    """Gravações da Foco, das mais novas para as mais antigas."""

    def __init__(self, parent, studio, on_choose, *, background=None):
        background = background or theme.CARD
        super().__init__(parent, bg=background)
        self.studio, self.on_choose = studio, on_choose
        px = studio.px
        self.items: list = []
        self.pictures: dict = {}
        self.results: Queue = Queue()
        self.ticket = None

        studio.label(self, "Gravações da tela", size=12, bg=background, bold=True).pack(anchor="w")
        buttons = tk.Frame(self, bg=background)
        buttons.pack(side="bottom", fill="x", pady=(px(8), 0))
        style = "Bg.Ghost.TButton" if background == theme.BG else "Ghost.TButton"
        studio.button(buttons, "Atualizar", self.refresh, style=style).pack(side="left")
        studio.button(buttons, "Outra pasta…", self.other_folder, style=style).pack(side="right")
        if recorder(studio.root).is_file():
            studio.button(self, "Gravar a tela agora", studio.record_screen,
                          style="Bg.TButton" if background == theme.BG else "TButton").pack(side="bottom", fill="x", pady=(px(8), 0))
        holder = tk.Frame(self, bg=theme.INPUT, highlightthickness=1, highlightbackground=theme.BORDER)
        holder.pack(fill="both", expand=True, pady=(px(8), 0))
        self.tree = ttk.Treeview(holder, style="Parts.Treeview", show="tree", selectmode="browse", height=3)
        self.tree.column("#0", width=px(220), minwidth=px(140), stretch=True)
        bar = ttk.Scrollbar(holder, command=self.tree.yview)
        bar.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True, padx=1, pady=1)
        self.tree.configure(yscrollcommand=theme.autoscroll(bar, self.tree))
        self.empty = studio.label(holder, EMPTY_FOCO, color=theme.MUTED, bg=theme.INPUT)
        self.empty.configure(justify="center", anchor="center")
        theme.autowrap(self.empty, margin=px(24))
        self.tree.bind("<Double-1>", lambda event: self.choose() if self.tree.identify_row(event.y) else None)
        self.tree.bind("<Return>", lambda _event: self.choose())
        # Voltou do gravador para cá: a gravação nova já aparece na lista.
        window = self.winfo_toplevel()
        self.back = window.bind("<FocusIn>", lambda event: self.returned(True) if event.widget is window else None, add="+")
        self.refresh()
        self.poll()

    def returned(self, again: bool = False) -> None:
        if again:  # um vídeo salvo há menos de 2 s ainda não entra na lista
            self.after(2500, self.returned)
        if self.winfo_exists() and self.winfo_ismapped() and (
                [item.path for item in self.found()] != [item.path for item in self.items]):
            self.refresh()

    def selected(self) -> Path | None:
        chosen = self.tree.selection()
        return self.items[int(chosen[0])].path if chosen else None

    def choose(self) -> None:
        path = self.selected()
        if path is not None:
            self.on_choose(path)

    def other_folder(self) -> None:
        folder = filedialog.askdirectory(parent=self.winfo_toplevel(), title="Pasta onde estão as gravações")
        if folder:
            save_folder(self.studio.root, Path(folder))
            self.refresh()

    def found(self) -> list:
        folders = reels_places.spread([reels_cut.downloads_folder(), *reels_places.recorded(self.studio.root)])
        extra = extra_folder(self.studio.root)
        if extra is not None:
            folders.append(extra)
        try:
            return reels_cut.recordings(folders)
        except OSError:
            return []

    def refresh(self) -> None:
        self.items = self.found()
        self.tree.delete(*self.tree.get_children())
        for index, item in enumerate(self.items):
            date = datetime.fromtimestamp(item.when).strftime("%d/%m/%Y às %H:%M")
            size = f"{item.size / 1_048_576:.1f} MB".replace(".", ",")
            self.tree.insert("", "end", iid=str(index), text=f"  {date}\n  {size}",
                             image=self.pictures.get(item.path) or "")
        if self.items:
            self.empty.place_forget()
            self.tree.selection_set("0")
        else:
            self.empty.place(relx=.5, rely=.5, anchor="center", relwidth=.92)
        self.load_pictures()

    def load_pictures(self) -> None:
        wanted = [item.path for item in self.items if item.path not in self.pictures]
        encoder = self.studio.tools / "ffmpeg.exe"
        results = self.results
        ticket = self.ticket = object()

        def work() -> None:
            for path in wanted:
                if ticket is not self.ticket:
                    return
                try:
                    data = subprocess.run(
                        [str(encoder), "-v", "error", "-nostdin", "-i", str(path), "-map", "0:v:0", "-frames:v", "1",
                         "-vf", "scale=160:-2", "-f", "image2pipe", "-c:v", "png", "-"],
                        capture_output=True, timeout=30, check=True, stdin=subprocess.DEVNULL,
                        creationflags=subprocess.CREATE_NO_WINDOW).stdout
                except (OSError, subprocess.SubprocessError):
                    continue
                results.put((path, data))

        if wanted:
            Thread(target=work, daemon=True).start()

    def poll(self) -> None:
        if not self.winfo_exists():
            return
        try:
            while True:
                path, data = self.results.get_nowait()
                from PIL import Image, ImageOps
                try:
                    with Image.open(BytesIO(data)) as opened:
                        picture = ImageOps.fit(opened.convert("RGB"), (self.studio.px(64), self.studio.px(48)))
                except (OSError, ValueError, SyntaxError):
                    continue
                self.pictures[path] = theme.photo(self.studio.window, picture.convert("RGBA"))
                for index, item in enumerate(self.items):
                    if item.path == path and self.tree.exists(str(index)):
                        self.tree.item(str(index), image=self.pictures[path])
        except Empty:
            pass
        self.after(150, self.poll)


def fitted(image: Image.Image, look: reels_cut.Look, bounds: tuple[int, int], base: tuple[int, int]) -> Image.Image:
    """Um vídeo juntado de outro tamanho, dentro do quadro que o primeiro vídeo define (``base``)."""
    if look.turns or look.flip:
        image = reels_photo_edit.turned(image, reels_photo_edit.Edits(turns=look.turns, flip=look.flip))
    wide, tall = reels_cut.layout(*base, look)[:2]
    scale = min(bounds[0] / wide, bounds[1] / tall)
    if look.ratio == "original":
        scale = min(1.0, scale)
    size = max(2, round(wide * scale)), max(2, round(tall * scale))
    if abs(image.width * size[1] / (image.height * size[0]) - 1) < .01:
        return image.resize(size, Image.Resampling.BILINEAR)
    if look.join_fit == "cover":
        return ImageOps.fit(image, size, Image.Resampling.BILINEAR)
    small = max(8, size[0] // 8), max(8, size[1] // 8)
    back = ImageOps.fit(image, small, Image.Resampling.BILINEAR).filter(ImageFilter.GaussianBlur(3))
    back = back.resize(size, Image.Resampling.BILINEAR)
    inner = ImageOps.contain(image, size, Image.Resampling.BILINEAR)
    back.paste(inner, ((size[0] - inner.width) // 2, (size[1] - inner.height) // 2))
    return back


def picture_only(image: Image.Image, source: tuple[int, int]) -> Image.Image:
    """O reprodutor completa o quadro com um filete preto; no formato escolhido ele apareceria."""
    factor = min(image.width / source[0], image.height / source[1])
    used = [min(limit, max(2, int(length * factor / 2) * 2)) for length, limit in zip(source, image.size)]
    if used == list(image.size):
        return image
    left, top = ((limit - part) // 4 * 2 for limit, part in zip(image.size, used))
    return image.crop((left, top, left + used[0], top + used[1]))


def framed_image(image: Image.Image, look: reels_cut.Look, bounds, source, first) -> Image.Image:
    """O enquadramento escolhido, com a mesma conta do vídeo salvo."""
    if look.turns or look.flip:
        image = reels_photo_edit.turned(image, reels_photo_edit.Edits(turns=look.turns, flip=look.flip))
    (wide, tall), (x, y, cw, ch), (vw, vh), (left, top) = reels_cut.placement(source, first, look)
    scale = min(bounds[0] / wide, bounds[1] / tall)
    size = max(2, round(wide * scale)), max(2, round(tall * scale))
    width, height = source[::-1] if look.turns % 2 else source
    across, down = image.width / width, image.height / height
    box = x * across, y * down, (x + cw) * across, (y + ch) * down
    inner = max(1, round(vw * scale)), max(1, round(vh * scale))
    scene = image.resize(inner, Image.Resampling.BILINEAR, box=box)
    if (vw, vh) == (wide, tall):
        return scene if scene.size == size else scene.resize(size, Image.Resampling.BILINEAR)
    if look.fit in ("black", "white"):
        back = Image.new("RGB", size, look.fit)
    else:
        small = max(8, size[0] // 8), max(8, size[1] // 8)
        back = ImageOps.fit(image, small, Image.Resampling.BILINEAR).filter(ImageFilter.GaussianBlur(3))
        back = back.resize(size, Image.Resampling.BILINEAR)
    back.paste(scene, (round(left * scale), round(top * scale)))
    return back


def preview_image(image: Image.Image, look: reels_cut.Look, bounds: tuple[int, int], base=None,
                  real=None) -> Image.Image:
    """O quadro da prévia como vai sair no vídeo: giro, espelho, formato e filtro."""
    if reels_cut.framed(look):
        image = framed_image(image, look, bounds, *real)
        image = reels_cut.tinted(image, look)
        return image
    if base is not None:
        image = fitted(image, look, bounds, base)
        image = reels_cut.tinted(image, look)
        return image
    if look.turns or look.flip:
        image = reels_photo_edit.turned(image, reels_photo_edit.Edits(turns=look.turns, flip=look.flip))
    width, height = image.size
    wide, tall, inner_wide, inner_tall = reels_cut.layout(*((height, width) if look.turns % 2 else (width, height)), look)
    scale = min(bounds[0] / wide, bounds[1] / tall)
    if look.ratio == "original":
        scale = min(1.0, scale)
    size = max(2, round(wide * scale)), max(2, round(tall * scale))
    if look.ratio != "original" and look.fit == "blur":
        small = max(8, size[0] // 8), max(8, size[1] // 8)
        back = ImageOps.fit(image, small, Image.Resampling.BILINEAR).filter(ImageFilter.GaussianBlur(3))
        back = back.resize(size, Image.Resampling.BILINEAR)
        inner = max(2, round(inner_wide * scale)), max(2, round(inner_tall * scale))
        back.paste(image.resize(inner, Image.Resampling.BILINEAR), ((size[0] - inner[0]) // 2, (size[1] - inner[1]) // 2))
        image = back
    elif size != image.size or (wide, tall) != image.size:
        if look.ratio != "original":
            wide, tall = reels_cut.crop_box(width, height, reels_photo_edit.ratio_of(look.ratio))
        left, top = (width - wide) / 2, (height - tall) / 2
        image = image.resize(size, Image.Resampling.BILINEAR, box=(left, top, left + wide, top + tall))
    image = reels_cut.tinted(image, look)  # sem a vinheta, igual ao vídeo salvo
    return image


class _Nothing:
    """A linha do tempo daqui substitui a barra deslizante do reprodutor."""

    def configure(self, **_options):
        pass

    def set(self, _value):
        pass


class Player(reels_preview._Preview):
    """O reprodutor da prévia, desenhado dentro de outra janela."""

    def __init__(self, owner: "CutPage", holder: tk.Frame, paths):
        self.owner, self.holder = owner, holder
        self.window = owner.window
        self.paths = [Path(item) for item in paths]
        self.path = self.paths[0]
        self.clips: list = []  # com vídeos juntados: (vídeo, medidas da prévia dele)
        self.current = 0
        self.encoder = owner.studio.tools / "ffmpeg.exe"
        self.inspector = owner.studio.tools / "ffprobe.exe"
        self.on_trim, self.initial_start, self.initial_end = None, 0.0, None
        self.closed = Event()
        self.process_lock, self.processes = Lock(), set()
        self.threads, self.events = [], Queue()
        self.media = self.audio = self.stream = self.pending_frame = self.photo = self.seek_after = None
        self.last = self.shown_size = None
        self.audio_ready = self.audio_active = self.playing = self.pending_play = self.have_frame = False
        self.generation = 0
        self.position = self.trim_start = self.trim_end = self.clock_start = self.play_from = 0.0
        self.setting_slider = self.resume_after_seek = self.dragging = False
        self.temporary = tempfile.TemporaryDirectory(prefix="previa_")
        self.folder = Path(self.temporary.name)
        holder.update_idletasks()
        self.bounds = (max(240, holder.winfo_width()), max(140, holder.winfo_height()))
        self.canvas = tk.Canvas(holder, width=1, height=1, background="black", highlightthickness=0)
        self.canvas.place(relx=.5, rely=.5, anchor="center")
        self.image_item = self.canvas.create_image(0, 0, anchor="nw")
        self.canvas.bind("<Button-1>", lambda event: owner.drag_text(event, True))
        self.canvas.bind("<B1-Motion>", lambda event: owner.drag_text(event, False))
        self.canvas.bind("<MouseWheel>", owner.wheel)
        self.canvas.bind("<ButtonRelease-1>", owner.drop_area, add="+")
        owner.lens.place(relx=1, rely=1, x=-owner.studio.px(6), y=-owner.studio.px(6), anchor="se")
        owner.lens.lift()
        owner.compare_label.place(relx=0, rely=1, x=owner.studio.px(6), y=-owner.studio.px(6), anchor="sw")
        owner.compare_label.lift()
        self.slider = self.range_label = _Nothing()
        self.play_button, self.sound_button = owner.play_button, owner.sound_button
        self.sound, self.status, self.time_label = owner.sound, owner.player_note, owner.time_text
        self.status.set("Abrindo vídeo…")
        self._thread(self._load)
        self.tick_after = self.window.after(20, self._tick)
        self.fit_after = None
        self.resized = holder.bind("<Configure>", self._resize, add="+")

    # -- vídeos juntados ----------------------------------------------------
    def _load(self):
        if len(self.paths) == 1:
            super()._load()
            return
        try:
            sources = reels_cut.sources_of(self.owner.studio.root, self.paths[0], self.paths[1:])
            self.video = sources[0].facts["video"]
            clips = []
            total = sources[-1].offset + sources[-1].seconds
            sounding = any(source.facts["audio"] for source in sources)
            for source in sources:
                video = source.facts["video"]
                width, height = reels_preview._preview_dimensions(video, *self.bounds)
                color = reels_preview._color_filter(self.encoder, video, source.path.name)
                clips.append((source, reels_preview._Media(total, width, height, sounding, color)))
            if self.closed.is_set():
                return
            self.clips = clips
            self.events.put(("loaded", clips[0][1]))
        except Exception as exc:
            self.events.put(("fatal", str(exc)))
            return
        if not sounding:
            return
        try:
            audio = self.folder / "audio.wav"
            with wave.open(str(audio), "wb") as out:
                out.setnchannels(2)
                out.setsampwidth(2)
                out.setframerate(48000)
                for source, _media in clips:
                    size = round(source.seconds * 48000) * 4
                    data = b""
                    if source.facts["audio"]:
                        data = self._run([str(self.encoder), "-hide_banner", "-loglevel", "error", "-nostdin", "-i",
                                          str(source.path), "-map", "0:a:0", "-af", "aresample=48000:async=1:first_pts=0",
                                          "-ac", "2", "-f", "s16le", "-"], 300)
                    out.writeframes(data[:size].ljust(size, b"\0"))
            self.events.put(("audio", audio))
        except Exception:
            self.events.put(("audio_error", None))

    def base_media(self):
        return self.clips[0][1] if self.clips else self.media

    def color_of(self, index: int) -> str:
        return self.clips[index][1].color if self.clips else self.media.color

    def _switch(self, position: float) -> None:
        if self.clips:
            self.current = join.locate([source for source, _ in self.clips], position)[0]
            self.media = self.clips[self.current][1]

    def _seek(self, position, resume=False):
        if self.media is not None and not self.closed.is_set():
            self._pause()  # antes de trocar de vídeo, guarda onde estava
            self.last = None
            self._switch(min(max(0.0, float(position)), self.media.duration))
        super()._seek(position, resume)

    def _follow(self) -> None:
        """Tocando: chegou no vídeo seguinte, o som continua e a imagem troca de arquivo."""
        if not (self.clips and self.playing) or self.stream is None:
            return
        if join.locate([source for source, _ in self.clips], self.position)[0] != self.current:
            self.stream.stop()
            self.generation += 1
            self.pending_frame, self.last = None, None
            self._switch(self.position)
            self.stream = reels_preview._Frames(self, self.position, self.generation)

    def _resize(self, _event=None) -> None:
        """A janela mudou de tamanho: espera ela parar e refaz a prévia do tamanho certo."""
        if not self.closed.is_set():
            if self.fit_after is not None:
                self.window.after_cancel(self.fit_after)
            self.fit_after = self.window.after(250, self._fit)

    def _fit(self) -> None:
        self.fit_after = None
        if self.closed.is_set() or self.media is None:
            return
        if self.owner.job is not None or self.owner.talk is not None:
            self._resize()
            return
        bounds = (max(240, self.holder.winfo_width()), max(140, self.holder.winfo_height()))
        if bounds == self.bounds or not self.holder.winfo_ismapped():
            return
        self.bounds = bounds
        if self.clips:
            position = self._now() if self.playing else self.position
            playing = self.playing or self.pending_play
            self._pause()
            self.clips = [(source, replace(media, **dict(zip(("width", "height"), reels_preview._preview_dimensions(
                source.facts["video"], *bounds))))) for source, media in self.clips]
            self.media = self.clips[self.current][1]
            self._seek(position, resume=playing)
            return
        width, height = reels_preview._preview_dimensions(self.video, *bounds)
        if (width, height) == (self.media.width, self.media.height):
            self.redraw()
            return
        playing = self.playing or self.pending_play
        position = self._now() if self.playing else self.position
        self._pause()
        self.media, self.last = replace(self.media, width=width, height=height), None
        self._seek(position, resume=playing)

    def _loaded(self, media):
        super()._loaded(media)
        self._resize()
        self.owner.loaded(media.duration)

    def _pause(self, *args, **kwargs):
        super()._pause(*args, **kwargs)
        if not self.closed.is_set() and getattr(self.owner, "player", None) is self:
            self.owner.draw_handles()

    def _update_slider(self):
        super()._update_slider()
        self.owner.draw()

    def _show(self, data):
        self.last = data
        owner = self.owner
        look = owner.look
        size = self.media.width, self.media.height
        base = None
        if self.clips and self.clips[self.current][0].size != self.clips[0][0].size:
            base = self.clips[0][0].size
        elif self.clips and size != (self.clips[0][1].width, self.clips[0][1].height):
            base = self.clips[0][0].size
        self._compose(data, size, base, owner.final_time(self.position) if owner.pieces and owner.sources else 0.0)

    def show_played(self, data):
        """Quadro do "Gravar minha voz" e do "Ouvir": o vídeo como vai ficar."""
        media = self.base_media()
        current, self.media = self.media, media
        self._compose(data, (media.width, media.height), None, self.owner.talk["moment"])
        self.media = current

    def _compose(self, data, size, base, moment):
        owner = self.owner
        look = owner.look
        if look.filter not in reels_photo_edit.FILTERS:  # apagado enquanto o vídeo estava aberto
            owner.filter_var.set("Original")
            owner.look = look = replace(look, filter="Original")
        words = owner.shown_texts()
        pasted = owner.shown_stickers(moment) if owner.stickers else []
        spoken = owner.shown_caption()
        effects = owner.effects_on()
        left, top, near = owner.view_box()
        real = None
        if reels_cut.framed(look) and owner.sources:
            first = owner.sources[0].size
            real = (owner.sources[self.current].size if self.clips and not owner.talk else first), first
        comparing = owner.comparing and not owner.picking
        plain = near == 1 and not comparing and (owner.picking or base is None and not (
            look.area or words or pasted or spoken or effects or owner.insets or look.moves or look.imagefx or look.turns or look.flip or look.ratio != "original"
            or reels_cut.colored(look)))
        if not plain and owner.picking:  # escolhendo a cor: o quadro original, só mais perto
            image = Image.frombuffer("RGB", size, data, "raw", "RGB", 0, 1)
        elif not plain:
            image = Image.frombuffer("RGB", size, data, "raw", "RGB", 0, 1)
            before = None
            if comparing:  # o original, com o mesmo giro e enquadramento, sem os outros ajustes
                before = image
                if (look.area or look.ratio != "original") and owner.sources:
                    before = picture_only(before, owner.sources[self.current if self.clips and not owner.talk else 0].size)
                before = preview_image(before, replace(look, filter="Original", tone=()), self.bounds, base, real)
            if effects:
                image = owner.with_effects(image)
            if (look.area or look.ratio != "original") and owner.sources:
                image = picture_only(image, owner.sources[self.current if self.clips and not owner.talk else 0].size)
            image = preview_image(image, look, self.bounds, base, real)
            image = owner.art_on_preview(image, moment)
            if before is not None and before.size != image.size:
                image = image.resize(before.size, Image.Resampling.BILINEAR)
            if pasted or words or owner.insets:
                image = owner.paint(image, moment, pasted, words)
            if spoken:
                image = layers.over(image, spoken, owner.caption_style)
            if before is not None:
                if before.size != image.size:
                    before = before.resize(image.size, Image.Resampling.BILINEAR)
        if not plain:
            if comparing:  # à esquerda da linha, o antes
                image = image.copy()
                edge = round(image.width * min(1.0, left + owner.divide / near))
                image.paste(before.crop((0, 0, edge, image.height)), (0, 0))
            if near > 1:
                box = left * image.width, top * image.height, (left + 1 / near) * image.width, (top + 1 / near) * image.height
                image = image.resize(image.size, Image.Resampling.BILINEAR, box=box)
            size = image.size
        if size != self.shown_size:
            self.shown_size = size
            self.canvas.configure(width=size[0], height=size[1])
        if plain:
            super()._show(data)
            owner.draw_guide()
            return
        header = f"P6\n{size[0]} {size[1]}\n255\n".encode("ascii")
        self.photo = tk.PhotoImage(master=self.window, data=header + image.tobytes(), format="PPM")
        self.canvas.itemconfigure(self.image_item, image=self.photo)
        self.have_frame = True
        owner.draw_guide()

    def redraw(self) -> None:
        """Mostra o mesmo quadro de novo, depois de mudar um ajuste."""
        if self.last is not None and self.media is not None:
            shown = self.have_frame
            self._show(self.last)
            self.have_frame = shown

    def _spawn(self, command, **options):
        if self.clips and "-ss" in command and "rawvideo" in command:  # o ponto é o do vídeo da vez
            source = self.clips[self.current][0]
            command = list(command)
            at = command.index("-ss")
            local = float(command[at + 1]) - source.offset
            command[at + 1] = f"{min(max(0.0, local), max(0.0, source.seconds - .07)):.6f}"
            command[command.index("-i") + 1] = str(source.path)
        return extra.tame(super()._spawn(command, **options))

    def _tick(self):
        super()._tick()
        if not self.closed.is_set():
            self._follow()
        # Parada e com o quadro na tela, a prévia quase não usa o processador.
        if not self.closed.is_set() and self.have_frame and self.audio_ready and not (self.playing or self.pending_play):
            self.window.after_cancel(self.tick_after)
            self.tick_after = self.window.after(150, self._tick)

    sliding = False

    def slide(self, position: float) -> None:
        """A linha está sendo arrastada: mostra na hora o quadro leve deste ponto; o nítido vem ao soltar."""
        if self.media is None or self.closed.is_set():
            return
        if not self.sliding:
            self._pause()
            self.sliding = True
            if self.stream is not None:
                self.stream.stop()
        self._switch(position)
        self.position = position
        self._update_slider()
        found = self.owner.flip.at(position) if self.owner.flip is not None else None
        if found is not None:
            self._show(found.resize((self.media.width, self.media.height), Image.Resampling.BILINEAR).tobytes())
        elif self.have_frame or self.stream is None or self.stream.ended or time.monotonic() - self.slid > 1.5:
            self.slid = time.monotonic()  # sem o quadro leve ainda: lê o de verdade, um por vez
            self._seek(position)

    slid = 0.0

    def seek(self, position: float) -> None:
        self._seek(position, resume=self.playing or self.pending_play)

    def close(self):
        if self.closed.is_set():
            return
        self.closed.set()
        self.holder.unbind("<Configure>", self.resized)
        for timer in (getattr(self, "tick_after", None), self.seek_after, self.fit_after):
            if timer is not None:
                try:
                    self.window.after_cancel(timer)
                except tk.TclError:
                    pass
        if self.audio is not None:
            self.audio.close()
        if self.stream is not None:
            self.stream.stop()
        with self.process_lock:
            for process in self.processes:
                try:
                    process.kill()
                except OSError:
                    pass
        try:
            self.canvas.destroy()
        except tk.TclError:
            pass
        self.photo = self.last = None  # a imagem é solta aqui, na linha da tela, e não numa linha de trabalho

        def cleanup():
            deadline = time.monotonic() + 8
            for thread in self.threads:
                thread.join(timeout=max(0, deadline - time.monotonic()))
            for _attempt in range(4):
                try:
                    self.temporary.cleanup()
                    break
                except OSError:
                    time.sleep(0.15)

        Thread(target=cleanup, daemon=False).start()


class CutPage(FromClips, Censor, Art, Overlays, Extras, More, Tools):
    def __init__(self, studio, page: tk.Frame):
        self.studio = studio
        px = studio.px
        self.area, self.area_before, self.area_start, self.choosing_area = (), (), None, False  # só um canto do vídeo
        self.strip: Strip | None = None
        self.flip = None  # os quadros leves de arrastar a linha
        self.view_from, self.view_span = 0.0, 0.0  # pedaço da barra que aparece; 0 = o vídeo inteiro
        self.player: Player | None = None
        self.source: Path | None = None
        self.saved: Path | None = None
        self.duration = 0.0
        self.pieces: list[list] = []  # [início, fim, fica]
        self.history: list[dict] = []  # o "Desfazer"
        self.redo_stack: list[dict] = []  # e o "Refazer"
        self.chosen = 0
        self.dirty = False
        self.look = reels_cut.Look()
        self.warnings: list = []  # cortes no meio de fala, esperando a pessoa decidir
        self.asked_parts = 0  # o aviso veio de "Salvar em partes"
        self.saved_all: list = []
        self.wanted_post: str | None = None  # pedido antes de o vídeo terminar de abrir
        self.job: str | None = None
        self.events: Queue = Queue()
        self.start_more()
        self.start_extras()
        self.start_overlays()
        self.start_art()
        self.start_censor()
        self.resume_warning = ""

        window = self.window = page

        top = tk.Frame(window, bg=theme.BG)
        top.pack(side="top", fill="x", padx=px(16), pady=(px(12), px(8)))
        self.open_button = studio.button(top, "Escolher vídeo", self.pick, style="Bg.TButton")
        self.open_button.pack(side="right")
        self.draw_clips_button(top)
        studio.label(top, "Cortar vídeo", size=16, bg=theme.BG, bold=True).pack(side="left")
        self.name_text = tk.StringVar(master=window, value="O vídeo original nunca é alterado.")
        studio.flow(top, variable=self.name_text, bg=theme.BG).pack(side="left", fill="x", expand=True,
                                                                    padx=(px(12), px(12)))

        foot = tk.Frame(window, bg=theme.BG)
        foot.pack(side="bottom", fill="x", padx=px(16), pady=(px(4), px(12)))
        self.status = tk.StringVar(master=window, value="Escolha um vídeo ou uma gravação da tela.")
        self.status_label = studio.flow(foot, variable=self.status, color=theme.TEXT, bg=theme.BG, bold=True)
        self.status_label.pack(fill="x")
        self.progress = ttk.Progressbar(foot, mode="determinate", style="Horizontal.TProgressbar", maximum=100)
        actions = self.actions = tk.Frame(foot, bg=theme.BG)
        actions.pack(fill="x", pady=(px(8), 0))
        self.total_text = tk.StringVar(master=window)
        studio.label(actions, variable=self.total_text, color=theme.MUTED, bg=theme.BG).pack(side="left")
        self.save_button = studio.button(actions, "Salvar vídeo cortado", self.save, style="Bg.Primary.TButton")
        self.use_button = studio.button(actions, "Usar no meu Reel", self.use, style="Bg.Primary.TButton")
        self.folder_button = studio.button(actions, "Abrir pasta", self.open_folder, style="Bg.TButton")
        self.again_button = studio.button(actions, "Cortar outro", self.another, style="Bg.TButton")
        self.fix_button = studio.button(actions, "Ajustar sozinho", self.fix_cuts, style="Bg.TButton")
        self.cancel_button = studio.button(actions, "Cancelar", self.cancel_captions, style="Bg.TButton")
        self.send_button = studio.button(actions, "Mandar", self.send, style="Bg.TButton")
        theme.tooltip(self.send_button, "Cria um arquivo para outra pessoa continuar editando no Reels Studio.")
        self.anyway_button = studio.button(actions, "Salvar assim mesmo", lambda: self.save(anyway=True, parts=self.asked_parts),
                                           style="Bg.Primary.TButton")

        body = tk.Frame(window, bg=theme.BG)
        body.pack(fill="both", expand=True, padx=px(16))
        side = tk.Frame(body, bg=theme.BG, width=px(376))  # a mesma largura do "Editar foto"
        side.pack(side="right", fill="y", padx=(px(12), 0))
        side.pack_propagate(False)
        # A coluna mostra as gravações; com um vídeo aberto, mostra os ajustes dele.
        self.list_pane = tk.Frame(side, bg=theme.BG)
        self.recordings = RecordingList(self.list_pane, studio, self.open_video, background=theme.BG)
        studio.button(self.list_pane, "Abrir a gravação", self.recordings.choose, style="Bg.TButton").pack(
            side="bottom", fill="x", pady=(px(8), 0))  # antes da lista, para não ser cortado em tela baixa
        self.recordings.pack(fill="both", expand=True)
        self.draw_drafts(self.list_pane)
        self.list_pane.pack(fill="both", expand=True)
        self.adjust_box = tk.Frame(side, bg=theme.BG)
        self.adjust_top = tk.Frame(self.adjust_box, bg=theme.BG)  # fica parado: a rede e as abas
        self.adjust_top.pack(side="top", fill="x")
        self.adjust_pane = theme.ScrollPage(self.adjust_box)
        self.adjust_pane.pack(side="top", fill="both", expand=True)
        self.draw_adjustments(self.adjust_pane.inner)

        editor = tk.Frame(body, bg=theme.BG)
        editor.pack(side="left", fill="both", expand=True)

        def row():
            frame = tk.Frame(editor, bg=theme.BG)
            return frame

        timeline_row, edits, controls = row(), row(), row()
        timeline_row.pack(side="bottom", fill="x", pady=(px(6), 0))
        edits.pack(side="bottom", fill="x", pady=(px(6), 0))
        controls.pack(side="bottom", fill="x", pady=(px(8), 0))

        self.tools: list = []

        def button(text, action, column, picture, tip):
            """Desenho em cima e uma palavra embaixo, como nos outros editores."""
            made = studio.button(edits, text, action, style="Bg.Tool.TButton")
            made.grid(row=0, column=column, sticky="ew", padx=(0 if column == 0 else px(4), 0))
            edits.grid_columnconfigure(column, weight=1, uniform="cortes")
            theme.iconed(made, picture, size=17)
            made.configure(compound="top")
            theme.tooltip(made, tip)
            self.tools.append(made)
            return made

        self.split_button = button("Dividir", self.split, 0, "cut", "Corta o vídeo em dois no ponto da linha branca.")
        self.remove_button = button("Apagar", self.toggle_piece, 1, "delete", "Tira o pedaço marcado de vermelho. Dá para trazer de volta.")
        self.speed_button = button("Velocidade", self.speed_menu, 2, "speed", "Deixa o pedaço marcado mais rápido ou mais lento.")
        self.undo_button = button("Desfazer", self.undo, 5, "undo", "Volta o último passo.")
        self.head_button = button("Tirar antes", self.drop_start, 3, "before", "Tira tudo o que vem antes da linha branca.")
        self.tail_button = button("Tirar depois", self.drop_end, 4, "after", "Tira tudo o que vem depois da linha branca.")

        self.back_button = studio.button(controls, "‹ 1 quadro", lambda: self.step(-STEP), style="Bg.Ghost.TButton")
        self.back_button.pack(side="left")
        self.play_button = studio.button(controls, "Reproduzir", self.toggle, style="Bg.TButton")
        self.play_button.pack(side="left", padx=px(6))
        self.next_button = studio.button(controls, "1 quadro ›", lambda: self.step(STEP), style="Bg.Ghost.TButton")
        self.next_button.pack(side="left")
        self.tools.extend((self.back_button, self.play_button, self.next_button))
        self.sound = tk.BooleanVar(master=window, value=True)
        self.sound_button = ttk.Checkbutton(controls, text="Som", variable=self.sound, style="Bg.TCheckbutton",
                                            command=lambda: self.player and self.player._sound_changed())
        self.sound_button.pack(side="left", padx=(px(12), 0))
        self.time_text = tk.StringVar(master=window)
        studio.label(controls, variable=self.time_text, bg=theme.BG).pack(side="right")
        self.keys_button = studio.button(controls, "Atalhos", self.show_shortcuts, style="Bg.Ghost.TButton")
        self.keys_button.pack(side="right", padx=(0, px(8)))

        self.timeline = tk.Canvas(timeline_row, height=px(HIGH + 16), bg=theme.BG, highlightthickness=0, cursor="hand2")
        self.timeline.pack(fill="x")
        self.slide = ttk.Scrollbar(timeline_row, orient="horizontal", command=self.slide_view)
        self.timeline.bind("<MouseWheel>", self.zoom_view)
        self.timeline.bind("<Button-3>", self.piece_menu)
        for number in (2, 3):
            self.timeline.bind(f"<B{number}-Motion>", self.pull_view)
        self.timeline.bind("<Button-2>", lambda event: setattr(self, "pull_at", event.x))
        self.pull_at, self.pulled = 0, False
        self.timeline.bind("<ButtonRelease-3>", self.show_piece_menu)
        self.timeline.bind("<Button-1>", lambda event: self.click(event.x, select=True))
        self.timeline.bind("<B1-Motion>", lambda event: self.click(event.x, select=False))
        self.timeline.bind("<ButtonRelease-1>", lambda _event: self.end_slide())
        self.timeline.bind("<Configure>", lambda _event: self.draw())
        self.timeline.bind("<<ReelsTheme>>", lambda _event: (self.timeline.configure(bg=theme.BG), self.draw()))

        self.player_note = tk.StringVar(master=window)
        note = studio.flow(editor, variable=self.player_note, bg=theme.BG)
        note.pack(side="bottom", fill="x", pady=(px(4), 0))

        def compact(*_changed) -> None:
            # Em tela baixa, a dica de teclado cede lugar ao vídeo; avisos continuam aparecendo.
            text = self.player_note.get()
            low = window.winfo_height() < px(520)
            if not text or (low and text.startswith("Espaço")):
                note.pack_forget()
            elif not note.winfo_manager():
                note.pack(side="bottom", fill="x", pady=(px(4), 0), before=self.holder)

        self.player_note.trace_add("write", compact)
        window.bind("<Configure>", lambda event: compact() if event.widget is window else None, add="+")
        self.holder = tk.Frame(editor, bg="black", width=px(300), height=px(160))
        self.holder.pack(fill="both", expand=True)
        self.holder.pack_propagate(False)
        self.invite = tk.Label(self.holder, text="Escolha um vídeo para começar", bg="black", fg="#c9c9d1",
                               font=theme.BODY)
        self.invite.place(relx=.5, rely=.5, anchor="center")
        self.draw_lens()

        self.keys = reels_keys.Keys(studio.window, studio.root, "corte", {
            "tocar": self.toggle, "volta": lambda: self.step(-STEP), "avanca": lambda: self.step(STEP), "volta1": lambda: self.step(-1),
            "avanca1": lambda: self.step(1), "dividir": self.split, "tirar": self.toggle_piece, "antes": lambda: self.trim_piece(True),
            "depois": lambda: self.trim_piece(False), "desfazer": self.undo, "refazer": self.redo}, self.shortcut)

        self.sync()
        self.refresh_drafts()
        self.poll()

    def leave(self) -> None:
        if self.job is None and not self.keep_changes():
            self.another()

    def show_side(self, adjusting: bool) -> None:
        wanted, other = (self.adjust_box, self.list_pane) if adjusting else (self.list_pane, self.adjust_box)
        other.pack_forget()
        wanted.pack(fill="both", expand=True)

    def shortcut(self, event, action) -> str | None:
        """Os atalhos só valem com a aba aberta e fora de campos de texto."""
        widget = event.widget
        if not self.window.winfo_ismapped() or not isinstance(widget, tk.Misc):
            return None
        kind = widget.winfo_class()
        if kind in {"Entry", "TEntry", "Text", "Spinbox", "TSpinbox", "TCombobox"} or kind in {"TButton", "TCheckbutton", "TRadiobutton", "TScale"} \
                and event.keysym in {"space", "Return", "Left", "Right", "Up", "Down"}:  # estas teclas são do próprio botão
            return None
        action()
        return "break"

    def shown(self) -> None:
        self.recordings.refresh()
        self.refresh_drafts()
        self.window.focus_set()

    def hidden(self) -> None:
        self.stop_voice()  # saiu da aba: o microfone para na hora
        self.flush_draft()
        if self.player is not None:
            self.player._pause()

    def alive(self) -> bool:
        return bool(self.window.winfo_exists())

    # -- abrir -----------------------------------------------------------
    def pick(self) -> None:
        name = filedialog.askopenfilename(parent=self.window, title="Escolha o vídeo para cortar", filetypes=VIDEO_TYPES)
        if name:
            self.open_video(Path(name))

    def keep_changes(self) -> bool:
        """Verdadeiro quando não deu para guardar o trabalho e a pessoa não quer perdê-lo."""
        if self.flush_draft():
            return False
        return self.dirty and not messagebox.askyesno(
            "Cortar vídeo", "Não consegui guardar o que você fez. Descartar mesmo assim?", parent=self.window)

    def open_video(self, path: Path) -> None:
        if self.job is not None or self.keep_changes():
            return
        path = Path(path)
        saved = draft.path_for(self.studio.root, path)
        if draft.load(saved) and messagebox.askyesno(
                "Continuar depois", "Você já estava mexendo neste vídeo. Continuar de onde parou?\n\n"
                "Se escolher Não, começa do zero.", parent=self.window):
            self.resume(saved)
            return
        self.load_videos([path])

    def load_videos(self, paths, state: dict | None = None) -> None:
        if self.job is not None or (state is not None and self.keep_changes()):
            return
        self.reset()
        root = self.studio.root
        self.restore = state

        def work(report, progress):
            copies = []
            try:
                for path in paths:
                    copies.append(reels_cut.open_copy(root, path))
                sources = reels_cut.sources_of(root, copies[0], copies[1:]) if len(copies) > 1 else None
            except BaseException:
                for copy in copies:
                    reels_cut.discard_copy(root, copy)
                raise
            return paths, copies, sources

        self.start("open", "Abrindo o vídeo…", work)

    def reset(self) -> None:
        self.release()
        if self.strip is not None:
            self.strip.close()
            self.strip = None
        if self.flip is not None:
            self.flip.close()
            self.flip = None
        self.view_from, self.view_span = 0.0, 0.0
        self.source = self.saved = None
        self.originals, self.paths, self.sources, self.restore = [], [], [], None
        self.draft_path, self.kept_state, self.resume_warning = None, None, ""
        self.duration, self.pieces, self.history, self.chosen, self.dirty = 0.0, [], [], 0, False
        self.redo_stack = []
        self.look, self.warnings, self.wanted_post = reels_cut.Look(), [], None
        self.set_controls()
        self.clear_extras()
        self.show_side(False)
        self.name_text.set("O vídeo original nunca é alterado.")
        self.time_text.set("")
        self.player_note.set("")
        self.invite.place(relx=.5, rely=.5, anchor="center")
        self.sync()

    def another(self) -> None:
        self.reset()
        self.status.set("Escolha um vídeo ou uma gravação da tela.")
        self.recordings.refresh()
        self.refresh_drafts()

    def loaded(self, duration: float) -> None:
        self.duration = duration
        if not self.sources:
            self.sources = reels_cut.sources_of(self.studio.root, self.paths[0])
        self.start_strip()
        self.pieces = [[source.offset, min(duration, source.offset + source.seconds), True] for source in self.sources]
        if len(self.sources) == 1:
            self.pieces = [[0.0, duration, True]]
        restoring = self.restore is not None
        if restoring:
            self.apply_state()
        self.draw_videos()
        self.show_pair()
        self.show_side(True)
        if self.wanted_post:
            self.window.after_idle(lambda: self.wanted_post and self.pick_post(self.wanted_post))
        self.status.set(self.resume_warning or
                        "Pare no ponto certo e clique em Dividir. Depois apague o pedaço que não quer.")
        self.resume_warning = ""
        self.sync()

    # -- trabalhos demorados ----------------------------------------------
    def start(self, kind: str, message: str, work) -> None:
        self.job = kind
        self.status_label.configure(fg=theme.TEXT)
        self.status.set(message)
        self.progress.configure(value=0)
        self.progress.pack(fill="x", pady=(self.studio.px(6), 0), before=self.actions)
        self.sync()
        events = self.events

        def run() -> None:
            try:
                result = work(lambda text: events.put(("report", str(text))),
                              lambda done, total: events.put(("progress", done / max(1, total))))
            except Exception as error:
                events.put(("failed", (error, traceback.format_exc())))
            else:
                events.put(("done", result))

        # Não é daemon: o programa só encerra depois de o arquivo ficar inteiro.
        Thread(target=run, daemon=False).start()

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
                else:
                    job, self.job = self.job, None
                    self.progress.pack_forget()
                    if kind == "failed":
                        error, detail = value
                        self.studio.history.append(detail)
                        self.fail(_message(error, "Não consegui concluir. Veja os Detalhes na tela principal."))
                        if job == "open":
                            self.restore, self.draft_path = None, None
                    elif job == "open":
                        self.originals, self.paths, sources = list(value[0]), list(value[1]), value[2]
                        self.sources = sources or []
                        self.show(self.paths[0])
                    elif job == "join":
                        self.joined(*value)
                    elif job in ("extra", "read"):
                        self.status_label.configure(fg=theme.TEXT)
                        value()
                    elif job == "captions":
                        self.got_captions(value)
                    elif job == "pauses":
                        self.status_label.configure(fg=theme.TEXT)
                        self.apply_pauses(value)
                    elif job == "music":
                        self.status_label.configure(fg=theme.TEXT)
                        self.set_music(value)
                        self.status.set("Música escolhida. Ela entra quando você salvar.")
                    elif job == "photo":
                        self.status.set(f"Foto salva em {reels_places.said(self.studio.root, value)}: {value.name}")
                    else:
                        self.finished(*value)
                    self.sync()
        except Empty:
            pass
        if self.strip is not None and self.strip.fresh():
            self.draw()
        self.fresh_pictures()
        self.window.after(80 if self.job else 250, self.poll)

    def finished(self, kind: str, value, problems=None) -> None:
        if kind == "ask":
            self.warnings, self.asked_parts = value, problems or 0
            amount = len(value)
            self.status_label.configure(fg=theme.ERROR)
            self.status.set("1 corte pega no meio de uma fala." if amount == 1
                            else f"{amount} cortes pegam no meio de uma fala.")
            return
        self.saved_all = value if kind == "parts" else [value]
        self.saved, self.dirty = self.saved_all[0], False
        if not problems:
            self.finish_draft()
        place = reels_places.said(self.studio.root, self.saved_all[0])
        if kind == "parts":
            names = (f"{len(value)} parte em {place}: {value[0].name}" if len(value) == 1 else
                     f"{len(value)} partes em {place}, de {value[0].name} a {value[-1].name}")
            if problems:
                self.status_label.configure(fg=theme.ERROR)
                self.status.set(f"⚠ Salvei {names}, mas {problems[0]}. Assista antes de usar.")
            else:
                self.status.set(f"Conferido: está tudo certo. Salvei {names}.")
        elif problems is None:
            self.status.set(f"Salvo em {place}: {value.name}. Não consegui conferir: assista antes de usar.")
        elif problems:
            self.status_label.configure(fg=theme.ERROR)
            self.status.set(f"⚠ Salvo em {place}: {value.name}, mas {problems[0]}. Assista antes de usar.")
        else:
            self.status.set(f"Conferido: está tudo certo. Salvo em {place}: {value.name}")

    def fail(self, message: str) -> None:
        self.status_label.configure(fg=theme.ERROR)
        self.status.set(f"⚠ Erro: {message}")

    def show(self, path: Path) -> None:
        self.source = path
        self.name_text.set(path.name if len(path.name) < 48 else path.name[:44] + "…")
        self.invite.place_forget()
        self.status.set("Abrindo vídeo…")
        try:
            self.player = Player(self, self.holder, self.paths or [path])
        except (OSError, RuntimeError) as error:
            self.fail(f"Não consegui abrir este vídeo. {error}")

    # -- cortes ------------------------------------------------------------
    def ready(self) -> bool:
        return self.job is None and self.player is not None and bool(self.pieces)

    def step_now(self) -> dict:
        return {"pieces": [list(piece) for piece in self.pieces], "speeds": self.speeds, "holds": self.holds,
                "originals": list(self.originals), "paths": list(self.paths), "sources": list(self.sources),
                "phrases": list(self.phrases), "heard": self.heard, "zoom_points": self.zoom_points,
                "zoom_centers": self.zoom_centers, "frame": self.framing_now(), "area": self.area,
                "art": (self.moves, self.imagefx, self.backwards),
                "censor": (self.censor, self.censor_sound, self.censor_mask)}

    def remember(self) -> None:
        self.history.append(self.step_now())
        self.redo_stack = []
        self.saved, self.dirty, self.warnings = None, True, []

    def take_back(self) -> None:
        """Volta o último passo."""
        step = self.history.pop()
        framing, (self.frame_size, self.frame_pan, back) = self.framing_now(), step["frame"]
        self.frame_bg.set(back)
        area, self.area = self.area, step["area"]
        art, (self.moves, self.imagefx, self.backwards) = (self.moves, self.imagefx, self.backwards), step["art"]
        cover = (self.censor, self.censor_sound, self.censor_mask)
        self.censor, self.censor_sound, self.censor_mask = step["censor"]
        if area != self.area or framing != step["frame"] or art != step["art"] or cover != step["censor"]:
            self.change()
            self.draw_art()
        if step["paths"] != self.paths:  # a lista de vídeos era outra
            for name in ("speeds", "holds", "heard", "zoom_points", "zoom_centers"):
                setattr(self, name, step[name])
            self.originals, self.paths = list(step["originals"]), list(step["paths"])
            self.look = replace(self.look, speeds=self.speeds, holds=self.holds, heard=self.heard)
            self.reload(step["pieces"], step["phrases"], step["sources"], "Desfeito.")
            return
        self.pieces = [list(piece) for piece in step["pieces"]]
        self.chosen = min(self.chosen, len(self.pieces) - 1)
        if (self.speeds, self.holds) != (step["speeds"], step["holds"]):
            self.retime(step["speeds"], step["holds"])
        self.saved, self.dirty, self.warnings = None, self.changed(), []

    def changed(self) -> bool:
        removed = not all(piece[2] for piece in self.pieces)  # sem "Desfazer" (vídeo juntado ou retomado)
        return bool(self.history) or removed or self.look != reels_cut.Look()

    def uses(self, path: Path) -> bool:
        """Este arquivo está aberto aqui (sozinho ou juntado a outro)."""
        return Path(path) in (self.originals or [])

    def split_at(self, position: float) -> int | None:
        """Divide o pedaço que contém a posição; devolve o índice do pedaço que começa nela."""
        for index, (start, end, keep) in enumerate(self.pieces):
            if start + reels_cut.SHORTEST <= position <= end - reels_cut.SHORTEST:
                self.pieces[index:index + 1] = [[start, position, keep], [position, end, keep]]
                return index + 1
        return None

    def split(self) -> None:
        if not self.ready():
            return
        self.remember()
        index = self.split_at(self.player.position)
        if index is None:
            self.take_back()
            self.status.set("Avance um pouco antes de dividir: o ponto está muito perto de outro corte.")
        else:
            self.chosen = index
            self.status.set("Dividido. Clique num pedaço da barra para escolher e depois remova.")
        self.sync()

    def toggle_piece(self) -> None:
        if not self.ready():
            return
        piece = self.pieces[self.chosen]
        if piece[2] and sum(1 for item in self.pieces if item[2]) == 1:
            self.status.set("Deixe pelo menos um pedaço do vídeo.")
            return
        self.remember()
        self.pieces[self.chosen][2] = not piece[2]
        self.sync()
        self.warn_captions()

    def drop_side(self, before: bool) -> None:
        if not self.ready():
            return
        position = self.player.position
        self.remember()
        self.split_at(position)
        changed = False
        for piece in self.pieces:
            middle = (piece[0] + piece[1]) / 2
            if piece[2] and (middle < position if before else middle > position):
                piece[2] = False
                changed = True
        if not changed or not any(piece[2] for piece in self.pieces):
            self.take_back()
            self.status.set("Escolha um ponto no meio do vídeo.")
        else:
            self.status.set("Pronto. Se não era isso, clique em Desfazer.")
        self.chosen = min(self.chosen, len(self.pieces) - 1)
        self.sync()

    def drop_start(self) -> None:
        self.drop_side(True)

    def drop_end(self) -> None:
        self.drop_side(False)

    def undo(self) -> None:
        if not self.ready() or not self.history:
            return
        self.redo_stack.append(self.step_now())
        self.take_back()
        if self.player is not None and self.pieces:
            self.sync()
            self.warn_captions()

    def redo(self) -> None:
        if not self.ready() or not self.redo_stack:
            return
        now = self.step_now()
        self.history.append(self.redo_stack.pop())
        self.take_back()  # aplica o passo refeito
        self.history.append(now)
        if self.player is not None and self.pieces:
            self.status.set("Refeito.")
            self.sync()
            self.warn_captions()

    def trim_piece(self, before: bool) -> None:
        """Atalhos Q e W: tira o que está antes (ou depois) da agulha, só no pedaço em que ela está."""
        if not self.ready():
            return
        position = self.player.position
        self.remember()
        index = self.split_at(position)
        side = None if index is None else index - 1 if before else index
        if side is None or not self.pieces[side][2]:
            self.take_back()
            self.status.set("Pare a agulha no meio de um pedaço que vai ficar.")
        else:
            self.pieces[side][2] = False
            self.chosen = index if before else index - 1
            self.status.set("Pronto. Se não era isso, clique em Desfazer.")
        self.sync()
        self.warn_captions()

    def speed_menu(self) -> None:
        if not self.ready():
            return
        menu = tk.Menu(self.window, tearoff=False)
        start, end, _keep = self.pieces[self.chosen]
        now = timing.speed_at(self.speeds, (start + end) / 2)
        for factor in timing.SPEEDS:
            menu.add_command(label=f"{'✓ ' if factor == now else '    '}{factor:g}x".replace(".", ","),
                             command=lambda factor=factor: (self.piece_speed.set(factor), self.set_piece_speed()))
        menu.add_separator()
        menu.add_command(label="Usar a deste pedaço em todos", command=self.speed_everywhere)
        button = self.speed_button
        menu.tk_popup(button.winfo_rootx(), button.winfo_rooty())

    def speed_everywhere(self) -> None:
        if not self.ready():
            return
        start, end, _keep = self.pieces[self.chosen]
        factor, speeds = timing.speed_at(self.speeds, (start + end) / 2), self.speeds
        for first, last, keep in self.pieces:
            if keep:
                speeds = timing.set_speed(speeds, first, last, factor)
        if speeds == self.speeds:
            self.status.set("Todos os pedaços já estão nessa velocidade.")
            return
        self.remember()
        self.retime(speeds=speeds)
        self.status.set("Todos os pedaços em " + f"{factor:g}x".replace(".", ",") + ".")
        self.sync()

    def show_shortcuts(self) -> None:
        now, table = reels_keys.chosen(self.studio.root)["corte"], reels_keys.TABLE["corte"]
        messagebox.showinfo("Atalhos do teclado", "\n".join(f"{now[name]}: {text[0].lower()}{text[1:]}" for name, (text, _key, _more) in table.items())
                            + "\n\nPara trocar: Configurações, Teclas.", parent=self.window)

    def kept(self) -> list[tuple[float, float]]:
        """Pedaços que ficam, juntando os vizinhos para não criar emendas à toa."""
        result: list[list[float]] = []
        for start, end, keep in self.pieces:
            if not keep:
                continue
            if result and abs(result[-1][1] - start) < 1e-6:
                result[-1][1] = end
            else:
                result.append([start, end])
        return [(start, end) for start, end in result]

    def save(self, *, anyway: bool = False, parts: int = 0) -> None:
        """Pergunta como salvar. ``anyway`` (depois do aviso dos cortes) usa a resposta que já foi dada."""
        if not self.ready():
            return
        self.stop_sound()
        if all(piece[2] for piece in self.pieces) and self.look == reels_cut.Look():
            self.status.set("Apague algum pedaço ou mude algum ajuste antes de salvar.")
            return
        self.player._pause()
        self.fresh_filters()
        if anyway:
            self.save_now(anyway, parts)
        else:
            self.ask_how(parts)

    def ask_how(self, parts: int) -> None:
        """A janela "Como quer salvar?": resolução, qualidade e quadros por segundo."""
        from reels_save_window import SaveWindow

        sources = reels_cut.sources_of(self.studio.root, self.source, self.look.more)
        sizes, rate = reels_cut.save_sizes(sources[0].size, self.look), sources[0].facts["rate"]
        rows = []
        if len(sizes) > 1:
            rows.append(("resolucao", "Resolução", {key: f"{name}\n{size[0]} × {size[1]}"
                                                    for key, (name, size, _change) in sizes.items()}))
        rows.append(("qualidade", "Qualidade", {"18": "Alta", "23": "Média", "28": "Leve"}))
        rows.append(("quadros", "Quadros por segundo", {"0": f"Como o vídeo ({rate})",
                                                       **{str(n): str(n) for n in (30, 60) if n != rate}}))

        def note(chosen: dict) -> str:
            text = {"18": "Melhor imagem. É o indicado para postar.", "23": "Quase igual, com arquivo menor.",
                    "28": "Arquivo leve, bom para mandar por mensagem."}[chosen["qualidade"]]
            if int(chosen["quadros"]) > rate:
                text += " Mais quadros que o original não deixam o vídeo mais liso."
            return text

        def done(chosen: dict) -> None:
            self.export = {"crf": int(chosen["qualidade"]), "fps": int(chosen["quadros"]),
                           **sizes[chosen.get("resolucao", "padrao")][2]}
            if self.ready():
                self.save_now(False, parts)

        self.save_window = SaveWindow(self.studio.window, self.studio.root, "corte", "Salvar vídeo", rows, done,
                                      action="Salvar em partes" if parts else "Salvar vídeo", note=note)

    def save_now(self, anyway: bool, parts: int) -> None:
        self.warnings = []
        root, source, pieces = self.studio.root, self.source, self.kept()
        look = replace(self.look, **self.export)

        def work(report, progress):
            if not anyway:
                report("Conferindo os cortes…")
                try:
                    found = reels_cut.check_cuts(root, source, pieces, look.more)
                except Exception:
                    found = []  # sem conferência, salva normalmente
                if found:
                    return "ask", found, parts
            if parts:
                made = reels_cut.cut_parts(root, source, pieces, parts, report, progress, look=look)
                report("Conferindo as partes…")
                problems = []
                sources = reels_cut.sources_of(root, source, look.more)
                lengths, events = reels_cut.parts_timing(sources, [part for _, part in made], look)
                for number, (saved, part) in enumerate(made, 1):
                    try:
                        problems += [f"na parte {number} {text}" for text in reels_cut.check_saved(
                            root, source, saved, part, look, sum(lengths[:number - 1]), sum(lengths), events)]
                    except Exception:
                        problems.append(f"não consegui conferir a parte {number}")
                return "parts", [saved for saved, _ in made], problems
            saved = reels_cut.cut(root, source, pieces, report, progress, look=look)
            report("Conferindo o vídeo pronto…")
            try:
                problems = reels_cut.check_saved(root, source, saved, pieces, look)
            except Exception:
                problems = None
            return "saved", saved, problems

        self.start("cut", "Cortando o vídeo…", work)

    def fix_cuts(self) -> None:
        """Leva cada ponto no meio de uma fala para o silêncio ao lado; dá para desfazer."""
        if not self.ready() or not self.warnings:
            return
        found = self.warnings
        self.remember()
        moved = 0
        for point, better in found:
            if better is None:
                continue
            edges = [(piece, side) for piece in self.pieces for side in (0, 1) if abs(piece[side] - point) < 0.002]
            if edges and all((piece[1] - better if side == 0 else better - piece[0]) >= reels_cut.SHORTEST
                             for piece, side in edges):
                for piece, side in edges:
                    piece[side] = better
                moved += 1
        self.status_label.configure(fg=theme.TEXT)
        if not moved:
            self.take_back()
            self.status.set("Não achei um silêncio que sirva. Ajuste o ponto na barra.")
        else:
            self.status.set(("Ajustei 1 corte." if moved == 1 else f"Ajustei {moved} cortes.")
                            + " Clique em Salvar. Se não era isso, clique em Desfazer.")
        self.sync()

    def use(self) -> None:
        if self.saved is None:
            return
        if self.studio.busy:
            self.status.set("Espere o Reel atual terminar para adicionar este vídeo.")
            return
        saved = [str(path) for path in self.saved_all or [self.saved]]
        self.another()
        self.studio.add_paths(saved)  # abre a aba Editar meus vídeos

    def open_folder(self) -> None:
        if self.saved is not None:
            self.studio.open(self.saved.parent)

    # -- tela --------------------------------------------------------------
    def toggle(self) -> None:
        if self.ready():
            self.player.toggle()

    def step(self, delta: float) -> None:
        if not self.ready():
            return
        self.player._pause()
        self.player._seek(self.player.position + delta)

    def click(self, x: int, *, select: bool) -> None:
        if not self.ready():
            return
        width, (first, span) = max(1, self.timeline.winfo_width() - 2), self.view()
        if not select and self.view_span and (x < 1 or x > width):  # puxou até a ponta: a barra anda junto
            self.move_view(first + (x - 1 if x < 1 else x - width) / width * span * .3)
            first, span = self.view()
        position = min(max(0.0, first + min(max(0.0, (x - 1) / width), 1.0) * span), self.duration)
        near = self.studio.px(7) / width * span
        beat = min(self.beat_points(), key=lambda moment: abs(moment - position), default=None)
        if beat is not None and abs(beat - position) <= near:
            position = beat  # o ponto gruda na batida
        if select:
            self.chosen = next((index for index, (start, end, _) in enumerate(self.pieces) if start <= position <= end),
                               self.chosen)
        if not select:
            self.player.slide(position)
            return
        self.player._pause()
        self.player._seek(position)
        self.sync()

    def end_slide(self) -> None:
        """Soltou a linha: mostra o quadro exato, nítido."""
        if self.ready() and self.player.sliding:
            self.player.sliding = False
            self.player._seek(self.player.position)
            self.sync()

    def sync(self) -> None:
        ready = self.ready()
        enabled = self.studio.enabled
        for button in self.tools:
            enabled(button, ready)
        enabled(self.undo_button, ready and bool(self.history))
        enabled(self.open_button, self.job is None)
        removed = ready and not self.pieces[self.chosen][2]
        self.remove_button.configure(text="Trazer de volta" if removed else "Apagar")
        self.sync_tools(ready)
        self.schedule_draft()
        cuts = any(not piece[2] for piece in self.pieces)
        self.save_button.configure(text="Salvar vídeo cortado" if cuts or self.look == reels_cut.Look()
                                   else "Salvar vídeo")
        enabled(self.save_button, ready and (cuts or self.look != reels_cut.Look()))
        finished = self.saved is not None and self.job is None
        for button in (self.save_button, self.use_button, self.folder_button, self.again_button, self.fix_button,
                       self.anyway_button, self.cancel_button, self.send_button):
            button.pack_forget()
        if finished:
            self.use_button.pack(side="right")
            self.folder_button.pack(side="right", padx=(0, self.studio.px(8)))
            self.send_button.pack(side="right", padx=(0, self.studio.px(8)))
            self.again_button.pack(side="right", padx=(0, self.studio.px(8)))
        elif self.warnings and self.job is None:
            self.anyway_button.pack(side="right")
            if any(better is not None for _, better in self.warnings):
                self.fix_button.pack(side="right", padx=(0, self.studio.px(8)))
        elif self.job in ("captions", "read"):
            self.cancel_button.pack(side="right")
        else:
            self.save_button.pack(side="right")
            self.send_button.pack(side="right", padx=(0, self.studio.px(8)))
        enabled(self.send_button, ready and (self.look != reels_cut.Look() or any(not piece[2] for piece in self.pieces) or len(self.paths) > 1))
        total = self.final_seconds() if self.pieces else 0
        self.total_text.set(f"O vídeo vai ficar com {_clock(total)} (antes: {_clock(self.duration)})"
                            if self.pieces else "")
        self.draw()

    # -- barra: miniaturas, aproximar e arrastar ----------------------------
    def start_strip(self) -> None:
        if self.strip is not None:
            self.strip.close()
        import reels_prefs
        root = self.studio.root
        self.strip = Strip(Path(root) / "Ferramentas" / "ffmpeg" / "ffmpeg.exe" if self.studio.tools is None else Path(self.studio.tools) / "ffmpeg.exe",
                           self.sources, self.duration, self.studio.px(HIGH), reels_prefs.light(root))
        if self.flip is not None:
            self.flip.close()
        medias = [media for _source, media in self.player.clips] or [self.player.media]
        self.flip = Flip(self.player.encoder, self.sources, medias, reels_prefs.light(root))

    def view(self) -> tuple[float, float]:
        """(começo, tamanho) em segundos do que a barra mostra."""
        return (self.view_from, self.view_span) if self.view_span else (0.0, max(.001, self.duration))

    def move_view(self, first: float) -> None:
        span = self.view()[1]
        self.view_from = min(max(0.0, first), max(0.0, self.duration - span))
        if self.view_span:
            self.slide.set(self.view_from / self.duration, (self.view_from + span) / self.duration)

    def zoom_view(self, event) -> str:
        if self.ready():
            first, span = self.view()
            share = min(max(0.0, event.x / max(1, self.timeline.winfo_width())), 1.0)
            new = span / 1.4 if event.delta > 0 else span * 1.4
            new = max(min(2.0, self.duration), new)
            self.view_span = 0.0 if new >= self.duration else new
            if self.view_span:
                self.slide.pack(fill="x")
                self.move_view(first + span * share - new * share)
            else:
                self.slide.pack_forget()
                self.view_from = 0.0
            self.draw()
        return "break"

    def slide_view(self, kind: str, amount: str, unit: str = "") -> None:
        first, span = self.view()
        self.move_view(float(amount) * self.duration if kind == "moveto" else first + float(amount) * span * (.9 if unit == "pages" else .1))
        self.draw()

    def pull_view(self, event) -> None:
        if abs(event.x - self.pull_at) > 3 or self.pulled:
            self.pulled = True
            first, span = self.view()
            if self.view_span:
                self.move_view(first - (event.x - self.pull_at) / max(1, self.timeline.winfo_width()) * span)
                self.draw()
            self.pull_at = event.x

    def piece_menu(self, event) -> None:
        self.pull_at, self.pulled = event.x, False

    def show_piece_menu(self, event) -> None:
        """Botão direito sem arrastar: o que dá para fazer com este pedaço."""
        if self.pulled or not self.ready():
            return
        self.click(event.x, select=True)
        menu = self.context = tk.Menu(self.window, tearoff=False, font=theme.BODY, bg=theme.INPUT, fg=theme.TEXT,
                                      activebackground=theme.ACCENT_MARK, activeforeground="white")
        for name, action in (("Dividir aqui", self.split), ("Apagar este pedaço" if self.pieces[self.chosen][2] else "Trazer de volta", self.toggle_piece),
                             ("Tirar o começo até aqui", self.drop_start), ("Tirar daqui até o fim", self.drop_end),
                             ("Salvar foto deste momento", self.save_photo)):
            menu.add_command(label=name, command=action)
        menu.tk_popup(event.x_root, event.y_root)

    # -- mandar para alguém --------------------------------------------------
    def send(self) -> None:
        if not self.ready():
            return
        self.player._pause()
        if not self.flush_draft() or self.draft_path is None:
            self.fail("Não consegui preparar o arquivo. Confira se há espaço no disco.")
            return
        size = sum(path.stat().st_size for path in self.originals if path.is_file()) / (1 << 20)
        big = f"{size / 1024:.1f} GB".replace(".", ",") if size >= 1024 else f"{max(1, round(size))} MB"
        note = reels_sheet.ask("Mandar para alguém", f"Vai o vídeo original inteiro (uns {big}). Quer deixar um recado? Pode ficar em branco.",
                               parent=self.window)
        if note is None:
            return
        import reels_cut_send
        root, target, folder = self.studio.root, self.draft_path, reels_places.videos(self.studio.root, "Cortados")

        def work(report, progress):
            made = reels_cut_send.send(root, target, folder, note.strip(), progress)
            return lambda: self.sent(made)

        self.start("extra", "Criando o arquivo para mandar…", work)

    show_sent = True

    def sent(self, path: Path) -> None:
        self.status.set(f"Pronto! É só mandar o arquivo {path.name}. Quem receber abre no Reels Studio.")
        if self.show_sent:
            subprocess.Popen(f'explorer.exe /select,"{path}"')

    def open_received(self, path: Path) -> None:
        """Abre um .reels que alguém mandou."""
        if self.job is not None or self.keep_changes():
            return
        import reels_cut_send
        self.reset()
        root = self.studio.root

        def work(report, progress):
            target, note = reels_cut_send.receive(root, path, progress)
            return lambda: self.window.after_idle(lambda: self.got_received(target, note))

        self.start("extra", "Abrindo a edição que mandaram…", work)

    def got_received(self, target: Path, note: str) -> None:
        self.resume(target)
        if note:
            messagebox.showinfo("Recado de quem mandou", note, parent=self.window)

    def draw(self) -> None:
        canvas = self.timeline
        canvas.delete("all")
        width, height = canvas.winfo_width() - 2, canvas.winfo_height()
        if width < 20 or not self.pieces or not self.duration:
            canvas.create_rectangle(1, 4, max(2, width), height - 4, fill=theme.INPUT, outline=theme.BORDER)
            return
        first, span = self.view()
        scale, strip = width / span, self.strip if self.strip is not None and self.strip.found else None
        for index, (start, end, keep) in enumerate(self.pieces):
            left, right = 1 + (start - first) * scale, 1 + (end - first) * scale
            if right < 0 or left > width:
                continue
            canvas.create_rectangle(left + 1, 6, right - 1, height - 6, fill=theme.RAISED if keep else theme.BG,
                                    outline=theme.EDGE if keep else theme.BORDER, dash=() if keep else (3, 3))
            if strip is not None:
                wide, a, b = max(8, min(self.studio.px(40), strip.found[0][1].width)), max(2, round(left) + 2), min(width, round(right) - 2)
                for x in range(a, b, wide):
                    piece = min(wide, b - x)
                    picture = strip.nearest(first + (x + piece / 2 - 1) / scale, piece, not keep, canvas) if piece > 2 else None
                    if picture is not None:
                        canvas.create_image(x, height / 2, image=picture, anchor="w")
            if right - left > self.studio.px(64):
                middle = (max(left, 0) + min(right, width)) / 2
                if strip is not None:
                    canvas.create_rectangle(middle - self.studio.px(30), height / 2 - self.studio.px(10), middle + self.studio.px(30),
                                            height / 2 + self.studio.px(10), fill="#101014", outline="")
                canvas.create_text(middle, height / 2, font=theme.BODY,
                                   fill="white" if strip is not None else theme.TEXT if keep else theme.MUTED,
                                   text=_clock(end - start) + (f"  {factor:g}x".replace(".", ",") if (factor := timing.speed_at(
                                       self.speeds, (start + end) / 2)) != 1 else "") +
                                   ("  ◀ ao contrário" if any(a <= (start + end) / 2 < b for a, b in self.backwards) else "")
                                   if keep else "removido")
            if index == self.chosen and len(self.pieces) > 1:
                canvas.create_rectangle(left + 1, 3, right - 1, height - 3, outline=theme.ACCENT_MARK, width=2)
        for moment, _seconds in self.holds:  # momento congelado
            x = 1 + (moment - first) * scale
            canvas.create_polygon(x - 6, 0, x + 6, 0, x, 9, fill=theme.ACCENT_MARK, outline="")
        for number, source in enumerate(self.sources[1:], 2):  # onde cada vídeo juntado começa
            x = 1 + (source.offset - first) * scale
            canvas.create_line(x, 0, x, height, fill=theme.ACCENT_MARK, width=3)
            canvas.create_text(x + self.studio.px(8), self.studio.px(11), text=str(number), font=theme.BODY,
                               fill=theme.TEXT)
        for moment in self.beat_points():  # batidas da música
            x = 1 + (moment - first) * scale
            canvas.create_line(x, height - 7, x, height, fill=theme.TEXT)
        if self.player is not None:
            if self.view_span and self.player.playing and not first <= self.player.position <= first + span:
                self.move_view(self.player.position)  # tocando, a barra acompanha
            x = 1 + (self.player.position - first) * scale
            canvas.create_line(x, 0, x, height, fill=theme.TEXT, width=2)
            grip = self.studio.px(6)
            canvas.create_polygon(x - grip, 0, x + grip, 0, x, grip * 1.6, fill=theme.TEXT, outline="")

    def may_close(self) -> bool:
        """Consultado quando o app vai fechar."""
        self.stop_voice()
        if self.job in ("captions", "read"):
            self.cancel_captions()  # só ouve ou lê; o trabalho já está guardado
        elif self.job is not None:
            self.studio.show_page("cut")
            messagebox.showinfo("Cortar vídeo", "Espere o vídeo ficar pronto antes de fechar. "
                                "Você pode minimizar a janela.", parent=self.window)
            return False
        if self.flush_draft():
            return True
        self.studio.show_page("cut")
        return not self.keep_changes()

    def release(self) -> None:
        self.stop_voice(keep=False)
        self.close_captions()
        if self.draft_timer is not None:
            self.flush_draft()
        self.forget_voice()
        if self.player is not None:
            self.player.close()
            self.player = None
        self.stop_sound()
        opened = self.paths or ([self.source] if self.source is not None else [])
        for step in self.history:  # vídeos tirados da lista, guardados para o "Desfazer"
            opened = [*opened, *(path for path in step["paths"] if path not in opened)]
        for path in opened:
            Thread(target=reels_cut.discard_copy, args=(self.studio.root, path), daemon=False).start()


def open_recordings(studio) -> None:
    """Escolher uma gravação da Foco direto para o Reel."""
    if studio.busy:
        studio.window.bell()
        return
    window = reels_sheet.Sheet(studio.window)
    theme.window(window, "Gravações da tela")
    window.bind("<Escape>", lambda _event: window.destroy())
    px = studio.px

    def use(path: Path) -> None:
        window.destroy()
        studio.add_paths([str(path)])

    actions = tk.Frame(window, bg=theme.BG)
    actions.pack(side="bottom", fill="x", padx=px(16), pady=(px(12), px(16)))
    body = RecordingList(window, studio, use, background=theme.BG)
    add = studio.button(actions, "Adicionar ao Reel", body.choose, style="Bg.Primary.TButton")
    add.pack(side="right")
    studio.button(actions, "Fechar", window.destroy, style="Bg.TButton").pack(side="right", padx=(0, px(8)))
    body.pack(fill="both", expand=True, padx=px(16), pady=(px(16), 0))
    theme.fit(window, 460, 480, parent=studio.window)
    add.focus_set()


def prepare_for_reel(studio, paths) -> None:
    """Converte gravações do navegador em MP4 e acrescenta ao Reel; roda fora da tela."""
    root = studio.root
    queue = [(Path(path), Path(path).suffix.casefold() in PREPARE_SUFFIXES) for path in paths]
    if not queue:
        return

    token = object()

    def work() -> None:
        for path, required in queue:
            try:
                if not required and not reels_cut.needs_prepare(root, path):
                    continue
                studio.events.put(("preparing", token))
                made = reels_cut.prepare(root, path)
            except Exception as error:
                studio.events.put(("log", traceback.format_exc()))
                if required:
                    studio.events.put(("prepare_failed", _message(error, "Não consegui preparar essa gravação.")))
            else:
                studio.events.put(("prepared", (None if required else path, made)))
        studio.events.put(("prepare_end", token))

    # Só a conferência de um MP4 comum não segura o botão Criar.
    if any(required for _, required in queue):
        studio.preparing.add(token)
    Thread(target=work, daemon=False).start()
