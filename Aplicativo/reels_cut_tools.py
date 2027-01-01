"""Coluna de ajustes do "Cortar vídeo": as abas e o que mexe no vídeo inteiro.

``Tools`` é a parte de ``CutPage`` que cuida desses controles. Fica aqui para a aba principal continuar curta.
"""

from __future__ import annotations

from dataclasses import replace
import math
from pathlib import Path
from queue import Empty
import shutil
import tempfile
import time
import tkinter as tk
import wave
from tkinter import colorchooser, filedialog, ttk

import reels_cut
import reels_cut_draft as draft
import reels_cut_extra as extra
import reels_cut_join as join
import reels_cut_layers as layers
import reels_cut_time as timing
import reels_formats
import reels_photo_edit
import reels_preview
from reels_modes import Modes
import reels_stickers as stickers
import reels_theme as theme
import reels_tiles

NO_POST = "Escolha onde vai postar"
FREE_POST = "Sem formato (tamanho original)"
TABS = {"cortar": ("cut", "Cortar", "Cortar o vídeo", "Tire as pausas, mude a velocidade ou salve só um canto da tela."),
        "som": ("music", "Áudio", "Áudio", "Música, volume, sua voz e sons."),
        "texto": ("letters", "Texto", "Texto", "Escreva e arraste o texto em cima do vídeo."),
        "legenda": ("captions", "Legendas", "Legendas", "Escreve sozinho o que é falado no vídeo."),
        "figuras": ("sticker", "Figurinhas", "Figurinhas", "Emoji, seta, sua logo ou esconder alguma coisa."),
        "efeitos": ("effects", "Efeitos", "Efeitos", "Zoom nas falas e efeitos na imagem."),
        "filtros": ("palette", "Filtros", "Filtros", "Mude as cores do vídeo."),
        "ajustes": ("light", "Ajustes", "Luz e cor", "Clareie, escureça e mude as cores do vídeo."),
        "formato": ("crop", "Formato", "Formato", "Onde vai postar, tamanho e girar."),
        "juntar": ("add", "Juntar", "Juntar vídeos", "Coloca outro vídeo no final deste.")}
LOOKS = {"contorno": "Borda", "caixa": "Caixa", "simples": "Simples"}
COLORS = ("#ffffff", "#111111", "#ffd43b", "#ff4d4d", "#ff7ac8", "#4dabf7", "#51cf66")
MUSIC_TYPES = [("Música ou som", ("*.mp3", "*.m4a", "*.aac", "*.wav", "*.ogg", "*.opus", "*.flac", "*.wma", "*.mp4")),
               ("Todos os arquivos", "*.*")]


def clock(seconds: float) -> str:
    minutes, rest = divmod(max(0.0, seconds), 60)
    return f"{int(minutes)}:{rest:04.1f}".replace(".", ",")

TONE = {"Luz": (("brightness", "Brilho", -100, "Clareia ou escurece o vídeo."), ("contrast", "Contraste", -100, "Diferença entre o claro e o escuro."),
                ("exposure", "Exposição", -100, "Mais ou menos luz no vídeo todo, como na câmera."),
                ("highlights", "Realces", -100, "Só as partes claras, como o céu."), ("shadows", "Sombras", -100, "Só as partes escuras.")),
        "Cor": (("saturation", "Saturação", -100, "Deixa as cores mais fortes ou mais fracas."),
                ("warmth", "Temperatura", -100, "Para a esquerda, mais azul. Para a direita, mais amarelo."),
                ("tint", "Matiz", -100, "Para a esquerda, mais verde. Para a direita, mais rosa.")),
        "Efeitos": (("haze", "Desembaçar", 0, "Tira a névoa."), ("fade", "Desbotar", 0, "Cara de filme antigo."))}


