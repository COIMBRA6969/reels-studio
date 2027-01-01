"""Efeitos do "Cortar vídeo" na tela: um pedaço mais rápido ou parado, sons, voz, zoom, fundo verde e tremido.

``Extras`` é parte de ``CutPage``, como ``Tools`` e ``More``.
"""

from __future__ import annotations

from dataclasses import replace
import json
import math
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import tkinter as tk
from tkinter import colorchooser, filedialog, ttk
import wave

import numpy as np
from PIL import Image, ImageOps

import reels_cut
import reels_cut_extra as extra
import reels_cut_fx as fx
import reels_cut_inset as inset
import reels_cut_join as join
import reels_cut_time as timing
import reels_formats
import reels_photo_edit
from reels_photos import PHOTO_SUFFIXES, read_photo
import reels_stickers as stickers
import reels_prefs
import reels_preview
import reels_voice
import reels_theme as theme
import reels_tiles

MAX_SOUNDS = 20
MAX_SPEECHES = 80
MAX_HOLDS = 6
GUIDED = ("Instagram", "TikTok", "YouTube", "Facebook", "Kwai")
SOUND_TYPES = [("Sons", ("*.wav", "*.mp3", "*.m4a", "*.aac", "*.ogg", "*.opus", "*.flac")), ("Todos os arquivos", "*.*")]
PHOTOS = [("Fotos", ("*.jpg", "*.jpeg", "*.png", "*.webp", "*.bmp")), ("Todos os arquivos", "*.*")]


def _clock(seconds: float) -> str:
    minutes, rest = divmod(max(0.0, seconds), 60)
    return f"{int(minutes)}:{rest:04.1f}".replace(".", ",")


def schedule(starts, lengths, total: float) -> list[tuple[float, float]]:
    """(começo, quanto acelerar) de cada frase: no tempo dela; não coube, até 1,25x; depois empurra as seguintes."""
    result, free = [], 0.0
    for index, (start, length) in enumerate(zip(starts, lengths)):
        begin = max(start, free)
        room = (starts[index + 1] if index + 1 < len(starts) else total) - begin
        faster = 1.0 if length <= room else min(1.25, length / max(room, .01))
        result.append((begin, faster))
        free = begin + length / faster
    return result