class Tools(Modes):
    first_tab = "cortar"

    # -- montagem ------------------------------------------------------------
    def draw_adjustments(self, box: tk.Frame) -> None:
        studio, px = self.studio, self.studio.px
        self.controls: list = []
        self.texts: list[extra.Title] = []
        self.chosen_text = 0
        self.music: extra.Music | None = None
        self.voice: extra.Voice | None = None
        self.talk: dict | None = None  # gravando ou ouvindo a narração
        self.pause_base = self.pause_applied = None
        self.loading = False
        self.speed_var = tk.StringVar(master=box, value="1.0")
        self.ratio_var = tk.StringVar(master=box, value="original")
        self.filter_var = tk.StringVar(master=box, value="Original")
        self.volume_var = tk.DoubleVar(master=box, value=100)
        self.volume_text = tk.StringVar(master=box, value="Volume do vídeo: 100%")
        self.flip_var, self.fade_var, self.clean_var = (tk.BooleanVar(master=box) for _ in range(3))
        self.turns = 0

        self.tab = tk.StringVar(master=box, value=self.first_tab)
        self.tabs = self.draw_rail(self.adjust_box, box, TABS, before=self.adjust_top)
        self.late = tk.Frame(self.adjust_top, bg=theme.BG)  # só aparece quando o vídeo passa do tempo da rede
        self.late_text = tk.StringVar(master=box)
        studio.flow(self.late, variable=self.late_text, color=theme.ERROR, bg=theme.BG).pack(fill="x")
        self.parts_button = self.press(self.late, "", self.save_parts, pady=(px(4), 0))
        self.draw_cut_tab(self.tabs["cortar"])
        self.draw_format_tab(self.tabs["formato"])
        self.tone_vars = {}
        self.draw_filter_tab(self.tabs["filtros"])
        self.draw_tone_tab(self.tabs["ajustes"])
        self.draw_caption_section(self.tabs["legenda"])
        self.draw_sound_tab(self.tabs["som"])
        self.draw_text_tab(self.tabs["texto"])
        self.draw_sticker_tab(self.tabs["figuras"])
        self.draw_join_tab(self.tabs["juntar"])
        self.draw_effects_tab(self.tabs["efeitos"])
        self.press(self.adjust_box, "‹ Escolher outra gravação", self.leave, style="Bg.Ghost.TButton", side="bottom", pady=(px(6), 0))
        self.show_tab()

    def keep(self, widget, **pack):
        widget.pack(**{"fill": "x", "padx": (0, self.studio.px(4)), **pack})
        if not isinstance(widget, (tk.Frame, tk.Label)):
            self.controls.append(widget)
        return widget

    def press(self, parent, text, action, *, style="Bg.TButton", **pack):
        if text not in reels_tiles.LOOK:
            return self.keep(self.studio.button(parent, text, action, style=style), **pack)
        last = (parent.pack_slaves() or [None])[-1]  # ações seguidas ficam lado a lado
        count = getattr(last, "tools", 3)
        if count >= 3:
            last = self.keep(tk.Frame(parent, bg=theme.BG), pady=(self.studio.px(4), 0))
            for column in range(3):
                last.grid_columnconfigure(column, weight=1, uniform="tools")
            count = 0
        last.tools = count + 1
        made = reels_tiles.Tool(last, text, action)
        made.grid(row=0, column=count, sticky="nsew", padx=1)
        self.controls.append(made)
        return made

    def heading(self, parent, text="", variable=None):
        px = self.studio.px
        self.keep(self.studio.label(parent, text, variable=variable, color=theme.MUTED, bg=theme.BG),
                  pady=(px(10), px(3)))

    def hint(self, parent, text):
        label = self.keep(self.studio.flow(parent, text, bg=theme.BG), pady=(self.studio.px(6), 0))
        label.configure(font=(theme.FONT, 9))

    def check(self, parent, text, variable, action=None):
        return self.keep(ttk.Checkbutton(parent, text=text, variable=variable, command=action or self.change,
                                         style="Bg.TCheckbutton"), pady=(self.studio.px(6), 0))

    def choices(self, parent, variable, options, action, columns: int = 3, always: bool = False):
        grid = self.keep(tk.Frame(parent, bg=theme.BG))
        made = reels_tiles.choices(grid, options, variable, action)
        if not always:
            self.controls.extend(made)
        return grid

    def scale(self, parent, variable, low, high, action):
        return self.keep(ttk.Scale(parent, from_=low, to=high, variable=variable, command=lambda _value: action(),
                                   style="Horizontal.TScale"))

    def draw_cut_tab(self, tab) -> None:
        px = self.studio.px
        self.area_button = self.press(tab, "Escolher só uma parte da tela", self.choose_area, pady=(px(8), 0))
        theme.tooltip(self.area_button, "Desenhe um quadrado em cima do vídeo. Só aquele canto é salvo.")
        self.heading(tab, "Tirar pausas da fala")
        self.strength = tk.StringVar(master=tab, value="Médio")
        self.choices(tab, self.strength, [(name, name) for name in extra.PAUSES], lambda: None)
        self.press(tab, "Tirar pausas", self.cut_pauses, pady=(px(4), 0))
        self.hint(tab, "Para trazer uma pausa de volta, clique no pedaço removido na barra e em Trazer de volta.")
        self.heading(tab, "Velocidade do vídeo todo")
        self.choices(tab, self.speed_var, [(f"{speed:g}x".replace(".", ","), str(speed)) for speed in reels_cut.SPEEDS],
                     self.change)
        self.check(tab, "Começo e fim suaves", self.fade_var)
        self.hint(tab, "A velocidade e o começo suave só aparecem no vídeo salvo.")
        self.draw_cut_extras(tab)
        self.press(tab, "Salvar foto deste momento", self.save_photo, pady=(px(12), 0))

    def draw_format_tab(self, tab) -> None:
        px = self.studio.px
        where = tk.Frame(tab, bg=theme.BG)
        where.pack(fill="x", padx=(0, px(4)), pady=(0, px(8)))
        self.studio.label(where, "Onde vai postar", bg=theme.BG, bold=True).pack(fill="x", pady=(0, px(4)))
        self.post_var = tk.StringVar(master=tab, value=NO_POST)
        self.post_box = ttk.Combobox(where, textvariable=self.post_var, values=(FREE_POST, *reels_formats.titles("v")),
                                     state="readonly", height=20, font=theme.BODY)
        self.post_box.pack(fill="x")
        self.post_box.bind("<<ComboboxSelected>>", lambda _event: (self.post_box.selection_clear(), self.choose_post()))
        self.controls.append(self.post_box)
        self.post_text = tk.StringVar(master=tab)
        self.post_note = self.studio.flow(where, variable=self.post_text, bg=theme.BG)
        self.post_note.pack(fill="x", pady=(px(3), 0))
        self.draw_framing(where)
        self.heading(tab, "Tamanho")
        self.choices(tab, self.ratio_var, [("Original" if name == "original" else name, name)
                                           for name in reels_photo_edit.RATIOS], self.choose_ratio)
        self.heading(tab, "Virar")
        self.press(tab, "Girar", self.rotate)
        self.press(tab, "Espelhar", lambda: (self.flip_var.set(not self.flip_var.get()), self.mirror()))
        self.press(tab, "Voltar ao original", self.original)

    def draw_filter_tab(self, tab) -> None:
        self.filter_list = self.keep(reels_tiles.Gallery(tab, self.filter_names(), self.filter_var, self.change, self.small_filter),
                                     pady=(self.studio.px(6), 0))
        self.tone_slider(tab, "strength", "Força do filtro", 0, "")
        self.heading(tab, "Fazer um filtro novo")
        self.press(tab, "Copiar estilo de uma foto", self.pick_style)
        self.press(tab, "Usar a foto do link copiado", self.link_style)

    # -- luz e cor ------------------------------------------------------------
    def draw_tone_tab(self, tab) -> None:
        self.press(tab, "Automático", self.auto_tone)
        self.press(tab, "Zerar ajustes", lambda: self.set_tone(()))
        for title, items in TONE.items():
            box = reels_tiles.fold(tab, title, title != "Efeitos")
            for name, called, low, tip in items:
                self.tone_slider(box, name, called, low, tip)
        self.hint(tab, "Dois cliques num controle voltam ele ao começo.")

    def tone_slider(self, parent, name: str, called: str, low: int, tip: str) -> None:
        first = 100 if name == "strength" else 0
        value, shown = tk.DoubleVar(master=parent, value=first), tk.StringVar(master=parent, value=str(first))
        self.tone_vars[name] = value
        head = self.keep(tk.Frame(parent, bg=theme.BG), pady=(self.studio.px(6), 0))
        label = self.studio.label(head, called, bg=theme.BG)
        label.pack(side="left")
        if tip:
            theme.tooltip(label, tip)
        self.studio.label(head, variable=shown, color=theme.MUTED, bg=theme.BG).pack(side="right")
        value.trace_add("write", lambda *_rest: shown.set(str(round(value.get()))))
        scale = self.scale(parent, value, low, 100, self.change)
        theme.seek_bar(scale)
        scale.bind("<Double-1>", lambda _event: (value.set(first), self.change(), "break")[2])

    def tone(self) -> tuple:
        """Só o que saiu do lugar, sempre na mesma ordem."""
        now = ((name, round(self.tone_vars[name].get())) for name in reels_cut.TONES)
        return tuple((name, value) for name, value in now if value != (100 if name == "strength" else 0))

    def load_tone(self, tone) -> None:
        found = dict(tone)
        for name, variable in self.tone_vars.items():
            variable.set(found.get(name, 100 if name == "strength" else 0))

    def set_tone(self, tone) -> None:
        """Troca os ajustes de luz e cor; a força do filtro fica."""
        if self.ready():
            self.load_tone((*tone, *((name, value) for name, value in self.tone() if name == "strength")))
            self.change()

    def auto_tone(self) -> None:
        """Mede três pontos do vídeo e acerta a luz e a cor na hora, sem IA."""
        if not self.ready():
            return
        import reels_photo_auto
        frames = [self.flip.at(self.duration * part) for part in (.2, .5, .8)] if self.flip is not None else []
        frames = [frame for frame in frames if frame is not None] or [self.frame_now()]
        if frames[0] is None:
            self.fail("Espere o vídeo aparecer e tente de novo.")
            return
        plans = [reels_photo_auto.read(frame, None, []).edits for frame in frames]
        found = [(name, int(sorted(getattr(plan, name) for plan in plans)[len(plans) // 2])) for name in reels_cut.TONES if name != "strength"]
        before = self.look.tone
        self.set_tone([item for item in found if item[1]])
        self.status.set("Luz e cores acertadas. Se quiser, mexa nos controles." if self.look.tone != before else "A luz e as cores já estão boas.")

    @staticmethod
    def filter_names() -> list:
        return [(name, name) for name in reels_photo_edit.in_order()]

    @staticmethod
    def small_filter(name, image):
        return image if name == "Original" else image.filter(reels_photo_edit._table(name, 100, 0, 0, 0, 0, 0, 0, 0))

    def fresh_pictures(self) -> None:
        """As miniaturas de filtro e efeito usam o quadro que está na tela, com o vídeo parado."""
        if self.player is None or self.player.playing or self.player.sliding or not self.player.have_frame:
            return
        gallery = {"filtros": self.filter_list, "efeitos": self.effect_list}.get(self.tab.get())
        if gallery is not None and gallery.key != (key := (str(self.paths[0]), round(self.player.position, 1))):
            gallery.show(self.frame_now(), key)

    def draw_sound_tab(self, tab) -> None:
        px = self.studio.px
        self.heading(tab, variable=self.volume_text)
        self.scale(tab, self.volume_var, 0, 200, self.change)
        # Só aparece em gravações do Foco que guardaram o jogo e a voz separados.
        self.pair_spot = tk.Frame(tab, bg=theme.BG, height=1)
        self.pair_spot.pack(fill="x")
        self.pair_box = tk.Frame(self.pair_spot, bg=theme.BG)
        self.pair_levels = {}
        for key, name in (("jogo", "Som do jogo"), ("voz", "Minha voz na gravação")):
            level, text = tk.DoubleVar(master=tab, value=100), tk.StringVar(master=tab, value=f"{name}: 100%")
            self.studio.label(self.pair_box, variable=text, color=theme.MUTED, bg=theme.BG).pack(anchor="w", pady=(px(10), px(3)))
            ttk.Scale(self.pair_box, from_=0, to=300, variable=level, style="Horizontal.TScale", command=lambda _value, level=level,
                      text=text, name=name: text.set(f"{name}: {round(level.get() / 5) * 5}%")).pack(fill="x")
            self.pair_levels[key] = (level, text, name)
        self.studio.button(self.pair_box, "Mudar o som", self.change_pair, style="Bg.TButton").pack(anchor="w", pady=(px(6), 0))
        if (Path(self.studio.root) / "Ferramentas" / "plugins" / "denoise" / "deep-filter.exe").is_file():
            self.check(tab, "Reduzir ruído da voz", self.clean_var)
        self.heading(tab, "Música de fundo")
        self.music_name = tk.StringVar(master=tab, value="Nenhuma música.")
        self.keep(self.studio.flow(tab, variable=self.music_name, bg=theme.BG))
        self.press(tab, "Escolher música…", self.pick_music)
        self.music_text = tk.StringVar(master=tab, value="Volume da música: 40%")
        self.music_volume = tk.DoubleVar(master=tab, value=40)
        self.duck_var, self.soft_var = tk.BooleanVar(master=tab, value=True), tk.BooleanVar(master=tab, value=True)
        self.heading(tab, variable=self.music_text)
        self.scale(tab, self.music_volume, 0, 150, self.set_music)
        self.check(tab, "Abaixar quando há fala", self.duck_var, self.set_music)
        self.check(tab, "Entrar e sair devagar", self.soft_var, self.set_music)
        self.drop_music_button = self.press(tab, "Tirar música", self.drop_music, pady=(px(6), 0))
        self.heading(tab, "Minha voz")
        self.voice_button = self.press(tab, "Gravar minha voz", self.record_voice)
        self.listen_button = self.press(tab, "Ouvir", self.listen_voice, pady=(px(4), 0))
        self.drop_voice_button = self.press(tab, "Apagar a voz", self.drop_voice, pady=(px(4), 0))
        self.voice_text = tk.StringVar(master=tab, value="Volume da voz: 100%")
        self.voice_volume = tk.DoubleVar(master=tab, value=100)
        self.heading(tab, variable=self.voice_text)
        self.scale(tab, self.voice_volume, 0, 200, self.set_voice)
        self.hint(tab, "O vídeo toca sem som enquanto você fala. Só grava depois que você clica.")
        self.draw_sound_extras(tab)

    def show_pair(self) -> None:
        self.pair_box.pack_forget()
        self.pair_spot.configure(height=1)
        if not (self.originals and self.originals[0].name.startswith("Foco-") and self.originals[0].suffix.lower() == ".mp4"):
            return
        import foco_mistura
        if len(self.originals) == 1 and foco_mistura.has(self.studio.root, self.originals[0]):
            for level, text, name in self.pair_levels.values():
                level.set(100)
                text.set(f"{name}: 100%")
            self.pair_box.pack(fill="x")

    def change_pair(self) -> None:
        """Refaz a mistura dos dois sons dentro da gravação e abre ela de novo, com os cortes no lugar."""
        if not self.ready():
            return
        import foco_mistura
        root, path = self.studio.root, self.originals[0]
        game, voice = (round(self.pair_levels[key][0].get() / 5) * 5 for key in ("jogo", "voz"))
        if not self.flush_draft():
            self.status.set("Não consegui guardar os cortes. Tente de novo.")
            return
        kept = self.draft_path

        def work(_report, _progress):
            made = foco_mistura.prepare(root, path, game, voice)
            return lambda: self.pair_ready(made, path, kept)

        self.start("extra", "Mudando o som…", work)

    def pair_ready(self, made: Path, path: Path, kept: Path | None) -> None:
        import foco_mistura
        self.reset()

        def again(tries: int = 30) -> None:
            if not foco_mistura.swap(made, path):  # a prévia pode levar um instante para soltar o arquivo
                if tries:
                    self.window.after(150, lambda: again(tries - 1))
                    return
                made.unlink(missing_ok=True)
                self.fail("O vídeo está aberto em outro programa. Feche e tente de novo.")
            elif kept is not None:
                draft.same_video(kept, path)
            if kept is not None:
                self.resume(kept)
            else:
                self.load_videos([path])

        again()

    def draw_text_tab(self, tab) -> None:
        px = self.studio.px
        self.add_text_button = self.press(tab, "Adicionar texto", self.add_text)
        self.text_var = tk.IntVar(master=tab, value=0)
        self.text_list = self.keep(tk.Frame(tab, bg=theme.BG), pady=(px(6), 0))
        self.text_panel = tk.Frame(tab, bg=theme.BG)
        panel = self.text_panel
        self.writing = tk.Text(panel, height=2, width=10, wrap="word", bg=theme.INPUT, fg=theme.TEXT, font=theme.BODY,
                               insertbackground=theme.TEXT, relief="flat", padx=px(8), pady=px(6), highlightthickness=1,
                               highlightbackground=theme.BORDER, highlightcolor=theme.ACCENT_MARK, undo=True)
        self.writing.pack(fill="x", padx=(0, px(4)), pady=(px(4), 0))
        self.writing.bind("<<Modified>>", self.typed)
        self.start_var, self.end_var = tk.DoubleVar(master=panel), tk.DoubleVar(master=panel)
        self.start_text, self.end_text = tk.StringVar(master=panel), tk.StringVar(master=panel)
        self.size_var = tk.DoubleVar(master=panel, value=8)
        self.heading(panel, variable=self.start_text)
        self.start_scale = self.scale(panel, self.start_var, 0, 1, lambda: self.set_time("start"))
        self.heading(panel, variable=self.end_text)
        self.end_scale = self.scale(panel, self.end_var, 0, 1, lambda: self.set_time("end"))
        here = self.keep(tk.Frame(panel, bg=theme.BG), pady=(px(4), 0))
        self.controls.extend(reels_tiles.tools(here, [("Começar aqui", lambda: self.time_here("start")), ("Sumir aqui", lambda: self.time_here("end"))]))
        self.heading(panel, "Tamanho")
        self.scale(panel, self.size_var, 3, 30, self.set_style)
        self.heading(panel, "Estilo")
        self.look_var = tk.StringVar(master=panel, value="contorno")
        self.choices(panel, self.look_var, [(name, key) for key, name in LOOKS.items()], self.set_style)
        self.heading(panel, "Letra")
        self.font_var = tk.StringVar(master=panel, value="Arial")
        font = self.keep(ttk.Combobox(panel, textvariable=self.font_var, values=list(reels_photo_edit.FONTS),
                                      state="readonly"))
        font.bind("<<ComboboxSelected>>", lambda _event: (font.selection_clear(), self.set_style()))
        self.press(panel, "Mais letras…", lambda: self.pick_font("texto"), style="Bg.Ghost.TButton", pady=(px(4), 0))
        self.heading(panel, "Cor")
        row = self.keep(tk.Frame(panel, bg=theme.BG))
        for index, color in enumerate(COLORS):
            dot = tk.Frame(row, bg=color, width=px(22), height=px(22), cursor="hand2", highlightthickness=1,
                           highlightbackground=theme.EDGE)
            dot.grid(row=0, column=index, padx=(0, px(4)))
            dot.bind("<Button-1>", lambda _event, color=color: self.set_text(color=color))
        self.press(panel, "Outra cor…", self.pick_color, style="Bg.Ghost.TButton", pady=(px(4), 0))
        self.draw_motion_box(panel, "texto")
        self.press(panel, "Apagar este texto", self.drop_text, pady=(px(6), 0))
        self.hint(tab, "Arraste o texto em cima do vídeo para mudar de lugar. Emoji também vale.")

    def show_tab(self) -> None:
        self.show_row(self.tabs, self.adjust_pane)
        if getattr(self, "player", None) is not None:
            self.window.after(60, self.fresh_pictures)
        if getattr(self, "player", None) is not None:
            self.player.redraw()

    # -- formato -------------------------------------------------------------
    def choose_post(self) -> None:
        if not self.ready() or self.player.media is None:
            return
        name = self.post_var.get()
        self.ratio_var.set("original" if name == FREE_POST else name)
        self.choose_ratio()

    def choose_ratio(self) -> None:
        """Formato novo: preenche, ou mostra a cena inteira quando mais da metade dela sumiria."""
        ratio, self.area = self.ratio_var.get(), ()
        self.frame_size, self.frame_pan = 0.0, (0.5, 0.5)
        if ratio != "original" and self.sources:
            width, height = self.sources[0].size[::-1] if self.turns % 2 else self.sources[0].size
            wide, tall = reels_cut.crop_box(width, height, reels_photo_edit.ratio_of(ratio))
            if wide * tall < width * height * .5:
                self.frame_size = 1.0
        self.change()

    def pick_post(self, title: str) -> None:
        """Usado por outras telas: escolhe onde vai postar."""
        if title not in reels_formats.POSTS:
            return
        if not self.ready() or self.player.media is None:
            self.wanted_post = title  # aplica quando o vídeo terminar de abrir
            return
        self.wanted_post = None
        self.post_var.set(title)
        self.ratio_var.set(title)
        self.choose_ratio()

    def mirror(self) -> None:
        if self.area:  # o canto escolhido continua o mesmo
            self.area = (1 - self.area[0] - self.area[2], *self.area[1:])
        self.change()

    def rotate(self) -> None:
        self.turns, self.area = (self.turns + 1) % 4, ()
        self.change()

    def change(self) -> None:
        """Algum controle mudou: guarda o novo ajuste e redesenha a prévia."""
        volume = int(round(self.volume_var.get() / 5)) * 5
        self.volume_text.set(f"Volume do vídeo: {volume}%")
        ratio = self.ratio_var.get()
        if ratio not in reels_formats.POSTS:
            self.post_var.set(NO_POST)
        post = reels_formats.POSTS.get(ratio)
        self.post_text.set(f"Vai sair em {post.width} × {post.height}." if post else
                           "O vídeo sai já no tamanho certo da rede.")
        if self.filter_var.get() not in reels_photo_edit.FILTERS:  # filtro que foi apagado
            self.filter_var.set("Original")
        look = reels_cut.Look(speed=float(self.speed_var.get()), ratio=ratio, area=self.area if ratio == "original" else (), **self.framing_fields(ratio),
                              turns=self.turns, flip=self.flip_var.get(), volume=volume, filter=self.filter_var.get(), tone=self.tone(),
                              fade=self.fade_var.get(), clean=self.clean_var.get(), texts=tuple(self.texts),
                              music=self.music, voice=self.voice, more=tuple(str(p) for p in self.paths[1:]),
                              join_fit=self.join_fit_var.get(), transition=self.transition_var.get(),
                              stickers=tuple(self.stickers), captions=tuple(self.phrases),
                              caption_style=self.caption_style, **self.extra_fields())
        if look == self.look or not self.ready():
            return
        self.look, self.warnings, self.saved = look, [], None
        self.dirty = self.changed()
        self.status_label.configure(fg=theme.TEXT)
        self.status.set("Ajuste feito. Clique em Salvar para criar o vídeo novo." if look != reels_cut.Look()
                        else "Voltou ao original.")
        self.player.redraw()
        self.sync()

    # -- só um canto do vídeo --------------------------------------------------
    def choose_area(self) -> None:
        """Escolher a área; com uma já escolhida, volta ao vídeo inteiro; no meio da escolha, cancela."""
        if not self.ready():
            return
        if self.choosing_area or self.area:
            area = self.area_before if self.choosing_area else ()
            self.stop_area()
            if not self.look.area == area:
                self.remember()
            self.area = area
            self.change()
            self.sync()
            return
        self.player._pause()
        self.compare(False)
        self.closer(0)
        self.area_before, self.choosing_area, self.area_start = self.area, True, None
        if self.ratio_var.get() != "original":
            self.ratio_var.set("original")
            self.change()
        self.status.set("Arraste o mouse em cima do vídeo para marcar a parte que fica.")
        self.sync()

    def stop_area(self) -> None:
        self.choosing_area, self.area_start = False, None
        if getattr(self, "player", None) is not None:
            self.player.canvas.delete("area")

    def pull_area(self, event, press: bool) -> None:
        wide, high = self.player.shown_size or (1, 1)
        spot = min(max(0, event.x), wide), min(max(0, event.y), high)
        if press or self.area_start is None:
            self.area_start = spot
        self.area_end = spot
        canvas, (a, b), (c, d) = self.player.canvas, self.area_start, spot
        left, top, right, bottom = min(a, c), min(b, d), max(a, c), max(b, d)
        canvas.delete("area")
        for box in ((0, 0, wide, top), (0, bottom, wide, high), (0, top, left, bottom), (right, top, wide, bottom)):
            canvas.create_rectangle(*box, fill="black", stipple="gray50", outline="", tags="area")
        canvas.create_rectangle(left, top, right, bottom, outline="white", width=2, tags="area")
        size = self.sources[0].size[::-1] if self.turns % 2 else self.sources[0].size
        self.status.set(f"Vai ficar com {round((right - left) / wide * size[0])} × {round((bottom - top) / high * size[1])}. Solte para confirmar.")

    def drop_area(self, _event=None) -> None:
        if not self.choosing_area or self.area_start is None:
            return
        (wide, high), (a, b), (c, d) = self.player.shown_size, self.area_start, self.area_end
        area = tuple(round(value, 4) for value in (min(a, c) / wide, min(b, d) / high, abs(a - c) / wide, abs(b - d) / high))
        if area[2] < .05 or area[3] < .05:
            self.area_start = None
            self.player.canvas.delete("area")
            self.status.set("Ficou pequeno demais. Arraste o mouse para marcar uma parte maior.")
            return
        self.stop_area()
        self.remember()
        self.area = area[0], area[1], min(area[2], 1 - area[0]), min(area[3], 1 - area[1])
        self.change()
        self.status.set("Só esta parte vai ser salva. Para voltar, clique em Mostrar o vídeo inteiro.")
        self.sync()

    def set_controls(self) -> None:
        self.turns, self.area = 0, ()
        self.stop_area()
        self.speed_var.set("1.0")
        self.ratio_var.set("original")
        self.post_var.set(NO_POST)
        self.filter_var.set("Original")
        self.load_tone(())
        self.volume_var.set(100)
        self.volume_text.set("Volume do vídeo: 100%")
        for variable in (self.flip_var, self.fade_var, self.clean_var):
            variable.set(False)
        self.frame_size, self.frame_pan = 0.0, (0.5, 0.5)
        self.frame_bg.set("blur")

    def clear_extras(self) -> None:
        """Vídeo novo: texto, música, voz e pausas do anterior não passam para ele."""
        self.stop_voice(keep=False)
        self.texts, self.chosen_text, self.music = [], 0, None
        self.forget_voice()
        self.pause_base = self.pause_applied = None
        self.strength.set("Médio")
        self.tab.set("cortar")
        self.music_volume.set(40)
        self.voice_volume.set(100)
        self.duck_var.set(True)
        self.soft_var.set(True)
        self.music_name.set("Nenhuma música.")
        self.music_text.set("Volume da música: 40%")
        self.voice_text.set("Volume da voz: 100%")
        self.draw_texts()
        self.stickers, self.chosen_sticker, self.phrases = [], 0, []
        self.caption_style = layers.Style()
        self.caption_size.set(7)
        self.caption_look.set("contorno")
        self.caption_font.set("Arial")
        self.join_fit_var.set("blur")
        self.transition_var.set("seca")
        self.close_captions()
        self.clear_effects()
        self.draw_stickers()
        self.show_captions()
        self.draw_videos()
        self.show_tab()

    def original(self) -> None:
        """Só imagem, velocidade e volume; texto, música e voz têm o próprio botão de tirar."""
        if self.ready():
            self.set_controls()
            self.change()

    # -- tempo do vídeo pronto -------------------------------------------------
    def final_seconds(self) -> float:
        if not self.sources:
            return sum(end - start for start, end, keep in self.pieces if keep) / self.look.speed
        return timing.total(self.segs()) / self.rate()

    def final_time(self, position: float) -> float:
        """Momento do vídeo pronto que corresponde a um ponto do original."""
        if not self.sources:
            return 0.0
        return timing.frame_of(self.segs(), position, self.rate()) / self.rate()

    def save_parts(self) -> None:
        post = reels_formats.POSTS.get(self.look.ratio)
        if post and post.seconds:
            self.save(parts=post.seconds)

    def save_photo(self) -> None:
        if not self.ready():
            return
        self.player._pause()
        root, source, position, look = self.studio.root, self.source, self.player.position, self.look
        moment = self.final_time(position)
        spoken = self.shown_caption()
        self.start("photo", "Salvando a foto…",
                   lambda report, progress: reels_cut.save_frame(root, source, position, look, moment, spoken))

    # -- pausas ----------------------------------------------------------------
    def cut_pauses(self) -> None:
        if not self.ready():
            return
        self.player._pause()
        root, source, strength, more = self.studio.root, self.source, self.strength.get(), self.look.more
        self.start("pauses", "Procurando as pausas…",
                   lambda report, progress: reels_cut.find_pauses(root, source, strength, more))

    def apply_pauses(self, found) -> None:
        if found is None:
            self.status.set("Não achei pausas: o som é contínuo (música ou barulho) ou o vídeo não tem som.")
            return
        now = [tuple(piece) for piece in self.pieces]
        # Outra força no mesmo vídeo recomeça de antes das pausas, em vez de somar.
        base = self.pause_base if self.pause_applied == now else [list(piece) for piece in self.pieces]
        if not found and self.pause_applied != now:
            self.status.set("Não achei pausas longas. Experimente a opção Muito.")
            return
        found = sorted(sorted(found, key=lambda item: item[0] - item[1])[:reels_cut.MAX_PIECES - 10])
        before = sum(end - start for start, end, keep in base if keep)
        self.remember()
        self.pieces = [list(piece) for piece in base]
        for start, end in found:
            self.split_at(start)
            self.split_at(end)
            for piece in self.pieces:
                if start - 1e-6 <= (piece[0] + piece[1]) / 2 <= end + 1e-6:
                    piece[2] = False
        after = sum(end - start for start, end, keep in self.pieces if keep)
        if not any(piece[2] for piece in self.pieces):
            self.take_back()
            self.status.set("O vídeo é quase todo silêncio. Não tirei nada.")
            return
        self.chosen = 0
        self.pause_base, self.pause_applied = base, [tuple(piece) for piece in self.pieces]
        saved = f"{(before - after) / self.look.speed:.1f}".replace(".", ",")
        self.status.set(f"Tirei as pausas: o vídeo ficou {saved} s menor. Se não gostou, clique em Desfazer."
                        if found else "Com essa opção não há pausas para tirar.")

    # -- música ----------------------------------------------------------------
    def pick_music(self) -> None:
        name = filedialog.askopenfilename(parent=self.window, title="Escolha a música de fundo", filetypes=MUSIC_TYPES)
        if name:
            self.load_music(Path(name))

    def load_music(self, path: Path) -> None:
        if not self.ready():
            return
        root = self.studio.root

        def work(report, progress):
            reels_cut.sound_length(root, path)
            return path

        self.start("music", "Abrindo a música…", work)

    def set_music(self, path: Path | None = None) -> None:
        volume = int(round(self.music_volume.get() / 5)) * 5
        self.music_text.set(f"Volume da música: {volume}%")
        path = path or (self.music.path if self.music else None)
        if path is None:
            return
        self.music = extra.Music(path, volume, self.duck_var.get(), self.soft_var.get())
        name = path.name if len(path.name) < 30 else path.name[:27] + "…"
        self.music_name.set(name)
        self.change()

    def drop_music(self) -> None:
        if self.ready():
            self.music = None
            self.music_name.set("Nenhuma música.")
            self.change()

    # -- textos ----------------------------------------------------------------
    def add_text(self) -> None:
        if not self.ready() or len(self.texts) >= extra.MAX_TEXTS:
            return
        total = self.final_seconds()
        start = self.final_time(self.player.position)
        if start > total - 1:
            start = max(0.0, total - 4)
        self.texts.append(extra.Title(start=round(start, 1), end=round(min(total, start + 4), 1),
                                      y=.82 - .13 * (len(self.texts) % 4)))
        self.chosen_text = len(self.texts) - 1
        self.draw_texts()
        self.change()
        self.writing.focus_set()
        self.writing.tag_add("sel", "1.0", "end-1c")

    def drop_text(self) -> None:
        if self.ready() and self.texts:
            del self.texts[self.chosen_text]
            self.chosen_text = max(0, min(self.chosen_text, len(self.texts) - 1))
            self.draw_texts()
            self.change()

    def choose_text(self) -> None:
        self.chosen_text = self.text_var.get()
        self.load_text()
        if self.player is not None:
            self.player.redraw()

    def draw_texts(self) -> None:
        for child in self.text_list.winfo_children():
            if child in self.controls:
                self.controls.remove(child)
            child.destroy()
        for index, item in enumerate(self.texts):
            radio = ttk.Radiobutton(self.text_list, value=index, variable=self.text_var, command=self.choose_text,
                                    style="Bg.Segment.TRadiobutton", text=self.short(index, item))
            radio.pack(fill="x", pady=(0, self.studio.px(3)))
            self.controls.append(radio)
        self.text_var.set(self.chosen_text)
        if self.texts:
            self.text_panel.pack(fill="x", after=self.text_list)
        else:
            self.text_panel.pack_forget()
        self.load_text()

    def short(self, index: int, item) -> str:
        words = " ".join(item.content.split()) or "(vazio)"
        return f"{index + 1}. {words if len(words) < 22 else words[:19] + '…'}"

    def load_text(self) -> None:
        """Passa o texto escolhido para os controles."""
        if not self.texts:
            return
        item = self.texts[self.chosen_text]
        self.loading = True
        self.writing.delete("1.0", "end")
        self.writing.insert("1.0", item.content)
        self.writing.edit_modified(False)
        self.size_var.set(item.size)
        self.look_var.set(item.look)
        self.font_var.set(item.font)
        self.sync_times()
        self.loading = False

    def sync_times(self) -> None:
        if not self.texts:
            return
        item = self.texts[self.chosen_text]
        total = max(.1, self.final_seconds())
        loading, self.loading = self.loading, True
        for scale in (self.start_scale, self.end_scale):
            scale.configure(to=total)
        self.start_var.set(item.start)
        self.end_var.set(item.end)
        self.start_text.set(f"Aparece em {clock(item.start)}")
        self.end_text.set(f"Some em {clock(item.end)}")
        self.loading = loading

    def typed(self, _event=None) -> None:
        if not self.writing.edit_modified():
            return
        self.writing.edit_modified(False)
        if not self.loading and self.texts:
            self.set_text(content=self.writing.get("1.0", "end-1c")[:300])

    def set_text(self, **changes) -> None:
        if self.loading or not self.ready() or not self.texts:
            return
        item = self.texts[self.chosen_text] = replace(self.texts[self.chosen_text], **changes)
        radios = self.text_list.winfo_children()
        if self.chosen_text < len(radios):
            radios[self.chosen_text].configure(text=self.short(self.chosen_text, item))
        self.sync_times()
        self.change()

    def set_style(self) -> None:
        self.set_text(size=int(round(self.size_var.get())), look=self.look_var.get(), font=self.font_var.get())

    def set_time(self, side: str) -> None:
        if self.loading or not self.texts:
            return
        item, total = self.texts[self.chosen_text], self.final_seconds()
        value = round((self.start_var if side == "start" else self.end_var).get(), 1)
        if side == "start":
            start = min(value, max(0.0, total - .3))
            self.set_text(start=start, end=max(item.end, start + .3))
        else:
            end = max(.3, value)
            self.set_text(end=end, start=min(item.start, end - .3))
        # leva a prévia até esse momento, para a pessoa ver onde o texto entra ou sai
        self.seek_final(value if side == "start" else value - .05)

    def seek_final(self, moment: float) -> None:
        if self.sources and self.segs():
            self.player._seek(timing.moment_of(self.segs(), moment, self.rate()))

    def time_here(self, side: str) -> None:
        if self.ready() and self.texts:
            self.player._pause()
            moment = round(self.final_time(self.player.position), 1)
            (self.start_var if side == "start" else self.end_var).set(moment)
            self.set_time(side)

    def pick_color(self) -> None:
        color = colorchooser.askcolor(parent=self.window, title="Cor do texto")[1]
        if color:
            self.set_text(color=color)

    def shown_texts(self) -> list:
        """Os textos que a prévia desenha agora: os do momento e o que está sendo arrumado."""
        if not self.texts or not self.pieces:
            return []
        moment = self.talk["moment"] if self.talk else self.final_time(self.player.position)
        editing = self.chosen_text if self.tab.get() == "texto" and not self.talk else -1
        return [item for index, item in enumerate(self.texts)
                if extra.visible(item, moment) or index == editing and item.content.strip()]

    def drag_text(self, x: float, y: float, press: bool) -> bool:
        """Pega e arrasta um texto. ``x`` e ``y``: fração do quadro pronto. Falso se o clique não pegou nenhum."""
        if press:
            near = [item for item in self.shown_texts() if abs(item.y - y) < .09 and abs(item.x - x) < .4]
            if not near:
                return False
            item = min(near, key=lambda other: math.hypot(other.x - x, other.y - y))
            self.chosen_text = next(index for index, other in enumerate(self.texts) if other is item)
            self.tab.set("texto")
            self.show_tab()
            self.draw_texts()
        self.set_text(x=round(x, 3), y=round(y, 3))
        return True

    # -- minha voz ---------------------------------------------------------------
    def microphones(self) -> list:
        import foco_gravar
        return foco_gravar.microphones()  # só lista; não abre nenhum

    def make_recorder(self, target: Path):
        """O mesmo gravador de microfone do Foco (os testes trocam por um som falso)."""
        import foco_gravar
        return foco_gravar.Sound(target, "padrao")

    def set_voice(self) -> None:
        volume = int(round(self.voice_volume.get() / 5)) * 5
        self.voice_text.set(f"Volume da voz: {volume}%")
        if self.voice:
            self.voice = replace(self.voice, volume=volume)
            self.change()

    def forget_voice(self) -> None:
        if self.voice:
            shutil.rmtree(self.voice.path.parent, ignore_errors=True)
            self.voice = None

    def drop_voice(self) -> None:
        if self.ready():
            self.forget_voice()
            self.change()

    def record_voice(self) -> None:
        if self.talk:
            self.stop_voice()
            return
        if not self.ready():
            return
        if not self.microphones():
            self.status.set("Não achei nenhum microfone. Ligue um e tente de novo.")
            return
        scratch = Path(self.studio.root) / "Temp"
        scratch.mkdir(exist_ok=True)
        for old in scratch.glob("narracao_*"):  # sobras de outros dias
            if time.time() - old.stat().st_mtime > 86400:
                shutil.rmtree(old, ignore_errors=True)
        self.start_talk("record", Path(tempfile.mkdtemp(prefix="narracao_", dir=scratch)))

    def listen_voice(self) -> None:
        if self.talk:
            self.stop_voice()
        elif self.ready() and self.voice:
            self.start_talk("listen", self.voice.path.parent)

    def start_talk(self, mode: str, folder: Path) -> None:
        self.player._pause()
        if self.player.media is None:
            return
        if self.player.stream is not None:  # a prévia passa a mostrar o vídeo como vai ficar
            self.player.stream.stop()
            self.player.stream = self.player.pending_frame = None
        media = self.player.base_media()
        parts = [(self.sources[s.source].path, s.start, s.end, self.player.color_of(s.source), s.speed,
                  s.frames / self.rate() if s.hold else 0) for s in self.segs()]
        play = extra.Playback(self.player.encoder, parts, media.width, media.height)
        self.talk = {"mode": mode, "folder": folder, "play": play, "moment": 0.0, "total": self.final_seconds(),
                     "back": self.player.position, "count": time.monotonic() + (3 if mode == "record" else 0),
                     "start": None, "sound": None, "next": None, "timer": None}
        self.job = "voice"
        self.status_label.configure(fg=theme.TEXT)
        self.sync()
        self.tick_talk()

    def tick_talk(self) -> None:
        talk = self.talk
        if talk is None:
            return
        talk["timer"] = self.window.after(30, self.tick_talk)
        now = time.monotonic()
        if talk["start"] is None:
            if now < talk["count"]:
                self.status.set(f"Gravando em {math.ceil(talk['count'] - now)}…")
                return
            if talk["play"].frames.empty():
                if now - talk["count"] > 10:
                    self.stop_voice(keep=False)
                    self.status.set("Não consegui tocar o vídeo para gravar. Tente de novo.")
                return
            try:
                if talk["mode"] == "record":
                    talk["sound"] = self.make_recorder(talk["folder"] / "voz.pcm")
                    talk["sound"].start()
                else:
                    with wave.open(str(self.voice.path), "rb") as recorded:  # tocar além do fim dá erro
                        talk["total"] = min(talk["total"], int(recorded.getnframes() * 1000 / recorded.getframerate()) / 1000)
                    talk["sound"] = reels_preview._WaveAudio(self.voice.path)
                    talk["sound"].play(0, talk["total"])
            except (OSError, RuntimeError):
                self.stop_voice(keep=False)
                self.status.set("Não consegui usar o som do Windows.")
                return
            talk["start"] = now = time.monotonic()
            talk["lead"] = self.sound_clock(talk)
        talk["moment"] = elapsed = now - talk["start"]
        frame = None
        while True:
            if talk["next"] is None:
                try:
                    talk["next"] = talk["play"].frames.get_nowait()
                except Empty:
                    break
            if talk["next"][0] > elapsed:
                break
            frame, talk["next"] = talk["next"][1], None
        if frame:
            self.player.show_played(frame)
        verb = "Gravando" if talk["mode"] == "record" else "Tocando"
        self.status.set(f"{verb}… {clock(elapsed)} de {clock(talk['total'])}")
        if talk["mode"] == "record" and elapsed > 2 and talk["sound"].error and not talk["sound"].written:
            self.stop_voice(keep=False)
            self.status.set("Não consegui usar o microfone. Veja se ele está ligado e liberado no Windows.")
        elif elapsed >= talk["total"]:
            self.stop_voice()

    @staticmethod
    def sound_clock(talk) -> float:
        """Quanto som o microfone já tinha gravado quando o vídeo começou a tocar."""
        sound = talk["sound"]
        if talk["mode"] != "record":
            return 0.0
        import foco_gravar
        return max(0.0, foco_gravar.qpc() - sound.begin)

    def stop_voice(self, keep: bool = True) -> None:
        talk, self.talk = self.talk, None
        if talk is None:
            return
        if talk["timer"]:
            self.window.after_cancel(talk["timer"])
        talk["play"].stop()
        message = "Parado."
        if talk["mode"] == "listen":
            if talk["sound"]:
                talk["sound"].close()
        else:
            made = False
            if talk["sound"]:
                talk["sound"].stop()
                seconds = min(talk["moment"], talk["total"])
                if keep and seconds >= .5:
                    try:
                        wav = talk["folder"] / "voz.wav"
                        peak = extra.save_wav(talk["folder"] / "voz.pcm", wav, talk["lead"], seconds)
                        made = wav.stat().st_size > 48000
                    except OSError:
                        made = False
                    if made:
                        self.forget_voice()
                        self.voice = extra.Voice(wav, int(round(self.voice_volume.get() / 5)) * 5)
                        message = ("A gravação saiu muito baixa. Confira o microfone e grave de novo." if peak < .02
                                   else "Voz gravada. Clique em Ouvir para conferir, ou grave de novo.")
                    else:
                        message = "Não consegui gravar sua voz. Confira o microfone."
                (talk["folder"] / "voz.pcm").unlink(missing_ok=True)
            if not made:
                shutil.rmtree(talk["folder"], ignore_errors=True)
        self.job = None
        if self.player is not None:
            self.player._seek(talk["back"])
        self.change()
        self.status.set(message)
        self.sync()

    # -- estado dos controles ----------------------------------------------------
    def sync_tools(self, ready: bool) -> None:
        for widget in self.controls:
            widget.state(["!disabled" if ready else "disabled"])
        self.writing.configure(state="normal" if ready else "disabled")
        self.area_button.configure(text="Cancelar" if self.choosing_area else "Mostrar o vídeo inteiro" if self.area else "Escolher só uma parte da tela")
        self.show_framing()
        if len(self.texts) >= extra.MAX_TEXTS:
            self.add_text_button.state(["disabled"])
        if self.music is None:
            self.drop_music_button.state(["disabled"])
        if self.voice is None:
            self.listen_button.state(["disabled"])
            self.drop_voice_button.state(["disabled"])
        mode = self.talk["mode"] if self.talk else None
        self.voice_button.configure(text="Parar" if mode == "record" else
                                    "Gravar de novo" if self.voice else "Gravar minha voz")
        self.listen_button.configure(text="Parar" if mode == "listen" else "Ouvir")
        if mode:
            (self.voice_button if mode == "record" else self.listen_button).state(["!disabled"])
        if len(self.stickers) >= stickers.MAX_STICKERS:
            for button in self.add_sticker_buttons:
                button.state(["disabled"])
        if len(self.paths) >= join.MAX_VIDEOS:
            self.join_button.state(["disabled"])
        self.sync_times()
        self.sticker_times()
        self.sync_extras()
        post = reels_formats.POSTS.get(self.look.ratio)
        if ready and post and post.seconds and self.final_seconds() > post.seconds + .05:
            whole = math.ceil(self.final_seconds() - .05)
            self.late_text.set(f"{post.name} costuma aceitar até {post.seconds} segundos; "
                               f"este vai ter {whole // 60}:{whole % 60:02d}.")
            self.parts_button.configure(text=f"Salvar em partes de {post.seconds} s")
            self.late.pack(fill="x", padx=(0, self.studio.px(4)), pady=(self.studio.px(4), 0))
        else:
            self.late.pack_forget()