def fit_reading(root: Path, starts, files, lengths, total: float, target: Path) -> int:
    """Junta as frases lidas numa trilha só; devolve quantas não couberam até o fim."""
    plan, late, sound, rate = schedule(starts, lengths, total), 0, None, 0
    for (begin, faster), path, length in zip(plan, files, lengths):
        if begin >= total - .2:
            late += 1
            continue
        if faster > 1.001:
            quick = path.with_name("r_" + path.name)
            reels_cut._pipe(root, ["-i", path, "-af", f"atempo={faster:.4f}", "-c:a", "pcm_s16le", "-y", quick])
            path = quick
        with wave.open(str(path), "rb") as made:
            rate = made.getframerate()
            data = np.frombuffer(made.readframes(made.getnframes()), dtype=np.int16)
        if sound is None:
            sound = np.zeros(max(1, int(total * rate)), np.int16)
        at = int(begin * rate)
        piece = data[: max(0, len(sound) - at)]
        sound[at:at + len(piece)] = piece
        if begin + length / faster > total + .15:
            late += 1
    if sound is None:
        raise reels_cut.CutError("A legenda não coube no vídeo.")
    with wave.open(str(target), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(sound.tobytes())
    return late


class Extras:
    # -- estado --------------------------------------------------------------
    def start_extras(self) -> None:
        """Antes de montar a tela."""
        self.effects: list = []
        self.speeches: list = []
        self.chosen_sound = 0
        self.speeds: tuple = ()
        self.holds: tuple = ()
        self.heard: tuple = ()
        self.zoom = self.steady = 0
        self.zoom_points: tuple = ()
        self.zoom_centers: tuple = ()
        self.chroma: fx.Chroma | None = None
        self.voice_effect = "normal"
        self.picking = False
        self.segs_cache = None
        self.photo_cache = (None, None)
        self.sound_player = None
        self.temporary_sounds: set = set()
        self.frame_size, self.frame_pan = 0.0, (0.5, 0.5)  # enquadramento (0 = preencher)
        self.view_zoom, self.view_at = 1.0, (0.5, 0.5)  # olhar de perto na prévia; não muda o vídeo
        self.handle = None  # a bolinha sendo puxada
        self.comparing, self.divide = False, .5  # "Antes e depois" e onde está a linha
        self.export = {}  # o que foi escolhido em "Como quer salvar?"
        self.beats = None  # (música, segundos das batidas)
        self.reading = None  # o processo da voz que lê
        self.read_made = None  # (o que foi pedido, arquivo) já lido

    def extra_fields(self) -> dict:
        return {"heard": self.heard, "speeds": self.speeds, "holds": self.holds, "zoom": self.zoom,
                "zoom_points": self.zoom_points if self.zoom else (), "zoom_centers": self.zoom_centers if self.zoom else (),
                "chroma": self.chroma, "steady": self.steady, "voice_effect": self.voice_effect,
                "effects": tuple(self.effects), "speeches": tuple(self.speeches), "insets": tuple(self.insets), "moves": self.moves,
                "imagefx": self.imagefx, "backwards": self.backwards, **self.censor_fields()}

    def apply_extras(self, look: reels_cut.Look) -> None:
        for name in ("heard", "speeds", "holds", "zoom", "zoom_points", "zoom_centers", "chroma", "steady",
                     "voice_effect"):
            setattr(self, name, getattr(look, name))
        if look.captions and not look.heard:
            self.heard = tuple(self.kept())
        self.effects, self.speeches, self.chosen_sound = list(look.effects), list(look.speeches), 0
        self.apply_overlays(look)
        self.apply_art(look)
        self.apply_censor(look)
        self.temporary_sounds |= {item.path.parent for item in (*look.effects, *look.speeches)
                                  if item.path.parent.name.startswith("fala_")}
        self.show_extras()

    def clear_effects(self) -> None:
        """Vídeo novo."""
        self.stop_sound()
        self.comparing = False
        self.compare_label.configure(text="Antes e depois")
        for folder in self.temporary_sounds:
            shutil.rmtree(folder, ignore_errors=True)
        self.temporary_sounds = set()
        self.effects, self.speeches, self.chosen_sound = [], [], 0
        self.speeds, self.holds, self.heard = (), (), ()
        self.zoom = self.steady = 0
        self.zoom_points, self.zoom_centers, self.chroma, self.voice_effect = (), (), None, "normal"
        self.picking, self.segs_cache, self.read_made = False, None, None
        self.clear_overlays()
        self.clear_art()
        self.clear_censor()
        self.reading_text.delete("1.0", "end")
        self.show_extras()

    def show_extras(self) -> None:
        """Os controles passam a mostrar o que está valendo."""
        self.zoom_var.set(self.zoom)
        self.steady_var.set(self.steady)
        self.voice_var.set(self.voice_effect)
        self.chroma_var.set(self.chroma is not None)
        if self.chroma:
            self.chroma_strength.set(self.chroma.strength)
            self.chroma_kind.set(self.chroma.kind)
        self.draw_sounds()
        self.show_chroma()
        self.view_zoom, self.view_at = 1.0, (0.5, 0.5)
        self.lens_text.set("100%")

    # -- a conta do tempo ----------------------------------------------------
    def segs(self) -> list:
        look = self.look
        key = (tuple(self.kept()), tuple(s.path for s in self.sources), look.speed, look.speeds, look.holds,
               look.zoom, look.zoom_points, look.backwards)
        if not self.segs_cache or self.segs_cache[0] != key:
            self.segs_cache = key, reels_cut.plan_of(self.sources, self.kept(), look) if self.sources else []
        return self.segs_cache[1]

    def rate(self) -> int:
        return self.sources[0].facts["rate"]

    def retime(self, speeds=None, holds=None) -> None:
        """Muda a velocidade de um pedaço ou a imagem parada, levando textos, figuras e sons junto."""
        old = self.segs()
        self.speeds = self.speeds if speeds is None else speeds
        self.holds = self.holds if holds is None else holds
        new = reels_cut.plan_of(self.sources, self.kept(), replace(self.look, speeds=self.speeds, holds=self.holds))
        rate = self.rate()

        def moved(moment: float) -> float:
            return round(timing.frame_of(new, timing.moment_of(old, moment, rate), rate) / rate, 2)

        if old and new:
            for items in (self.texts, self.stickers):
                for index, item in enumerate(items):
                    start = moved(item.start)
                    items[index] = replace(item, start=start, end=max(start + .3, moved(item.end)))
            self.insets[:] = [replace(item, start=moved(item.start), end=max(moved(item.start) + .3, moved(item.end)))
                              for item in self.insets]
            for items in (self.effects, self.speeches):
                items[:] = [replace(item, start=moved(item.start)) for item in items]
        had_voice = self.voice is not None
        self.change()
        self.draw_texts()
        self.draw_stickers()
        self.draw_sounds()
        if had_voice:
            self.status.set("O tempo do vídeo mudou: ouça sua voz e grave de novo se ficou fora do lugar.")

    # -- montagem ------------------------------------------------------------
    def fold(self, parent, title: str) -> tk.Frame:
        """Um assunto que fica recolhido até a pessoa querer."""
        return reels_tiles.fold(parent, title)

    def draw_cut_extras(self, tab) -> None:
        box = self.fold(tab, "Acelerar ou congelar um pedaço")
        self.heading(box, "Velocidade do pedaço escolhido")
        self.piece_speed = tk.DoubleVar(master=box, value=1.0)
        self.choices(box, self.piece_speed, [(f"{s:g}x".replace(".", ","), s) for s in timing.SPEEDS],
                     self.set_piece_speed)
        self.heading(box, "Congelar o momento por")
        self.hold_seconds = tk.DoubleVar(master=box, value=2.0)
        self.choices(box, self.hold_seconds, [("1 s", 1.0), ("2 s", 2.0), ("3 s", 3.0)], lambda: None)
        self.pair(box, ("Congelar aqui", "Descongelar"), (self.freeze, self.unfreeze), pady=(self.studio.px(4), 0))
        self.press(box, "Usar em todos os pedaços", self.speed_everywhere, pady=(self.studio.px(4), 0))
        self.draw_backwards_section(box)
        self.hint(box, "Escolha o pedaço na barra (use Dividir para separar). Vale no vídeo salvo.")

    def draw_sound_extras(self, tab) -> None:
        px = self.studio.px
        self.beats_on = tk.BooleanVar(master=tab, value=False)
        mark = self.keep(ttk.Checkbutton(tab, text="Marcar as batidas da música", variable=self.beats_on,
                                         command=self.find_beats, style="Bg.TCheckbutton"), pady=(px(6), 0))
        theme.tooltip(mark, "Riscos na barra onde a música bate. Clicando perto, o ponto gruda nele.")
        box = self.fold(tab, "Efeitos de som")
        self.sound_name = tk.StringVar(master=box, value=next(iter(fx.SOUNDS.values())))
        combo = self.keep(ttk.Combobox(box, textvariable=self.sound_name, values=list(fx.SOUNDS.values()),
                                       state="readonly", height=8), pady=(px(4), 0))
        combo.bind("<<ComboboxSelected>>", lambda _event: (combo.selection_clear(), self.hear_named()))
        self.pair(box, ("Colocar aqui", "Meu som…"), (self.add_effect, self.pick_sound), pady=(px(4), 0))
        self.hint(box, "O som entra no ponto em que o vídeo está parado.")

        self.draw_reader(tab)

        box = self.fold(tab, "Mudar a voz")
        self.voice_var = tk.StringVar(master=box, value="normal")
        self.choices(box, self.voice_var, [(name if key != "normal" else "Normal ", key) for key, name in fx.VOICES.items()], self.set_voice_effect, 2)
        self.press(box, "Ouvir um trecho", self.sample_voice, pady=(px(4), 0))
        self.hint(box, "Muda o som do próprio vídeo, sem mudar a duração.")

        # os sons e as falas já colocados
        self.sound_list = self.keep(tk.Frame(tab, bg=theme.BG), pady=(px(6), 0))
        panel = self.sound_panel = tk.Frame(tab, bg=theme.BG)
        self.sound_text = tk.StringVar(master=panel)
        self.sound_volume = tk.DoubleVar(master=panel, value=80)
        self.heading(panel, variable=self.sound_text)
        self.scale(panel, self.sound_volume, 0, 150, self.set_sound_volume)
        self.pair(panel, ("Ouvir", "Tirar"), (self.hear_chosen, self.drop_sound), pady=(px(4), 0))

    def draw_effects_tab(self, tab) -> None:
        px = self.studio.px
        self.draw_imagefx_section(tab)
        self.draw_move_section(tab)
        self.heading(tab, "Dar zoom nas falas")
        self.zoom_var = tk.IntVar(master=tab, value=0)
        self.choices(tab, self.zoom_var, [(name, key) for key, name in fx.ZOOMS.items()], self.set_zoom, 2)
        self.hint(tab, "O zoom entra numa frase e sai na outra, centrado no rosto.")

        self.chroma_var = tk.BooleanVar(master=tab)
        self.check(tab, "Fundo verde: trocar o fundo", self.chroma_var, self.toggle_chroma)
        self.chroma_holder = self.keep(tk.Frame(tab, bg=theme.BG))
        panel = self.chroma_panel = tk.Frame(self.chroma_holder, bg=theme.BG)
        self.pick_button = self.press(panel, "Escolher a cor no vídeo", self.pick_key, pady=(px(4), 0))
        self.key_text = tk.StringVar(master=panel)
        self.heading(panel, variable=self.key_text)
        self.chroma_strength = tk.DoubleVar(master=panel, value=5)
        self.scale(panel, self.chroma_strength, 1, 10, self.set_chroma)
        self.heading(panel, "Pôr no lugar")
        self.chroma_kind = tk.StringVar(master=panel, value="cor")
        self.choices(panel, self.chroma_kind, [(name, key) for key, name in fx.BACKGROUNDS.items()], self.set_chroma, 2)
        self.dot_row(panel, lambda color: self.set_chroma(fill=color, kind="cor"))
        self.pair(panel, ("Outra cor…", "Escolher foto…"), (self.pick_fill, self.pick_background), pady=(px(4), 0))

        box = self.fold(tab, "Vídeo tremido")
        self.steady_var = tk.IntVar(master=box, value=0)
        self.heading(box, "Deixar mais firme")
        self.choices(box, self.steady_var, [(name, key) for key, name in fx.STEADY.items()], self.set_steady, 2)
        self.hint(box, "Corta um pouco as bordas e demora mais para salvar. A prévia não mostra.")

    # -- um pedaço só --------------------------------------------------------
    def set_piece_speed(self) -> None:
        if not self.ready():
            return
        start, end, keep = self.pieces[self.chosen]
        if not keep:
            self.status.set("Esse pedaço está removido. Traga de volta antes.")
            return
        speeds = timing.set_speed(self.speeds, start, end, self.piece_speed.get())
        if speeds == self.speeds:
            return
        self.remember()
        self.retime(speeds=speeds)
        self.sync()

    def freeze(self) -> None:
        if not self.ready():
            return
        self.player._pause()
        position = round(self.player.position, 3)
        if not any(start <= position <= end for start, end in self.kept()):
            self.status.set("Esse ponto foi removido. Escolha um ponto que vai ficar.")
            return
        if any(a <= position < b for a, b in self.backwards):
            self.status.set("Não dá para congelar num pedaço que toca ao contrário.")
            return
        position = min(position, max(end for _, end in self.kept()) - 1 / self.rate())
        others = [item for item in self.holds if abs(item[0] - position) > .2]
        if len(others) >= MAX_HOLDS:
            self.status.set(f"Dá para congelar no máximo {MAX_HOLDS} momentos.")
            return
        self.remember()
        self.retime(holds=tuple(sorted(others + [(position, self.hold_seconds.get())])))
        self.status.set("Momento congelado. Para tirar, clique em Descongelar.")
        self.sync()

    def unfreeze(self) -> None:
        if not self.ready():
            return
        if not self.holds:
            self.status.set("Não há momento congelado.")
            return
        near = min(self.holds, key=lambda item: abs(item[0] - self.player.position))
        self.remember()
        self.retime(holds=tuple(item for item in self.holds if item != near))
        self.status.set("Descongelado.")
        self.sync()

    # -- sons ----------------------------------------------------------------
    def stop_sound(self) -> None:
        if self.sound_player is not None:
            self.sound_player.close()
            self.sound_player = None

    def play_file(self, path: Path) -> None:
        self.stop_sound()
        try:
            self.sound_player = reels_preview._WaveAudio(path)
            self.sound_player.play(0, max(.05, extra.wav_seconds(path) - .005))
        except (OSError, RuntimeError):
            self.status.set("Não consegui usar o som do Windows.")

    def named_sound(self) -> str:
        return next(key for key, name in fx.SOUNDS.items() if name == self.sound_name.get())

    def hear_named(self) -> None:
        if self.job is None:
            self.play_file(fx.sound_path(self.studio.root, self.named_sound()))

    def sounds(self) -> list:
        return [(self.effects, i) for i in range(len(self.effects))] + \
               [(self.speeches, i) for i in range(len(self.speeches))]

    def draw_sounds(self) -> None:
        for child in self.sound_list.winfo_children():
            if child in self.controls:
                self.controls.remove(child)
            child.destroy()
        found = self.sounds()
        self.chosen_sound = max(0, min(self.chosen_sound, len(found) - 1))
        self.sound_choice = tk.StringVar(master=self.sound_list)
        if not found:
            self.sound_list.configure(height=1)
            self.sound_panel.pack_forget()
            return
        names = []
        for number, (items, index) in enumerate(found, 1):
            item = items[index]
            name = getattr(item, "name", "") or getattr(item, "text", "") or "Fala"
            name = name if len(name) < 16 else name[:15] + "…"
            names.append(f"{number}. {_clock(item.start)}  {name}")
        self.studio.label(self.sound_list, "Sons e falas no vídeo", color=theme.MUTED, bg=theme.BG).pack(anchor="w")
        box = ttk.Combobox(self.sound_list, textvariable=self.sound_choice, values=names, state="readonly", height=10)
        box.current(self.chosen_sound)
        box.bind("<<ComboboxSelected>>", lambda _event: (box.selection_clear(), self.choose_sound(box.current())))
        box.pack(fill="x", padx=(0, self.studio.px(4)))
        self.controls.append(box)
        self.sound_panel.pack(fill="x", after=self.sound_list)
        items, index = found[self.chosen_sound]
        self.sound_volume.set(items[index].volume)
        self.sound_text.set(f"Volume deste: {items[index].volume}%")

    def choose_sound(self, number: int) -> None:
        self.chosen_sound = number
        self.draw_sounds()
        if self.ready():
            items, index = self.sounds()[self.chosen_sound]
            self.seek_final(items[index].start)

    def add_effect(self, path: Path | None = None, name: str = "") -> None:
        if not self.ready():
            return
        if len(self.effects) >= MAX_SOUNDS:
            self.status.set(f"Cabem {MAX_SOUNDS} sons. Tire um para colocar outro.")
            return
        self.player._pause()
        if path is None:
            key = self.named_sound()
            path, name = fx.sound_path(self.studio.root, key), fx.SOUNDS[key]
        start = min(self.final_time(self.player.position), max(0.0, self.final_seconds() - .1))
        self.effects.append(extra.Effect(path, round(start, 2), 80, name))
        self.chosen_sound = len(self.effects) - 1
        self.draw_sounds()
        self.change()
        self.status.set(f"Som colocado em {_clock(start)}.")

    def set_sound_volume(self) -> None:
        found = self.sounds()
        if not found or not self.ready():
            return
        volume = int(round(self.sound_volume.get() / 5)) * 5
        items, index = found[self.chosen_sound]
        self.sound_text.set(f"Volume deste: {volume}%")
        if items[index].volume != volume:
            items[index] = replace(items[index], volume=volume)
            self.change()

    def drop_sound(self) -> None:
        found = self.sounds()
        if found and self.ready():
            self.stop_sound()
            items, index = found[self.chosen_sound]
            del items[index]
            self.draw_sounds()
            self.change()

    def hear_chosen(self) -> None:
        found = self.sounds()
        if found and self.job is None:
            items, index = found[self.chosen_sound]
            self.play_file(items[index].path)

    def sound_folder(self, mine: bool = True) -> Path:
        scratch = Path(self.studio.root) / "Temp"
        scratch.mkdir(exist_ok=True)
        for old in scratch.glob("fala_*"):  # sobras de outros dias
            if old not in self.temporary_sounds and time.time() - old.stat().st_mtime > 86400:
                shutil.rmtree(old, ignore_errors=True)
        folder = Path(tempfile.mkdtemp(prefix="fala_", dir=scratch))
        if mine:
            self.temporary_sounds.add(folder)
        return folder

    def pick_sound(self) -> None:
        name = filedialog.askopenfilename(parent=self.window, title="Escolha o som", filetypes=SOUND_TYPES)
        if name:
            self.load_sound(Path(name))

    def load_sound(self, path: Path) -> None:
        if not self.ready():
            return
        root, target = self.studio.root, self.sound_folder() / "som.wav"

        def work(report, progress):
            reels_cut._pipe(root, ["-i", path, "-map", "0:a:0", "-t", "60", "-ar", "48000", "-ac", "2", "-c:a",
                                   "pcm_s16le", "-y", target])

            def done():
                self.add_effect(target, path.stem)

            return done

        self.start("extra", "Abrindo o som…", work)

    def add_speech(self, path: Path, start: float | None = None, text: str = "", volume: int = 100) -> bool:
        """Entrada para uma fala pronta (WAV): entra como a voz gravada. ``start``: segundo do vídeo pronto.

        O arquivo é copiado; quem chamou pode apagar o dele. Devolve falso se não deu para colocar.
        """
        path = Path(path)
        if not self.ready() or len(self.speeches) >= MAX_SPEECHES or not extra.wav_seconds(path):
            return False
        if start is None:
            start = self.final_time(self.player.position)
        start = round(min(max(0.0, start), max(0.0, self.final_seconds() - .1)), 2)
        copy = self.sound_folder() / "fala.wav"
        shutil.copyfile(path, copy)
        self.speeches.append(extra.Speech(copy, start, volume, text[:200]))
        self.chosen_sound = len(self.sounds()) - 1
        self.draw_sounds()
        self.change()
        return True

    def restore_sounds(self, target: Path, look: dict) -> None:
        """Rascunho: os sons guardados junto dele voltam para uma pasta de trabalho."""
        for key in ("effects", "speeches"):
            kept = []
            for item in look.get(key, []):
                item = dict(item)
                name = item.pop("copy", None)
                if name and (target.parent / Path(name).name).is_file():
                    copy = self.sound_folder(mine=False) / "som.wav"  # abrir o vídeo ainda vai limpar a tela
                    shutil.copyfile(target.parent / Path(name).name, copy)
                    item["path"] = str(copy)
                if Path(item["path"]).is_file():
                    kept.append(item)
            look[key] = kept

    def set_voice_effect(self) -> None:
        if self.ready():
            self.voice_effect = self.voice_var.get()
            self.change()

    def sample_voice(self) -> None:
        if not self.ready():
            return
        self.player._pause()
        source = self.sources[join.locate(self.sources, self.player.position)[0]]
        if not source.facts["audio"]:
            self.status.set("Este vídeo não tem som.")
            return
        root, target = self.studio.root, self.sound_folder() / "amostra.wav"
        local = max(0.0, min(self.player.position - source.offset, source.seconds - 4))
        chosen = fx.voice_filter(self.voice_effect, 4.0)

        def work(report, progress):
            reels_cut._pipe(root, ["-ss", f"{local:.3f}", "-t", "4", "-i", source.path, "-map", "0:a:0", "-af",
                                   "aresample=48000,aformat=channel_layouts=stereo" + (f",{chosen}" if chosen else ""),
                                   "-c:a", "pcm_s16le", "-y", target])
            return lambda: (self.play_file(target), self.status.set("Tocando um trecho."))

        self.start("extra", "Preparando o trecho…", work)

    # -- voz que lê ------------------------------------------------------------
    def draw_reader(self, tab) -> None:
        px = self.studio.px
        box = self.fold(tab, "Voz que lê para mim")
        self.read_what = tk.StringVar(master=box, value="texto")
        self.choices(box, self.read_what, [("Meu texto", "texto"), ("A legenda", "legenda")], self.show_reader, 2)
        writing = self.reading_text = tk.Text(
            box, height=3, width=10, wrap="word", bg=theme.INPUT, fg=theme.TEXT, font=theme.BODY, undo=True,
            insertbackground=theme.TEXT, relief="flat", padx=px(8), pady=px(6), highlightthickness=1,
            highlightbackground=theme.BORDER, highlightcolor=theme.ACCENT_MARK)
        writing.pack(fill="x", padx=(0, px(4)), pady=(px(2), 0))
        self.heading(box, "Voz")
        self.reader_voice = tk.StringVar(master=box, value=reels_voice.VOICES["F1"])
        combo = self.keep(ttk.Combobox(box, textvariable=self.reader_voice, values=list(reels_voice.VOICES.values()),
                                       state="readonly", height=10))
        combo.bind("<<ComboboxSelected>>", lambda _event: combo.selection_clear())
        self.heading(box, "Jeito de falar")
        self.reader_speed = tk.DoubleVar(master=box, value=1.0)
        self.choices(box, self.reader_speed, [("Calmo", .9), ("Normal", 1.0), ("Rápido", 1.2)], lambda: None)
        self.pair(box, ("Ouvir antes", "Pôr no vídeo"), (lambda: self.read_aloud(False), lambda: self.read_aloud(True)),
                  pady=(px(4), 0))
        self.press(box, "Parar de ouvir", self.stop_sound, style="Bg.Ghost.TButton", pady=(px(4), 0))
        self.mute_var = tk.BooleanVar(master=box)
        self.check(box, "Tirar o som original", self.mute_var, self.set_mute)
        self.reader_hint = tk.StringVar(master=box)
        self.keep(self.studio.flow(box, variable=self.reader_hint, bg=theme.BG), pady=(px(4), 0))
        self.show_reader()

    def show_reader(self) -> None:
        legend = self.read_what.get() == "legenda"
        self.reading_text.configure(height=1 if legend else 3)
        self.reader_hint.set("Cada frase é lida no tempo dela. Se cortar o vídeo depois, tire e leia de novo." if legend
                             else "Escreva o texto. Ele entra no ponto em que o vídeo está parado.")

    def set_mute(self) -> None:
        if self.ready():
            self.volume_var.set(0 if self.mute_var.get() else 100)
            self.change()

    def stop_reading(self) -> None:
        if self.reading is not None:
            try:
                self.reading.kill()
            except OSError:
                pass

    def read_aloud(self, place: bool) -> None:
        if not self.ready():
            return
        self.player._pause()
        self.stop_sound()
        legend = self.read_what.get() == "legenda"
        voice = next(key for key, name in reels_voice.VOICES.items() if name == self.reader_voice.get())
        speed, total = self.reader_speed.get(), self.final_seconds()
        rate = self.rate()
        if legend:
            said = [(a / rate, text) for a, _b, text in reels_cut.events_of(self.sources, self.kept(), self.look)
                    if any(letter.isalnum() for letter in text)]
            if not said:
                self.status.set("Ainda não há legenda. Em Legendas, clique em “Escrever o que eu falo”.")
                return
        else:
            text = self.reading_text.get("1.0", "end-1c").strip()
            if not any(letter.isalnum() for letter in text):
                self.status.set("Escreva o texto que a voz vai ler.")
                return
            said = [(0.0, text)]
        asked = legend, voice, speed, tuple(said), round(total, 2) if legend else 0
        if self.read_made and self.read_made[0] == asked and self.read_made[1].is_file():
            self.use_reading(place, legend, self.read_made[1], said, 0)
            return
        root, folder = self.studio.root, self.sound_folder()

        def work(report, progress):
            report("A voz está lendo… A primeira vez demora um pouco.")
            made = [folder / f"frase{n}.wav" for n in range(len(said))]
            try:
                lengths = reels_voice.speak(root, [(text, target) for (_, text), target in zip(said, made)], voice,
                                            speed, progress=lambda done: progress(done, 1),
                                            started=lambda process: setattr(self, "reading", process))
            except reels_voice.VoiceError as error:
                if self.reading is not None and self.reading.poll() not in (None, 0):
                    return lambda: self.status.set("Parei. Nada mudou.")
                raise reels_cut.CutError(str(error)) from error
            finally:
                self.reading = None
            target, late = made[0], 0
            if legend:
                report("Encaixando a voz no tempo da legenda…")
                target = folder / "lida.wav"
                late = fit_reading(root, [start for start, _ in said], made, lengths, total, target)
            return lambda: (setattr(self, "read_made", (asked, target)),
                            self.use_reading(place, legend, target, said, late))

        self.start("read", "A voz está lendo…", work)

    def use_reading(self, place: bool, legend: bool, target: Path, said: list, late: int) -> None:
        if not place:
            self.play_file(target)
            self.status.set("Tocando. Gostou? Clique em Pôr no vídeo.")
            return
        start = 0.0 if legend else self.final_time(self.player.position)
        label = "Voz lendo a legenda" if legend else " ".join(said[0][1].split())
        if not self.add_speech(target, start, label):
            self.status.set("Não consegui pôr a fala. Tire algum som antes.")
            return
        seconds = extra.wav_seconds(target)
        if late:
            self.status.set(f"Voz colocada, mas {late} frase(s) não couberam até o fim do vídeo.")
        elif not legend and start + seconds > self.final_seconds() + .1:
            self.status.set("Voz colocada, mas a fala passa do fim do vídeo. Comece antes ou escolha Rápido.")
        else:
            self.status.set("Voz colocada. Ela entra quando você salvar.")

    # -- filtros -------------------------------------------------------------
    def fresh_filters(self) -> None:
        self.filter_list.fill(self.filter_names())
        if self.filter_var.get() not in reels_photo_edit.FILTERS:
            self.change()

    def pick_style(self) -> None:
        if not self.ready():
            return
        types = " ".join(f"*{suffix}" for suffix in sorted(PHOTO_SUFFIXES))
        name = filedialog.askopenfilename(parent=self.window, title="Escolha a foto de exemplo",
                                          filetypes=[("Fotos", types), ("Todos os arquivos", "*.*")])
        if name:
            self.copy_style(lambda report: Path(name))

    def link_style(self) -> None:
        if not self.ready():
            return
        from reels_photo_link import PhotoLinkError, address_from, fetch
        try:
            text = self.window.clipboard_get().strip()
            address_from(text)
        except tk.TclError:
            self.fail("Copie primeiro o link da foto e clique de novo.")
            return
        except PhotoLinkError as error:
            self.fail(str(error))
            return
        root = self.studio.root

        def find(report) -> Path:
            try:
                found = fetch(root, text, report)
            except PhotoLinkError as error:
                raise reels_cut.CutError(str(error)) from error
            return Path(found[0] if isinstance(found, (list, tuple)) else found)

        self.copy_style(find)

    def copy_style(self, find) -> None:
        """Passa a luz e as cores de uma foto de exemplo para o vídeo, como um filtro novo."""
        self.player._pause()
        frame = self.frame_now()
        if frame is None:
            self.fail("Espere o vídeo aparecer e tente de novo.")
            return
        frame, folder = frame.copy(), self.studio.root / "Filtros"

        def work(report, progress):
            import reels_lightroom
            path = find(report)
            report("Copiando as cores…")
            try:
                example = read_photo(path, max_edge=1024)
                name = reels_lightroom.keep("Estilo copiado", reels_lightroom.like(frame, example), folder,
                                            "copiado de uma foto")
            except (OSError, ValueError) as error:
                raise reels_cut.CutError("Não consegui usar essa foto. Escolha outra.") from error

            def done():
                self.filter_list.fill(self.filter_names())
                self.filter_var.set(name)
                self.change()
                self.status.set(f"Pronto: o filtro “{name}” imita a foto. Ele fica guardado na lista de filtros.")

            return done

        self.start("extra", "Abrindo a foto de exemplo…", work)

    # -- batidas da música ----------------------------------------------------
    def find_beats(self) -> None:
        if not self.beats_on.get() or not self.ready():
            self.draw()
            return
        if self.music is None:
            self.beats_on.set(False)
            self.fail("Escolha uma música de fundo primeiro, aqui em Áudio.")
            return
        path, root = self.music.path, self.studio.root
        python = root / "Ferramentas" / "plugins" / "audio" / "Scripts" / "python.exe"
        if self.beats and self.beats[0] == path:
            self.draw()
            return
        if not python.is_file():
            self.beats_on.set(False)
            self.fail("A parte que acha as batidas não está instalada.")
            return
        self.player._pause()

        def work(report, progress):
            report("Procurando as batidas da música…")
            scratch = root / "Temp"
            scratch.mkdir(exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="corte_", dir=scratch) as folder:
                sound = Path(folder) / "musica.wav"
                reels_cut._pipe(root, ["-i", path, "-map", "0:a:0", "-ac", "1", "-ar", "22050", "-t", "1800", sound])
                process = extra.start([python, "-B", Path(__file__).with_name("reels_beat.py"), sound, "1800"],
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                try:
                    found = json.loads(process.communicate(timeout=180)[0] or b"[]")
                except (subprocess.TimeoutExpired, ValueError):
                    process.kill()
                    found = []

            def done():
                if not found:
                    self.beats_on.set(False)
                    self.status.set("Não achei batidas nessa música.")
                    return
                self.beats = path, tuple(found)
                self.draw()
                self.status.set("Batidas marcadas na barra. Clique perto de um risco e o ponto gruda nele.")

            return done

        self.start("extra", "Procurando as batidas da música…", work)

    def beat_points(self) -> list[float]:
        """As batidas levadas para a barra, que anda no tempo do vídeo original."""
        if (not self.beats or not self.beats_on.get() or self.music is None or self.beats[0] != self.music.path
                or not self.pieces or not self.sources):
            return []
        segs, total, rate = self.segs(), self.final_seconds(), self.rate()
        return [timing.moment_of(segs, beat, rate) for beat in self.beats[1] if beat < total]

    # -- zoom ----------------------------------------------------------------
    def set_zoom(self) -> None:
        if not self.ready():
            return
        percent = self.zoom_var.get()
        if not percent or self.zoom_points and len(self.zoom_centers) == len(self.sources):
            self.zoom = percent
            self.change()
            self.player.redraw()
            return
        self.player._pause()
        root, source, more = self.studio.root, self.source, self.look.more
        sources, phrases, total = list(self.sources), list(self.phrases), self.duration

        def work(report, progress):
            pauses = []
            if not phrases:
                try:
                    pauses = reels_cut.find_pauses(root, source, "Médio", more) or []
                except reels_cut.CutError:
                    pauses = []
            points = fx.switch_points(phrases, pauses, total)
            centers = []
            for number, item in enumerate(sources):
                report("Procurando o rosto…")
                light = reels_prefs.light(root)
                centers.append(fx.CENTER if light else fx.face_center(root, item.path, item.seconds))
                progress(number + 1, len(sources))

            def done():
                self.zoom, self.zoom_points, self.zoom_centers = percent, points, tuple(centers)
                self.change()
                self.status.set("Zoom ligado. Avance o vídeo para ver onde ele entra.")

            return done

        self.start("extra", "Preparando o zoom…", work)

    # -- fundo verde ---------------------------------------------------------
    def frame_now(self) -> Image.Image | None:
        player = self.player
        if player is None or player.last is None or player.media is None:
            return None
        return Image.frombuffer("RGB", (player.media.width, player.media.height), player.last, "raw", "RGB", 0, 1)

    def show_chroma(self) -> None:
        if self.chroma is None:
            self.chroma_panel.pack_forget()
            self.chroma_holder.configure(height=1)
        else:
            self.chroma_panel.pack(fill="x")
            self.key_text.set(f"Cor que sai: {self.chroma.color}. Força: {self.chroma.strength}")
        self.pick_button.configure(text="Cancelar" if self.picking else "Escolher a cor no vídeo")

    def toggle_chroma(self) -> None:
        if not self.ready():
            return
        self.picking = False
        if self.chroma_var.get():
            frame = self.frame_now()
            self.chroma = fx.Chroma(color=fx.guess_color(frame) if frame else "#00c000")
            self.chroma_strength.set(self.chroma.strength)
            self.chroma_kind.set(self.chroma.kind)
        else:
            self.chroma = None
        self.show_chroma()
        self.change()

    def set_chroma(self, **changes) -> None:
        if not self.ready() or self.chroma is None:
            return
        kind = changes.get("kind", self.chroma_kind.get())
        self.chroma_kind.set(kind)
        if kind != "cor" and not changes.get("picture", self.chroma.picture):
            self.pick_background(kind)
            return
        self.chroma = replace(self.chroma, strength=int(round(self.chroma_strength.get())), **dict(changes, kind=kind))
        self.show_chroma()
        self.change()

    def pick_fill(self) -> None:
        color = colorchooser.askcolor(parent=self.window, title="Cor do fundo")[1]
        if color:
            self.set_chroma(fill=color, kind="cor")

    def pick_background(self, kind: str = "") -> None:
        if self.chroma is None:
            return
        kind = kind or ("desfocar" if self.chroma.kind == "desfocar" else "foto")
        name = filedialog.askopenfilename(parent=self.window, title="Escolha a foto de fundo", filetypes=PHOTOS)
        if name:
            self.set_chroma(picture=name, kind=kind)
        else:
            self.chroma_kind.set(self.chroma.kind)

    def pick_key(self) -> None:
        if not self.ready() or self.chroma is None:
            return
        self.player._pause()
        self.picking = not self.picking
        self.show_chroma()
        self.player.redraw()
        if self.picking:
            self.status.set("Clique no fundo que deve sair.")

    def take_key(self, x: int, y: int) -> None:
        """Clique no quadro original: a cor do ponto vira a que sai."""
        frame = self.frame_now()
        self.picking = False
        if frame is not None:
            x, y = min(max(2, x), frame.width - 3), min(max(2, y), frame.height - 3)
            patch = list(frame.crop((x - 2, y - 2, x + 3, y + 3)).getdata())
            color = "#%02x%02x%02x" % tuple(sorted(p[i] for p in patch)[len(patch) // 2] for i in range(3))
            self.set_chroma(color=color)
            self.status.set("Cor escolhida. Ajuste a força se sobrar fundo ou sumir um pedaço da pessoa.")
        self.show_chroma()
        self.player.redraw()

    def seg_now(self):
        segs = self.segs()
        if not segs:
            return None
        if self.talk:
            left = self.talk["moment"] * self.rate()
            for seg in segs:
                if left < seg.frames:
                    return seg
                left -= seg.frames
            return segs[-1]
        at = self.player.position
        return next((s for s in segs if not s.hold and s.at <= at < s.at + s.end - s.start), None)

    def effects_on(self) -> bool:
        if self.look.chroma:
            return True
        if not self.look.zoom:
            return False
        seg = self.seg_now()
        return bool(seg and seg.zoom)

    def with_effects(self, image: Image.Image) -> Image.Image:
        """Zoom e fundo trocado num quadro da prévia, como no vídeo salvo."""
        look = self.look
        seg = self.seg_now() if look.zoom else None
        if seg and seg.zoom:
            center = look.zoom_centers[seg.source] if seg.source < len(look.zoom_centers) else fx.CENTER
            image = fx.zoom_image(image, look.zoom, center)
        if look.chroma:
            picture = None
            if look.chroma.kind != "cor":
                key = look.chroma.picture, look.chroma.kind
                if self.photo_cache[0] != key:
                    try:
                        with Image.open(look.chroma.picture) as opened:
                            picture = ImageOps.exif_transpose(opened).convert("RGB")
                        picture.thumbnail((960, 960))
                        if look.chroma.kind == "desfocar":
                            picture = fx.blurred(picture)
                    except OSError:
                        picture = None
                    self.photo_cache = key, picture
                picture = self.photo_cache[1]
            image = fx.chroma_image(image, look.chroma, picture)
        return image

    # -- enquadramento -----------------------------------------------------------
    def draw_framing(self, where) -> None:
        studio, px = self.studio, self.studio.px
        box = self.frame_box = tk.Frame(where, bg=theme.BG)
        self.frame_bg = tk.StringVar(master=box, value="blur")
        self.pair(box, ("Preencher", "Caber inteiro"), (lambda: self.set_frame(0.0), lambda: self.set_frame(1.0)),
                  pady=(px(4), 0))
        self.frame_text = tk.StringVar(master=box)
        self.keep(studio.flow(box, variable=self.frame_text, bg=theme.BG), pady=(px(3), 0))
        self.frame_value = tk.DoubleVar(master=box, value=1.0)
        self.frame_scale = self.scale(box, self.frame_value, 1, 3, self.slide_frame)
        self.frame_scale.bind("<ButtonPress-1>", lambda _event: self.keep_framing(), add="+")
        self.frame_backs = self.choices(box, self.frame_bg, [("Desfocado", "blur"), ("Preto", "black"),
                                                             ("Branco", "white")], self.change)

    def framing_fields(self, ratio: str) -> dict:
        size, pan, back = self.frame_size, self.frame_pan, self.frame_bg.get()
        if ratio == "original":
            return {"fit": "cover", "size": 0.0, "pan": (0.5, 0.5)}
        if not size:
            return {"fit": "cover", "size": 0.0, "pan": pan}
        if size == 1 and pan == (0.5, 0.5) and back == "blur":
            return {"fit": "blur", "size": 0.0, "pan": pan}
        return {"fit": back, "size": size, "pan": pan}

    def apply_framing(self, look: reels_cut.Look) -> None:
        self.frame_size = 0.0 if look.fit == "cover" and not look.size else look.size or 1.0
        self.frame_pan = tuple(look.pan)
        self.frame_bg.set(look.fit if look.fit in ("black", "white") else "blur")

    def filling(self) -> float:
        """O "preencher", contado em vezes o "caber inteiro"."""
        width, height = self.sources[0].size[::-1] if self.look.turns % 2 else self.sources[0].size
        wide, tall = reels_cut.crop_box(width, height, reels_photo_edit.ratio_of(self.look.ratio))
        return max(width / wide, height / tall)

    def show_framing(self) -> None:
        if not self.sources or self.look.ratio == "original":
            self.frame_box.pack_forget()
            self.post_note.pack(fill="x", pady=(self.studio.px(3), 0))
            return
        self.post_note.pack_forget()
        self.frame_box.pack(fill="x")
        full = self.filling()
        now = self.frame_size or full
        self.frame_scale.configure(to=max(full * 3, now))
        self.frame_value.set(now)
        post = reels_formats.POSTS.get(self.look.ratio)
        out = f"Sai em {post.width} × {post.height}. " if post else ""
        self.frame_text.set(f"{out}Tamanho {round(now / full * 100)}%: arraste o vídeo.")
        if self.frame_size and self.frame_size < full - .01:  # só quando sobra espaço
            self.frame_backs.pack(fill="x", padx=(0, self.studio.px(4)))
        else:
            self.frame_backs.pack_forget()

    def set_frame(self, size: float) -> None:
        if not self.ready():
            return
        self.keep_framing()
        self.frame_size, self.frame_pan = size, (0.5, 0.5)
        self.change()

    def slide_frame(self) -> None:
        if not self.ready() or self.look.ratio == "original":
            return
        value, full = self.frame_value.get(), self.filling()
        self.frame_size = 0.0 if abs(value / full - 1) < .03 else 1.0 if value < 1.03 else round(value, 3)
        self.change()

    def keep_framing(self) -> None:
        """Guarda o enquadramento de antes, para o "Desfazer"."""
        if self.ready() and (not self.history or self.history[-1]["frame"] != self.framing_now()
                             or self.history[-1]["pieces"] != self.pieces):
            self.remember()
            self.sync()

    def framing_now(self) -> tuple:
        return self.frame_size, self.frame_pan, self.frame_bg.get()

    def pan_frame(self, dx: float, dy: float) -> None:
        """Arrasta a cena dentro do formato. ``dx`` e ``dy``: fração do quadro pronto."""
        first = self.sources[0].size
        source = self.sources[join.locate(self.sources, self.player.position)[0]].size
        (wide, tall), _cut, _seen, _corner = reels_cut.placement(source, first, self.look)
        width, height = source[::-1] if self.look.turns % 2 else source
        covering = not self.frame_size
        scale = max(wide / width, tall / height) if covering else min(wide / width, tall / height) * self.frame_size
        pan = []
        for moved, frame, length, now in zip((dx, dy), (wide, tall), (width, height), self.drag_from):
            slack = frame - length * scale
            pan.append(round(min(1.0, max(0.0, now + moved * frame / slack)), 4) if abs(slack) > 2 else now)
        if tuple(pan) != self.frame_pan:
            self.frame_pan = tuple(pan)
            self.change()

    # -- olhar de perto ---------------------------------------------------------
    def draw_lens(self) -> None:
        px = self.studio.px
        label = self.compare_label = tk.Label(self.holder, text="Antes e depois", bg="#1c1c20", fg="white",
                                              font=theme.BODY, cursor="hand2", padx=px(9), pady=px(2))
        label.bind("<Button-1>", lambda _event: self.compare())
        theme.tooltip(label, "Ver o vídeo original ao lado de como ficou. Arraste a linha.")
        lens = self.lens = tk.Frame(self.holder, bg="#1c1c20")
        self.lens_text = tk.StringVar(master=lens, value="100%")
        for text, action, tip in (("−", lambda: self.closer(1 / 1.5), "Afastar"), (None, lambda: self.closer(0), "Ver tudo"),
                                  ("+", lambda: self.closer(1.5), "Ver de perto. A roda do mouse também aproxima.")):
            label = tk.Label(lens, text=text or "", bg="#1c1c20", fg="white", font=theme.BODY if text is None else theme.BOLD,
                             cursor="hand2", padx=px(9), pady=px(2))
            if text is None:
                label.configure(textvariable=self.lens_text, width=5, padx=0)
            label.pack(side="left")
            label.bind("<Button-1>", lambda _event, action=action: action())
            theme.tooltip(label, tip)

    # -- antes e depois -----------------------------------------------------------
    def compare(self, on: bool | None = None) -> None:
        on = not self.comparing if on is None else on
        if on and (self.player is None or self.player.media is None):
            return
        self.comparing, self.divide = on, .5
        self.compare_label.configure(text="Sair da comparação" if on else "Antes e depois")
        if self.player is not None:
            self.player.redraw()
            self.draw_handles()

    def move_divide(self, x: int) -> None:
        self.divide = min(max(x / (self.player.shown_size or (1, 1))[0], 0), 1)
        self.player.redraw()

    def draw_divide(self) -> None:
        canvas, px = self.player.canvas, self.studio.px
        canvas.delete("antes")
        if not self.comparing or self.picking or not self.player.shown_size:
            return
        width, height = self.player.shown_size
        x, dot, middle = width * self.divide, px(13), height / 2
        canvas.create_line(x, 0, x, height, fill="white", width=px(2), tags="antes")
        canvas.create_oval(x - dot, middle - dot, x + dot, middle + dot, fill="white", outline="#1c1c20", tags="antes")
        canvas.create_text(x, middle, text="↔", fill="#1c1c20", font=theme.BOLD, tags="antes")
        for text, place, anchor in (("Antes", px(10), "nw"), ("Depois", width - px(10), "ne")):
            shown = canvas.create_text(place, px(10), text=text, fill="white", font=theme.BOLD, anchor=anchor, tags="antes")
            box = canvas.bbox(shown)
            canvas.create_rectangle(box[0] - px(6), box[1] - px(3), box[2] + px(6), box[3] + px(3), fill="#1c1c20",
                                    outline="", tags="antes")
            canvas.tag_raise(shown)

    def view_box(self) -> tuple[float, float, float]:
        """(esquerda, topo, aproximação) da parte do quadro que a prévia mostra."""
        half = .5 / self.view_zoom
        x, y = (min(1 - half, max(half, value)) for value in self.view_at)
        return x - half, y - half, self.view_zoom

    def seen_point(self, x: int, y: int) -> tuple[float, float]:
        """Ponto clicado na prévia, em fração do quadro inteiro."""
        width, height = self.player.shown_size or (1, 1)
        left, top, near = self.view_box()
        return left + x / width / near, top + y / height / near

    def closer(self, times: float, at: tuple[int, int] | None = None) -> None:
        """Aproxima ou afasta a vista, sem mudar o vídeo. O ponto debaixo do mouse fica no lugar; 0 mostra tudo."""
        if self.player is None or not self.player.shown_size:
            return
        width, height = self.player.shown_size
        spot = at or (width / 2, height / 2)
        point = self.seen_point(*spot)
        near = min(6.0, max(1.0, self.view_zoom * times)) if times else 1.0
        near = 1.0 if near < 1.05 else near
        self.view_zoom = near
        self.view_at = tuple(p - s / full / near + .5 / near for p, s, full in zip(point, spot, (width, height)))
        self.view_at = tuple(v + .5 / near for v in self.view_box()[:2])
        self.lens_text.set(f"{round(near * 100)}%")
        self.player.redraw()

    def wheel(self, event) -> str:
        if self.ready():
            self.closer(1.25 if event.delta > 0 else .8, (event.x, event.y))
        return "break"

    # -- alças em cima do vídeo ---------------------------------------------------
    def on_screen(self, u: float, v: float) -> tuple[float, float]:
        """De fração do quadro inteiro para o ponto na prévia."""
        (wide, high), (left, top, near) = self.player.shown_size, self.view_box()
        return (u - left) * near * wide, (v - top) * near * high

    def handles(self) -> dict | None:
        """O que dá para puxar agora: a figurinha escolhida (aba Figuras) ou o enquadramento."""
        player = self.player
        if (player is None or not player.shown_size or player.playing or self.picking or self.choosing_area or self.talk or self.comparing
                or self.job is not None or not self.pieces or player.media is None):
            return None
        wide, high = player.shown_size
        thing = None
        if (self.tab.get() == "figuras" and self.front == "tela" and self.insets):
            item = self.insets[self.chosen_inset]
            out = self.out_size()
            left, top, w, h = inset.box_of(item, out)
            if inset.visible(item, self.final_time(player.position)):
                corners = self.on_screen(left / out[0], top / out[1]) + self.on_screen((left + w) / out[0], (top + h) / out[1])
                thing, middle = "tela", self.on_screen(item.x, item.y)
        elif (self.tab.get() == "figuras" and self.stickers
                and stickers.visible(self.stickers[self.chosen_sticker], self.final_time(player.position))):
            item = self.where_is(self.stickers[self.chosen_sticker])
            box = stickers.box_of(item, (wide, high))
            corners = self.on_screen(box[0] / wide, box[1] / high) + self.on_screen(box[2] / wide, box[3] / high)
            thing = "figura"
            middle = self.on_screen(item.x, item.y)
        elif self.look.ratio != "original" and self.sources:
            first = self.sources[0].size
            source = self.sources[join.locate(self.sources, player.position)[0]].size
            frame, _cut, _seen, _corner = reels_cut.placement(source, first, self.look)
            width, height = source[::-1] if self.look.turns % 2 else source
            covering = not self.frame_size
            scale = max(frame[0] / width, frame[1] / height) if covering else \
                min(frame[0] / width, frame[1] / height) * self.frame_size
            size = width * scale / frame[0], height * scale / frame[1]
            at = [(1 - part) * pan for part, pan in zip(size, self.frame_pan)]
            corners = self.on_screen(*at) + self.on_screen(at[0] + size[0], at[1] + size[1])
            thing = "quadro"
            middle = (corners[0] + corners[2]) / 2, (corners[1] + corners[3]) / 2
        if thing is None:
            return None
        edge = self.studio.px(8)  # as bolinhas ficam sempre dentro da prévia
        left, top, right, bottom = (min(limit - edge, max(edge, value))
                                    for value, limit in zip(corners, (wide, high, wide, high)))
        points = {"canto1": (left, top), "canto2": (right, top), "canto3": (left, bottom), "canto4": (right, bottom)}
        if thing == "figura" and self.stickers[self.chosen_sticker].kind != "esconder":
            below = bottom + self.studio.px(20)
            points["girar"] = (left + right) / 2, below if below < high - edge else max(edge, top - self.studio.px(20))
        return {"thing": thing, "points": points, "box": (left, top, right, bottom), "middle": middle}

    def draw_handles(self) -> None:
        player = self.player
        if player is None or player.closed.is_set():
            return
        canvas, px = player.canvas, self.studio.px
        canvas.delete("alca")
        found = self.handles()
        if not found:
            return
        if found["thing"] == "figura":
            canvas.create_rectangle(*found["box"], outline="#ffffff", dash=(4, 3), tags="alca")
        for name, (x, y) in found["points"].items():
            radius = px(10) if name == "girar" else px(6)
            canvas.create_oval(x - radius, y - radius, x + radius, y + radius, fill="#ffffff", outline="#333333",
                               tags="alca")
            if name == "girar":
                canvas.create_text(x, y, text="↻", fill="#111111", font=(theme.FONT, 11, "bold"), tags="alca")

    def take_handle(self, x: int, y: int) -> bool:
        """Clique numa bolinha: começa a mudar o tamanho ou a girar."""
        found = self.handles()
        if not found:
            return False
        name, spot = min(found["points"].items(), key=lambda item: math.hypot(item[1][0] - x, item[1][1] - y))
        if math.hypot(spot[0] - x, spot[1] - y) > self.studio.px(13):
            return False
        middle = found["middle"]
        if name == "girar":
            item = self.stickers[self.chosen_sticker]
            self.handle = "girar", middle, math.atan2(y - middle[1], x - middle[0]), item.turn
        elif found["thing"] == "tela":
            far = max(1.0, math.hypot(x - middle[0], y - middle[1]))
            self.handle = "tela", middle, far, self.insets[self.chosen_inset].size
        elif found["thing"] == "figura":
            far = max(1.0, math.hypot(x - middle[0], y - middle[1]))
            self.handle = "figura", middle, far, self.stickers[self.chosen_sticker].size
        else:
            self.player._pause()
            self.keep_framing()
            far = max(1.0, math.hypot(x - middle[0], y - middle[1]))
            self.handle = "quadro", middle, far, self.frame_size or self.filling()
        return True

    def pull_handle(self, x: int, y: int) -> None:
        kind, middle, start, value = self.handle
        if kind == "girar":
            turned = value + math.degrees(math.atan2(y - middle[1], x - middle[0]) - start)
            turned = round((turned + 180) % 360 - 180)
            self.set_sticker(turn=0 if abs(turned) < 5 else turned)
        else:
            factor = math.hypot(x - middle[0], y - middle[1]) / start
            if kind == "tela":
                self.set_inset(size=round(min(100, max(10, value * factor))))
            elif kind == "figura":
                self.set_sticker(size=round(min(100, max(5, value * factor))))
            else:
                full = self.filling()
                size = min(full * 3, max(1.0, value * factor))
                self.frame_size = 0.0 if abs(size / full - 1) < .03 else 1.0 if size < 1.03 else round(size, 3)
                self.change()
        self.load_sticker()

    # -- onde os botões da rede cobrem ---------------------------------------
    def draw_guide(self) -> None:
        """Só na prévia: a área que nomes e botões do Instagram, TikTok etc. não cobrem."""
        player = self.player
        if player is None or player.shown_size is None:
            return
        self.draw_divide()
        self.draw_handles()
        canvas = player.canvas
        canvas.delete("guia")
        post = reels_formats.POSTS.get(self.look.ratio)
        if not post or post.place not in GUIDED or post.ratio > .6 or self.picking or self.job is not None:
            return
        wide, high = player.shown_size
        left, top, near = self.view_box()
        box = tuple((value - (left, top)[n % 2]) * near * (wide, high)[n % 2]
                    for n, value in enumerate((.05, .12, .86, .78)))
        for color, offset in (("#000000", 5), ("#ffffff", 0)):
            canvas.create_rectangle(*box, outline=color, dash=(5, 5), dashoffset=offset, tags="guia")
        canvas.create_text(box[0] + 3, box[3] + 3, anchor="nw", text="abaixo ficam nome e botões", fill="#ffffff",
                           font=(theme.FONT, 8), tags="guia")

    # -- tremido e estado ----------------------------------------------------
    def set_steady(self) -> None:
        if self.ready():
            self.steady = self.steady_var.get()
            self.change()

    def sync_extras(self) -> None:
        self.sync_censor()
        self.draw_art()
        self.load_motion()
        self.mute_var.set(self.volume_var.get() < 3)
        if self.pieces and self.chosen < len(self.pieces):
            start, end, _ = self.pieces[self.chosen]
            self.piece_speed.set(timing.speed_at(self.speeds, (start + end) / 2))
